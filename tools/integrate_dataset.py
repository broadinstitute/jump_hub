"""Prepare a frozen checkpoint, fit one dataset's calibration, and reuse it."""

import argparse
import hashlib
import json
from importlib.metadata import version
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl
from kotva import SharedCompoundCalibrator, calibrate
from trommel import Reference


REFERENCE_FILES = ("transform/manifest.json", "transform/state.npz", "profiles.parquet")
CALIBRATION_FILES = ("transform/manifest.json", "transform/state.npz", "model.npz")


def digest(path):
    checksum = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def write_manifest(path, kind, files, **metadata):
    manifest = {
        "format_version": 1,
        "kind": kind,
        "packages": {name: version(name) for name in ("trommel", "kotva")},
        **metadata,
        "sha256": {name: digest(path / name) for name in files},
    }
    (path / "checkpoint.json").write_text(json.dumps(manifest, indent=2) + "\n")


def read_manifest(path, kind, files):
    path = Path(path)
    manifest = json.loads((path / "checkpoint.json").read_text())
    if manifest["format_version"] != 1 or manifest["kind"] != kind:
        raise ValueError("Unsupported checkpoint format or kind")
    for name in files:
        if digest(path / name) != manifest["sha256"][name]:
            raise ValueError(f"Checkpoint checksum mismatch: {name}")
    return manifest


def require_label(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty label")


def prepare_reference(transform, profiles, output, *, reference_id, input_stage):
    """Bind a frozen transformation to the reference profiles it produces.

    Supply complete reference plates at the transformation's input stage.
    This never fits reference parameters; pass an already fitted Reference.
    """
    require_label(reference_id, "reference_id")
    require_label(input_stage, "input_stage")
    processed = transform.transform(profiles)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    transform.save(output / "transform")
    processed.write_parquet(output / "profiles.parquet")
    write_manifest(
        output,
        "reference",
        REFERENCE_FILES,
        reference_id=reference_id,
        input_stage=input_stage,
        features=transform.output_features,
    )
    return processed


def fit_dataset(
    reference_path,
    query,
    output,
    *,
    context,
    input_stage,
    sameby,
    alpha=100.0,
    strength=0.5,
    local_steps=None,
):
    """Fit Kotva on explicit is_calibration rows, without refitting Trommel.

    Both checkpoint reference profiles and query metadata must contain boolean
    is_calibration flags. Fit one assay context at a time on complete plates.
    """
    require_label(context, "context")
    reference_path = Path(reference_path)
    manifest = read_manifest(reference_path, "reference", REFERENCE_FILES)
    if input_stage != manifest["input_stage"]:
        raise ValueError("Input stage does not match the reference checkpoint")
    transform = Reference.load(reference_path / "transform", local_steps=local_steps)
    features = transform.output_features
    if features != manifest["features"]:
        raise ValueError("Reference checkpoint feature schema mismatch")
    reference = pl.read_parquet(reference_path / "profiles.parquet")
    processed = transform.transform(query)
    reference_meta = reference.drop(features).to_pandas().assign(is_reference=True)
    query_meta = processed.drop(features).to_pandas().assign(is_reference=False)
    meta = pd.concat([reference_meta, query_meta], ignore_index=True)
    feats = pd.concat(
        [
            reference.select(features).to_pandas(),
            processed.select(features).to_pandas(),
        ],
        ignore_index=True,
    )
    calibrated, model = calibrate(
        meta,
        feats,
        sameby=sameby,
        alpha=alpha,
        strength=strength,
        return_model=True,
    )
    np.testing.assert_array_equal(
        calibrated[: len(reference)], feats.iloc[: len(reference)]
    )
    result = processed.with_columns(
        pl.DataFrame(calibrated[len(reference) :].astype(np.float32), schema=features)
    )
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    transform.save(output / "transform")
    model.save(output / "model.npz")
    result.write_parquet(output / "query_calibrated.parquet")
    write_manifest(
        output,
        "calibration",
        CALIBRATION_FILES,
        context=context,
        input_stage=input_stage,
        reference_id=manifest["reference_id"],
        reference_checkpoint_sha256=digest(reference_path / "checkpoint.json"),
        features=features,
        sameby=list(sameby),
        alpha=alpha,
        strength=strength,
    )
    return result


def apply_dataset(calibration_path, query, *, context, input_stage, local_steps=None):
    """Reuse one context's calibration on complete new plates, never refitting."""
    path = Path(calibration_path)
    manifest = read_manifest(path, "calibration", CALIBRATION_FILES)
    if context != manifest["context"] or input_stage != manifest["input_stage"]:
        raise ValueError("Context and input stage must match the fitted calibration")
    transform = Reference.load(path / "transform", local_steps=local_steps)
    model = SharedCompoundCalibrator.load(path / "model.npz")
    features = transform.output_features
    if features != manifest["features"] or features != list(model.feature_names_):
        raise ValueError("Calibration checkpoint feature schema mismatch")
    processed = transform.transform(query)
    calibrated = model.transform(
        processed.select(features).to_numpy(), feature_names=features
    )
    return processed.with_columns(pl.DataFrame(calibrated, schema=features))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser(
        "prepare", help="Bind an existing Trommel fit to reference data"
    )
    prepare.add_argument("--transform", required=True, type=Path)
    prepare.add_argument("--reference-id", required=True)
    fit = commands.add_parser("fit", help="Fit calibration for one new dataset")
    fit.add_argument("--reference", required=True, type=Path)
    fit.add_argument("--sameby", nargs="+", required=True)
    fit.add_argument("--alpha", type=float, default=100.0)
    fit.add_argument("--strength", type=float, default=0.5)
    apply = commands.add_parser("apply", help="Apply an existing dataset calibration")
    apply.add_argument("--calibration", required=True, type=Path)
    for command in (prepare, fit, apply):
        command.add_argument("--profiles", required=True, type=Path)
        command.add_argument("--input-stage", required=True)
        command.add_argument("--output", required=True, type=Path)
    for command in (fit, apply):
        command.add_argument("--context", required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Output already exists; use a new path")
    profiles = pl.read_parquet(args.profiles)
    if args.command == "prepare":
        prepare_reference(
            Reference.load(args.transform),
            profiles,
            args.output,
            reference_id=args.reference_id,
            input_stage=args.input_stage,
        )
    elif args.command == "fit":
        fit_dataset(
            args.reference,
            profiles,
            args.output,
            context=args.context,
            input_stage=args.input_stage,
            sameby=args.sameby,
            alpha=args.alpha,
            strength=args.strength,
        )
    else:
        result = apply_dataset(
            args.calibration,
            profiles,
            context=args.context,
            input_stage=args.input_stage,
        )
        with args.output.open("xb") as stream:
            result.write_parquet(stream)


if __name__ == "__main__":
    main()
