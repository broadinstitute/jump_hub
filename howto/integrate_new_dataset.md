# Integrate a new dataset with a saved reference

Trommel saves the preprocessing steps that define a reference. Kotva then fits
a calibration between that reference and one new dataset. The runnable
[notebook](notebooks/19_calibrate_with_kotva.html) shows the smallest version of
the workflow. The commands on this page show how to prepare, fit, and apply the
same workflow to Parquet files.

Fit a new calibration for each pair of query data and JUMP reference data. The
two datasets must use compatible preprocessing, and they must contain the same
calibration controls. The controls can be negative controls, positive controls,
or shared perturbations. The example uses shared compounds.

The calibration is experimental. It does not extend the published JUMP Harmony
fit exactly, and this repository does not provide a fitted reference for all
JUMP data. Section 5 describes a separate retrieval test against the larger JUMP
compound catalog.

The example uses a small set of JUMP compound profiles. One part provides the
reference, and another part provides the query data. The preparation step
normalizes each plate with its local DMSO controls. It then applies an inverse
normal transform fitted on the reference and a principal component analysis.
Some shared compounds train the calibration, and other compounds show how to
apply the calibration. The example is a workflow demonstration rather than a
validation experiment.

The notebook reads reference profiles, query profiles, and a list of calibration
compounds. You can rebuild the example files with the following command.

```bash
uv run --locked python tools/prepare_calibration_example.py
```

## 1. Save the reference processing steps

Choose the processing stage where the reference and query data will meet. Save
the feature order, feature masks, recipe revision, input dataset identifiers,
parameters, and fitted estimators from the reference run. The following example
exports an estimator that the original run already fitted.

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

The variables in the example must come from the original processing run. You
cannot recover them from the final corrected profile table. The example starts
at the input to sphering, rather than at raw CellProfiler data. Save every earlier
reference step if you want to start with raw well profiles.

Trommel can save selected features, full empirical distributions, principal
component analysis, standard scaling, and the original Spherize transform.
`FrozenINT` saves an empirical distribution and uses it for later inverse normal
transforms. The saved transform differs from the random tie handling in the
original JUMP transform, so you must use `FrozenINT` for both the saved reference
and every query dataset.

Each query plate still needs its own local processing. For example, `PlateMAD`
calculates control medians and unscaled median absolute deviations for each new
plate. It does not reuse statistics from the reference plates. You can register
other local operations with `LocalStep`, and you must pass the same functions to
`Reference.load(..., local_steps=...)`. The Python functions in
`tools/integrate_dataset.py` accept `local_steps` during fitting and application.
The command line tool does not load Python functions from saved artifacts.

Harmony must fit the reference and query data together, so this workflow cannot
save Harmony as a transform for later datasets. A saved transform that ends
before Harmony must use reference profiles from before Harmony. Do not call the
result the published JUMP profile space, and do not combine it with profiles from
after Harmony. You can instead run Harmony again on the combined reference and
query data. A GPU can make that joint fit faster, but it does not turn Harmony
into a saved transform.

### Rebuild published reference stages

`tools/rebuild_jump_reference.py` starts from the published selected feature
checkpoints for ORF, CRISPR, compounds, or ALL. The script does not repeat the
earlier raw well pipeline or the separate TVN EFAAR recipe used by JUMP lite.
Use a Trommel checkout that contains `LegacySpherize`. The replacement uses
NumPy and SciPy, and it does not import Pycytominer.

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

GPU Harmony needs a working CUDA toolkit and driver. You can replace `orf` with
`crispr`, `all`, or `compound`. Compound data skip sphering. The download step
records S3 receipts and checksums. The sphering step saves its centering and
whitening values, and it compares the full result with the published checkpoint.
The script recovers the regularization value from the original candidate grid.
It does not choose the value from a new biological test.

ORF and CRISPR use the historical covariance formula. ALL uses a later formula
based on singular value decomposition, fitted with 64 bit floating point values.
The manifest records the formula used for each fit.

The Harmony step saves corrected reference profiles, cluster assignments,
cluster centers, batch encoding, and regression values for every cluster. The
saved values reproduce the new training fit. They may not reproduce the original
published Harmony coordinates. The saved values also do not provide a Harmony
mapping for new queries, and they are not an `integrate_dataset.py` reference
bundle. The rerun does not include the later principal component analysis and
chromosome arm correction used for CRISPR.

## 2. Prepare a reference checkpoint

Install the project dependencies with the following command. `jump_deps` 0.0.10
includes Trommel 0.2.0 and Kotva 0.1.0 or later compatible versions.

```bash
uv sync --locked --group dev
```

Add an `is_calibration` column with true or false values to both the reference
table and the query table used for fitting. Mark only the measurements chosen
for calibration, and reserve the other compounds for evaluation. The reference
and query tables must select the same matching groups. Controls used for local
normalization are separate from the shared perturbations that train Kotva.

```bash
uv run --locked python tools/integrate_dataset.py prepare \
  --transform artifacts/sphering_transform \
  --profiles reference_at_sphering_input.parquet \
  --input-stage sphering-input --reference-id jump-compound-my-fit-v1 \
  --output artifacts/jump_reference
```

