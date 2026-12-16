# Integrate a new dataset with a frozen reference

Use **Trommel for preprocessing state** and **Kotva for dataset-specific calibration**.
The runnable [notebook](notebooks/19_calibrate_with_kotva.html) uses an existing
reference, prepared query profiles, and a supplied anchor list to calibrate the
query profiles, with an optional CSV export. Fit a separate calibration for each query/JUMP reference pair,
using compatible preprocessing and shared anchors for that pair. Anchors may be
shared negative or positive controls; the example uses shared compounds.
Retrieval evaluation lives in the separate benchmark described in section 5.
The commands below cover preparation, fitting, and application on your Parquet
files. This is experimental reference mapping, **not an exact extension of the
published JUMP Harmony fit**. No fitted full-JUMP bundle is supplied here.

The example's preparation table contains compound means from three source_2 TARGET2
plates: 1053600674 and 1053599503 form the reference; 1053597936 supplies the new
data. Preprocessing uses local DMSO MAD, reference-fitted INT and 32-component
PCA. Features and compounds are sampled with seed 42. The first 24 sampled
compounds are anchors; the remaining eight illustrate applying the correction
to non-anchor rows, not a validation experiment. The notebook receives the
reference profiles, query profiles, and anchor list. Rebuild these files with
`uv run --locked python tools/prepare_calibration_example.py`.

## 1. Capture the reference once

At the chosen processing checkpoint, save the original feature order, selection
masks, recipe revision, input dataset identifiers, parameters, and fitted
estimators. Export an existing original-library estimator without refitting it:

```python
from trommel import Estimator, Pipeline

reference = Pipeline(
    [Estimator(fitted_spherer, prefit=True, name="sphering")],
    features=ordered_sphering_input_features,
).fit_reference(
    reference_at_sphering_input,
    provenance={"recipe_commit": recipe_commit, "dataset": reference_dataset_id},
)
reference.save("artifacts/sphering_transform")
```

The variables above come from your actual processing run; they cannot be
recovered from the final corrected profile table alone. The input stage in this
example is **sphering-input**, not raw CellProfiler data. Capture preceding
reference-dependent steps too if you need raw-well input. Trommel can retain
selected features, full empirical distributions (`FrozenINT`), PCA, standard
scaling, and the original Spherize numerical transform. `FrozenINT` deliberately
differs from the original stochastic INT; it must be applied consistently to
both reference and query. It is not an exact reproduction of that original step.

Keep local processing local: e.g. `PlateMAD` recomputes each incoming plate's
control medians and unscaled MAD without saving reference plate statistics.
Original QC or other local operations can use `LocalStep`; explicitly register
the same callbacks with `Reference.load(..., local_steps=...)`. The Python
functions in `tools/integrate_dataset.py` accept `local_steps` for fit/apply;
the CLI intentionally does not import callback code from artifacts.

Harmony is a joint step and cannot be exported through this workflow. If a
captured transform ends before Harmony, its matching reference must also be
pre-Harmony. Do not label this output as the existing published JUMP space or
concatenate it with post-Harmony profiles. A GPU-accelerated joint Harmony refit
is an alternative, not a saved out-of-sample transform.

### Rebuild and capture the published reference stages

`tools/rebuild_jump_reference.py` resumes from the published selected-feature
checkpoints for ORF, CRISPR, compounds, or ALL. It does not rerun the upstream
raw-well pipeline or JUMP-lite's separate TVN-EFAAR recipe. Use the local Trommel
checkout containing `LegacySpherize`; this replacement uses NumPy/SciPy and does
not import Pycytominer.

```bash
export PYTHONPATH=/path/to/trommel/src
export OPENBLAS_NUM_THREADS=8 OMP_NUM_THREADS=8 POLARS_MAX_THREADS=8
ROOT=workspace/analysis/my_jump_reference
uv run --locked python tools/rebuild_jump_reference.py download --dataset orf --output "$ROOT"
uv run --locked python tools/rebuild_jump_reference.py sphering --dataset orf --output "$ROOT"
uv run --locked --with scikit-learn==1.5.2 --with cupy-cuda12x==13.6.0 \
  --with 'harmonypy @ git+https://github.com/shntnu/harmonypy.git@476ceb5baeacb11e256c74354758af3f99f1348a' \
  python tools/rebuild_jump_reference.py harmony --dataset orf --output "$ROOT" --backend gpu
```

GPU Harmony requires a working CUDA toolkit and driver. Replace `orf` with
`crispr`, `all`, or `compound`; compounds skip sphering. Inputs retain S3 receipts
and checksums. Sphering saves the centering and whitening state and validates
the entire output against the published checkpoint. Its regularizer is recovered
from the original candidate grid, not selected through a new biological benchmark.
The historical covariance formula matches ORF and CRISPR; ALL uses the later SVD
formula fitted in float64. The manifest records which transformation was fitted.

Harmony saves corrected reference profiles, assignments, centers, batch encoding,
and all cluster regression coefficients. These reproduce the new training fit,
not necessarily the original published Harmony coordinates. This capture is not
yet a new-query Harmony mapping API or an `integrate_dataset.py` reference bundle.
CRISPR's downstream PCA/chromosome-arm correction is also outside this rerun.

## 2. Bind the processed reference to its transform

From the JUMP Hub checkout, run `uv sync --locked --group dev`. Trommel 0.2.0 is
not released yet; the dependency is pinned to an immutable standalone Git commit,
not PyPI's older 0.1.7 API.

