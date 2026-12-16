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

Matching feature names are not enough. The reference and query tables must come
from the same saved reference transform. For example, two principal component
analyses can use the same column names but represent different measurements if
they were fitted separately.

The calibration is experimental. It does not extend the published JUMP Harmony
fit exactly, and this repository does not provide a fitted reference for all
JUMP data. Section 5 explains how to validate a calibration before use.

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
input. They do not prove that two experiments are biologically compatible.
Before accepting a calibration, check measurements that did not train the model.
Repeat measurements of the same perturbation should remain similar. Profiles
should not separate mainly by batch, and expected biological differences should
remain. Do not tune the model with evaluation compounds and later report the
same compounds as held out results.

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

Every output path must be new. The command stops if features are missing or
controls are invalid. It also stops if the stage or context is wrong, checkpoint
files changed, or the saved model does not match the transform. It does not
silently remove features or fit a replacement. The command selects input
features by name, so the input columns can appear in a different order. It writes
features in the order stored in `Reference.output_features`, including principal
component coordinates. Do not infer features from prefixes such as `Cells_` or
`Nuclei_`.

Trommel and Kotva hold their working data in memory. Processing complete plates
can limit memory use for the query data, but a full empirical inverse normal
transform still needs the full reference distribution. Saved reference files may
contain values from individual reference wells, and the files are not anonymous.

## 5. Validate before use

The small notebook shows the workflow, but it does not show that calibration
will work for another experiment. Test the calibration on measurements that did
not train the model. Compare calibrated and uncalibrated profiles with the same
evaluation method. Useful checks include replicate matching, separation between
batches, expected control behavior, and biological signal in held out
perturbations.

Choose model settings before you inspect the evaluation results. Do not use the
same compounds to tune the model and report its performance. Repeat the test for
each assay context, and check later plates for drift. A result from one assay
does not show that the calibration will work for another assay.
