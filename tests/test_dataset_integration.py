"""Offline regression coverage for the Trommel/Kotva workflow."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import polars as pl
import pytest
from polars.testing import assert_frame_equal
from sklearn.decomposition import PCA
from trommel import Estimator, FrozenINT, Pipeline, PlateMAD


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "integrate_dataset.py"
SPEC = importlib.util.spec_from_file_location("integrate_dataset", SCRIPT)
workflow = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(workflow)


@pytest.fixture
def prepared(tmp_path):
    random = np.random.default_rng(17)
    features = [f"Cells_{index}" for index in range(4)]
    labels = np.repeat(["DMSO", "A", "B", "C", "D"], 4)
    reference = pl.DataFrame(random.normal(size=(20, 4)), schema=features).with_columns(
        pl.Series("Metadata_JCP2022", labels),
        pl.Series("Metadata_Well", np.arange(20)),
        pl.lit("reference").alias("Metadata_Source"),
        pl.lit("one").alias("Metadata_Plate"),
        pl.Series("is_calibration", np.isin(labels, ["A", "B"])),
    )
    query = reference.with_columns(
        [
            (pl.col(name) * (index + 1) + 0.4).alias(name)
            for index, name in enumerate(features)
        ]
    ).with_columns(pl.lit("query").alias("Metadata_Source"))
    transform = Pipeline(
        [
            PlateMAD(
                by=["Metadata_Source", "Metadata_Plate"],
                controls={"Metadata_JCP2022": ["DMSO"]},
            ),
            FrozenINT(),
            Estimator(PCA(n_components=3), name="pca"),
        ],
        features=features,
    ).fit_reference(reference)
    checkpoint = tmp_path / "reference"
    workflow.prepare_reference(
        transform,
        reference,
        checkpoint,
        reference_id="synthetic-v1",
        input_stage="raw-wells",
    )
    return checkpoint, query, tmp_path / "calibration"


def fit(prepared, **kwargs):
    checkpoint, query, output = prepared
    return workflow.fit_dataset(
        checkpoint,
        query,
        output,
        context="assay-one",
        input_stage="raw-wells",
        sameby=["Metadata_JCP2022"],
        **kwargs,
    )


def apply(prepared, **kwargs):
    _, query, output = prepared
    return workflow.apply_dataset(
        output, query, context="assay-one", input_stage="raw-wells", **kwargs
    )


def test_fit_apply_preserves_reference_and_metadata(prepared, monkeypatch):
    checkpoint, query, output = prepared
    before = {
        path: workflow.digest(path) for path in checkpoint.rglob("*") if path.is_file()
    }

    def no_refit(*args, **kwargs):
        raise AssertionError("Query integration must never fit the reference")

    monkeypatch.setattr(Pipeline, "fit_reference", no_refit)
    fitted = fit(prepared)
    replay = apply(prepared)
    assert_frame_equal(replay, fitted)
    features = ["pca_0", "pca_1", "pca_2"]
    np.testing.assert_allclose(
        replay.select(features), fitted.select(features), atol=1e-6
    )
    assert_frame_equal(
        replay.drop(features), query.drop([f"Cells_{index}" for index in range(4)])
    )
    assert before == {path: workflow.digest(path) for path in before}
    assert_frame_equal(fitted, pl.read_parquet(output / "query_calibrated.parquet"))


def test_complete_plates_can_be_applied_separately(prepared):
    checkpoint, query, output = prepared
    fit(prepared)
    second = query.with_columns(
        pl.lit("two").alias("Metadata_Plate"), (pl.col("Cells_0") + 7).alias("Cells_0")
    )
    combined = workflow.apply_dataset(
        output, pl.concat([query, second]), context="assay-one", input_stage="raw-wells"
    )
    separately = pl.concat([apply(prepared), apply((checkpoint, second, output))])
    assert_frame_equal(combined, separately)


def test_application_needs_controls_but_not_calibration_labels(prepared):
    checkpoint, query, output = prepared
    fit(prepared)
    without_flags = apply((checkpoint, query.drop("is_calibration"), output))
    assert_frame_equal(without_flags, apply(prepared).drop("is_calibration"))
    with pytest.raises(ValueError):
        apply((checkpoint, query.filter(pl.col("Metadata_JCP2022") != "DMSO"), output))


def test_heldout_rows_do_not_fit_calibration(prepared):
    checkpoint, query, output = prepared
    fit(prepared)
    changed = query.with_columns(
        pl.when(pl.col("Metadata_JCP2022") == "D")
        .then(1000)
        .otherwise(pl.col("Cells_0"))
        .alias("Cells_0")
    )
    other = output.with_name("other")
    fit((checkpoint, changed, other))
    with np.load(output / "model.npz") as first, np.load(other / "model.npz") as second:
        for name in first.files:
            np.testing.assert_array_equal(first[name], second[name])


@pytest.mark.parametrize(
    "context,stage", [("different", "raw-wells"), ("assay-one", "post-Harmony")]
)
def test_context_or_stage_mismatch_rejected(prepared, context, stage):
    _, query, output = prepared
    fit(prepared)
    with pytest.raises(ValueError, match="Context and input stage"):
        workflow.apply_dataset(output, query, context=context, input_stage=stage)


@pytest.mark.parametrize("filename", workflow.REFERENCE_FILES)
def test_corrupt_reference_checkpoint_rejected(prepared, filename):
    checkpoint, _, output = prepared
    with (checkpoint / filename).open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(ValueError, match="checksum mismatch"):
        fit(prepared)
    assert not output.exists()


def test_missing_flags_and_mismatched_features_rejected(prepared):
    checkpoint, query, output = prepared
    with pytest.raises(ValueError):
        fit((checkpoint, query.drop("is_calibration"), output))
    with pytest.raises(ValueError, match="Missing features"):
        fit((checkpoint, query.drop("Cells_0"), output))
    assert not output.exists()


def test_outputs_never_overwritten(prepared):
    _, _, output = prepared
    fit(prepared)
    before = workflow.digest(output / "model.npz")
    with pytest.raises(FileExistsError):
        fit(prepared)
    assert workflow.digest(output / "model.npz") == before


def test_calibration_schema_and_checksum_rejected(prepared):
    _, _, output = prepared
    fit(prepared)
    manifest_path = output / "checkpoint.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["features"] = list(reversed(manifest["features"]))
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="schema mismatch"):
        apply(prepared)
    with (output / "model.npz").open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(ValueError, match="checksum mismatch"):
        apply(prepared)


def test_cli_fit_and_apply(prepared):
    checkpoint, query, output = prepared
    query_path = output.with_suffix(".parquet")
    query.write_parquet(query_path)
    common = [
        "--profiles",
        str(query_path),
        "--context",
        "assay-one",
        "--input-stage",
        "raw-wells",
    ]
    subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "fit",
            *common,
            "--reference",
            str(checkpoint),
            "--sameby",
            "Metadata_JCP2022",
            "--output",
            str(output),
        ],
        check=True,
    )
    result = output.with_name("applied.parquet")
    subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "apply",
            *common,
            "--calibration",
            str(output),
            "--output",
            str(result),
        ],
        check=True,
    )
    assert_frame_equal(pl.read_parquet(result), apply(prepared))


def test_wrong_input_stage_cannot_fit(prepared):
    checkpoint, query, output = prepared
    with pytest.raises(ValueError, match="Input stage"):
        workflow.fit_dataset(
            checkpoint,
            query,
            output,
            context="assay-one",
            input_stage="post-Harmony",
            sameby=["Metadata_JCP2022"],
        )
    assert not output.exists()


def test_cli_prepare_binds_existing_transform(prepared):
    checkpoint, query, _ = prepared
    source = checkpoint.with_name("query.parquet")
    query.write_parquet(source)
    output = checkpoint.with_name("another_reference")
    subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "prepare",
            "--transform",
            str(checkpoint / "transform"),
            "--profiles",
            str(source),
            "--reference-id",
            "another",
            "--input-stage",
            "raw-wells",
            "--output",
            str(output),
        ],
        check=True,
    )
    manifest = workflow.read_manifest(output, "reference", workflow.REFERENCE_FILES)
    assert manifest["reference_id"] == "another"
    assert pl.read_parquet(output / "profiles.parquet").height == query.height