Before preparing the checkpoint, add boolean **`is_calibration`** metadata to
the reference and fitting query tables. Mark only preselected calibration
measurements, reserving other compounds for evaluation. Both sides must select
the same matching groups. Negative controls needed for local normalization
are distinct from the shared perturbations used to train Kotva.

```bash
uv run --locked python tools/integrate_dataset.py prepare \
  --transform artifacts/sphering_transform \
  --profiles reference_at_sphering_input.parquet \
  --input-stage sphering-input --reference-id jump-compound-my-fit-v1 \
  --output artifacts/jump_reference
```

This applies the saved transform once, stores the resulting reference profiles
and transform together, and records checksums. The table must not be transformed
again. Preserve this checkpoint; new datasets never call `fit_reference`.

## 3. Fit calibration for one new assay context

```bash
uv run --locked python tools/integrate_dataset.py fit \
  --reference artifacts/jump_reference \
  --profiles query_calibration_plates_at_sphering_input.parquet \
  --input-stage sphering-input --context lab-A-U2OS-dose-time-protocol-v1 \
  --sameby Metadata_JCP2022 Metadata_Dose \
  --alpha 100 --strength 0.5 \
  --output artifacts/lab_A_calibration
```

`sameby` identifies biologically matched groups, using metadata present in both
tables. Use one assay context per fit; do not pool different labs/cells/doses/times
and assume one correction generalizes. The defaults are pilot settings, not
validated universal choices. Two shared groups is the software minimum, not an
adequate experimental design recommendation.

The command loads frozen preprocessing, processes query plates, constructs the
single metadata/features pair for `kotva.calibrate`, and fits only rows marked
`is_calibration=True`. Reference rows remain unchanged. It saves:

- `transform/`: frozen preprocessing plus local-step definitions.
- `model.npz`: the dataset-specific Kotva fit.
- `query_calibrated.parquet`: query output with metadata preserved.
- `checkpoint.json`: context/stage labels, feature schema, package versions,
  reference-checkpoint digest, parameters, and checksums.

Stage and context labels are explicit safeguards, not automatic scientific
validation of the input. Check held-out perturbations, replicate retrieval,
batch mixing, and preservation of biology before accepting a fit. Evaluation
compounds must not be used to tune the model and then reported as held out.

## 4. Apply during high-throughput processing

```bash
uv run --locked python tools/integrate_dataset.py apply \
  --calibration artifacts/lab_A_calibration \
  --profiles next_complete_plate_at_sphering_input.parquet \
  --input-stage sphering-input --context lab-A-U2OS-dose-time-protocol-v1 \
  --output next_plate_calibrated.parquet
```

Only local statistics are recomputed; neither reference parameters nor Kotva are
refitted. Incoming plates need the controls required by local steps, but no
`is_calibration` flags or shared compounds merely to apply the saved model.
Use complete plate/cohort units, with grouping keys unique across sources and
batches. Arbitrary row chunks change local estimates. Monitor drift and validate
new plates rather than treating the context label as evidence of compatibility.

All outputs require new paths. Missing features, invalid controls, wrong
stage/context, altered checkpoint data, and feature-order mismatches fail rather
than silently dropping features or fitting replacements. Feature order comes
from `Reference.output_features`, including PCA coordinates; do not infer it
from `Cells_`/`Nuclei_` prefixes. Both libraries are currently in-memory: processing
whole plates can bound query memory but constructing full-reference INT still
requires the full reference distribution. Reference artifacts may retain
individual reference values and are not anonymized.

## 5. Validate matching against the larger catalog

The small notebook is a workflow demonstration, not evidence that calibration
generalizes. A separate, network-heavy benchmark evaluates matching against the
JUMP compound catalog without making the tutorial download the full reference:

The saved December 7, 2026 run is in
`workspace/analysis/large_dataset_matching_2026-12-07/`. Against 115,794 candidate
compounds, Kotva improves top-1 accuracy from 12.61% to 17.63% over 896 held-out
compound–plate queries; full mean shifting reaches 13.62%. See its `README.md`
for source-level results, paired uncertainty, and limitations.

```bash
POLARS_MAX_THREADS=8 OPENBLAS_NUM_THREADS=8 OMP_NUM_THREADS=8 \
  uv run --locked python tools/benchmark_dataset_matching.py \
  --output workspace/analysis/large_matching_run
```

This uses the published MAD-normalized intermediate and 737 published selected
features. It excludes all source_2 and source_3 wells from fitting the new frozen
INT reference and from the candidate compound centroids. For each query source,
one plate supplies calibration compounds; two different plates supply evaluation
compounds. A fixed hash split reserves one quarter of shared compounds for
calibration and the rest for evaluation. All eligible reference compounds remain
retrieval candidates, including compounds outside the evaluation panel.

Compare uncalibrated profiles, half/full mean-offset corrections, and Kotva with
fixed `alpha=100, strength=0.5`. No parameters are selected using evaluation
scores. Outputs include per-compound ranks, per-plate and pooled top-1/top-5/top-10
accuracy, reciprocal rank, paired bootstrap intervals, source-specific saved
calibration models, and input/checkpoint provenance. Bootstrap intervals resample
compound identities while retaining their plate measurements; they are
conditional on these plates, not confidence intervals over new laboratories.

The published feature mask includes query sources, so this is not fully external
feature-selection validation. Frozen INT is not the original stochastic JUMP INT,
and this experiment does not apply Harmony or sphering. Dose/time matching is not
available here. These limitations apply even if retrieval improves substantially.
The full input and frozen reference are cached under
`~/.cache/jump-hub/large-matching-v1/`; budget several GB of disk and tens of GB of
RAM. Keep that cache with the report if you need to replay its exact fitted state.
