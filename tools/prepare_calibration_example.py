"""Rebuild the real, preprocessed example for notebook 19. Run with uv run."""

from pathlib import Path
import json

import numpy as np
import pandas as pd
import polars as pl
import pooch
from sklearn.decomposition import PCA
from trommel import Estimator, FrozenINT, Pipeline, PlateMAD


def main():
    SOURCE = "source_2"
    NEGCON = "JCP2022_033924"
    KEYS = ["Metadata_Source", "Metadata_Plate", "Metadata_Well"]
    PLATES = [
        ("20210614_Batch_1", "1053600674", "reference", "1c5e133cc4a441548e5f1b4034b49fbb2be801f97cd9c8cabddb089fb01fa5d9"),
        ("20210621_Batch_3", "1053599503", "reference", "78056790042215f21fb327be0b64e86a4907fc443a5472b851a0d7f7658c9dab"),
        ("20210712_Batch_5", "1053597936", "query", "e0b2c4f0a39a9a669d545bbae6725e835ca82d3a18ed3711eb2d8fc8281d0050"),
    ]
    METADATA = "https://raw.githubusercontent.com/jump-cellpainting/datasets/v0.11.0/metadata/"
    CACHE = pooch.os_cache("jump-hub-notebook19")
    download_records = []


    def fetch(url, name, checksum):
        path = pooch.retrieve(
            url, known_hash=f"sha256:{checksum}", fname=name, path=CACHE,
            downloader=pooch.HTTPDownloader(timeout=180), progressbar=False,
        )
        download_records.append({"url": url, "sha256": checksum, "file": name})
        return path


    wells = pl.read_csv(fetch(
        METADATA + "well.csv.gz", "well.csv.gz",
        "fde9fe0678b8d9973f17e106e4cf7e62017110ee3b700f10e27122e1d5f291a1",
    ))
    frames = {}
    for batch, plate, role, checksum in PLATES:
        url = f"https://cellpainting-gallery.s3.amazonaws.com/cpg0016-jump/{SOURCE}/workspace/profiles/{batch}/{plate}/{plate}.parquet"
        raw = pl.read_parquet(fetch(url, plate + ".parquet", checksum))
        annotated = raw.join(wells, on=KEYS, how="left", validate="1:1")
        frames[plate] = annotated.filter(
            pl.col("Metadata_JCP2022").is_not_null(),
            ~pl.col("Metadata_JCP2022").is_in(["JCP2022_999999", "JCP2022_UNKNOWN", "JCP2022_900001"]),
        )
    reference_plates = [plate for _, plate, role, _ in PLATES if role == "reference"]
    query_plate = next(plate for _, plate, role, _ in PLATES if role == "query")


    candidate_features = sorted(
        name for name in frames[reference_plates[0]].columns
        if name.startswith(("Cells_", "Cytoplasm_", "Nuclei_"))
        and all(name in frame.columns and frame.schema[name].is_numeric() for frame in frames.values())
    )
    usable = np.ones(len(candidate_features), dtype=bool)
    for frame in frames.values():
        values = frame.select(candidate_features).to_numpy()
        controls = frame.filter(pl.col("Metadata_JCP2022") == NEGCON).select(candidate_features).to_numpy()
        control_mad = np.median(np.abs(controls - np.median(controls, axis=0)), axis=0)
        usable &= np.isfinite(values).all(axis=0) & np.isfinite(control_mad) & (control_mad > 0)
    eligible = np.array(candidate_features)[usable].tolist()
    random = np.random.default_rng(42)
    input_features = []
    for prefix in ("Cells_", "Cytoplasm_", "Nuclei_"):
        candidates = [name for name in eligible if name.startswith(prefix)]
        input_features.extend(random.choice(candidates, size=min(24, len(candidates)), replace=False).tolist())
    raw_reference = pl.concat([frames[plate].select(KEYS + ["Metadata_JCP2022"] + input_features) for plate in reference_plates])
    raw_query = frames[query_plate].select(KEYS + ["Metadata_JCP2022"] + input_features)
    anchor_ids = sorted(
        (set(raw_reference["Metadata_JCP2022"]) & set(raw_query["Metadata_JCP2022"])) - {NEGCON}
    )
    print(f"{len(input_features)} features and {len(anchor_ids)} shared anchors")


    pipeline = Pipeline([
        PlateMAD(by=["Metadata_Source", "Metadata_Plate"], controls={"Metadata_JCP2022": [NEGCON]}, min_controls=16),
        FrozenINT(),
        Estimator(PCA(n_components=32, svd_solver="full"), name="pca"),
    ], features=input_features)
    frozen = pipeline.fit_reference(raw_reference, provenance={
        "dataset": "JUMP source_2 TARGET2 miniature reference", "reference_plates": reference_plates,
        "input_stage": "aggregated-wells", "downloads": download_records,
    })
    feature_columns = frozen.output_features
    reference = frozen.transform(raw_reference).to_pandas()
    query = frozen.transform(raw_query).to_pandas()

    selected_compounds = np.random.default_rng(42).choice(anchor_ids, size=32, replace=False).tolist()
    anchors = selected_compounds[:24]
    profiles = []
    for frame, is_reference in [(reference, True), (query, False)]:
        means = frame.groupby("Metadata_JCP2022")[feature_columns].mean().loc[selected_compounds]
        means = means.reset_index().rename(columns={"Metadata_JCP2022": "compound"})
        means["is_reference"] = is_reference
        means["is_calibration"] = means["compound"].isin(anchors)
        profiles.append(means)
    example = pd.concat(profiles, ignore_index=True)
    example = example[["compound", "is_reference", "is_calibration"] + feature_columns]
    destination = Path(__file__).resolve().parents[1] / "howto/notebooks/calibration_example.csv"
    example.to_csv(destination, index=False, float_format="%.8g")
    print(f"Saved {len(example)} rows to {destination}")
    example = pd.read_csv(destination)
    example.loc[example["is_reference"], ["compound"] + feature_columns].to_csv(
        destination.with_name("calibration_reference.csv"), index=False,
    )
    destination.with_name("calibration_anchors.json").write_text(json.dumps(anchors, indent=2) + "\n")
    example.loc[~example["is_reference"], ["compound"] + feature_columns].to_csv(
        destination.with_name("calibration_query.csv"), index=False,
    )


if __name__ == "__main__":
    main()