The prepare command applies the saved transform once. It stores the transformed
reference profiles with the transform, and it records checksums for both. Do not
transform the saved table again. Keep the checkpoint because later datasets use
it without calling `fit_reference`.

## 3. Fit one assay context

```bash
uv run --locked python tools/integrate_dataset.py fit \
  --reference artifacts/jump_reference \
  --profiles query_calibration_plates_at_sphering_input.parquet \
  --input-stage sphering-input --context lab-A-U2OS-dose-time-protocol-v1 \
  --sameby Metadata_JCP2022 Metadata_Dose \
  --alpha 100 --strength 0.5 \
  --output artifacts/lab_A_calibration
```

The `sameby` option names the metadata columns that identify the same biological
groups in both tables. Fit each lab, cell type, dose, time point, and protocol as
its own assay context. One correction should not be assumed to work across
different contexts. The default values come from a pilot study and are not
general recommendations. The software accepts two shared groups, but a useful
experiment will usually need more.

The fit command loads the saved preprocessing and applies it to the query plates.
It then passes one metadata table and one feature table to `kotva.calibrate`.
Only rows where `is_calibration` is true train the model, and reference rows stay
unchanged. The command saves four artifacts:

- `transform/` contains the saved preprocessing and definitions for local steps.
- `model.npz` contains the Kotva calibration for this dataset.
- `query_calibrated.parquet` contains the calibrated query profiles and metadata.
- `checkpoint.json` contains the context, processing stage, feature order,
  package versions, parameters, checksums, and reference checkpoint digest.

The context and processing stage labels prevent accidental reuse with a different
input. They do not prove that two experiments are biologically compatible. Test
held out perturbations, replicate retrieval, batch mixing, and biological signal
before accepting a calibration. Do not tune the model with evaluation compounds
and later report the same compounds as held out results.

## 4. Apply the calibration to later plates

```bash
uv run --locked python tools/integrate_dataset.py apply \
  --calibration artifacts/lab_A_calibration \
  --profiles next_complete_plate_at_sphering_input.parquet \
  --input-stage sphering-input --context lab-A-U2OS-dose-time-protocol-v1 \
  --output next_plate_calibrated.parquet
```

The apply command recalculates only the local statistics. It does not fit the
reference or Kotva again. Each new plate still needs the controls required by
its local steps. It does not need an `is_calibration` column or shared compounds
when it uses an existing model.

Apply the model to complete plates or complete cohorts. Make every grouping key
unique across sources and batches. Splitting a plate into arbitrary row groups
changes its local estimates. Check new plates for drift instead of treating the
context label as proof that they match the fitted assay.

Every output path must be new. The command stops when features are missing,
controls are invalid, the stage or context is wrong, checkpoint files changed,
or feature order does not match. It does not silently remove features or fit a
replacement. Read the feature order from `Reference.output_features`, including
principal component coordinates. Do not infer features from prefixes such as
`Cells_` or `Nuclei_`.

Trommel and Kotva hold their working data in memory. Processing complete plates
can limit memory use for the query data, but a full empirical inverse normal
transform still needs the full reference distribution. Saved reference files may
contain values from individual reference wells, and the files are not anonymous.

## 5. Test matching against the larger catalog

The small notebook shows the workflow, but it does not show that calibration
works for new experiments. A separate test uses a larger part of the JUMP
compound catalog. The test keeps the calibration compounds separate from the
compounds used for evaluation. Kotva improves matching over the uncalibrated
profiles and the tested mean offset corrections. The saved report gives the
results, uncertainty estimates, and known limits.

```bash
POLARS_MAX_THREADS=8 OPENBLAS_NUM_THREADS=8 OMP_NUM_THREADS=8 \
  uv run --locked python tools/benchmark_dataset_matching.py \
  --output workspace/analysis/large_matching_run
```

The test uses published profiles after median absolute deviation normalization
and the published selected features. It excludes each query dataset when it fits
the saved inverse normal reference and candidate compound centers. Separate
plates provide calibration and evaluation compounds. A fixed split keeps the
calibration compounds out of evaluation. All eligible reference compounds remain
candidates, including compounds outside the evaluation panel.

The test compares uncalibrated profiles, two mean offset corrections, and Kotva
with fixed values of `alpha=100` and `strength=0.5`. Evaluation scores do not
select any parameter. The output reports ranks for each compound, summary
accuracy at ranks 1, 5, and 10, reciprocal rank, and paired bootstrap intervals.
It also saves a calibration model for each source and records input provenance.
The bootstrap intervals resample compound identities while keeping all plate
measurements for each compound together. The intervals describe the plates in
the test, rather than future laboratories.

The published feature mask already includes the query sources, so the test does
not provide a fully external test of feature selection. The saved inverse normal
transform differs from the original random JUMP transform, and the test does not
apply Harmony or sphering. The available metadata also do not support matching
dose and time. The limits remain even when retrieval improves.

The full input and saved reference need substantial disk space and memory. The
command stores its cache under `~/.cache/jump-hub/large-matching-v1/`. Keep the
cache with the report if you need to repeat the same run.
