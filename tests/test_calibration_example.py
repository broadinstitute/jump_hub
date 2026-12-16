"""Offline checks for the small real-data calibration example."""

from pathlib import Path
import json

import numpy as np
import pandas as pd
from kotva import SharedCompoundCalibrator, calibrate


EXAMPLE = (
    Path(__file__).resolve().parents[1] / "howto/notebooks/calibration_example.csv"
)


def test_example_calibration_and_reuse(tmp_path):
    profiles = pd.read_csv(EXAMPLE)
    metadata_columns = ["compound", "is_reference", "is_calibration"]
    meta = profiles[metadata_columns]
    feats = profiles.drop(columns=metadata_columns)
    assert feats.shape == (64, 32)
    assert np.isfinite(feats.to_numpy()).all()
    assert meta["is_reference"].dtype == bool
    assert meta["is_calibration"].dtype == bool
    assert not meta.duplicated(["compound", "is_reference"]).any()
    assert "JCP2022_033924" not in set(meta["compound"])
    reference_mask = meta["is_reference"]
    for role in (True, False):
        rows = meta.loc[reference_mask == role]
        assert len(rows) == 32
        assert rows["is_calibration"].sum() == 24
    anchors = meta.loc[meta["is_calibration"]]
    assert set(anchors.loc[anchors["is_reference"], "compound"]) == set(
        anchors.loc[~anchors["is_reference"], "compound"]
    )
    calibrated, model = calibrate(meta, feats, sameby=["compound"], return_model=True)
    np.testing.assert_allclose(calibrated[reference_mask], feats.loc[reference_mask])
    assert not np.allclose(calibrated[~reference_mask], feats.loc[~reference_mask])
    model_path = tmp_path / "calibration.npz"
    model.save(model_path)
    reused = SharedCompoundCalibrator.load(model_path).transform(
        feats.loc[~reference_mask].to_numpy(),
        feature_names=feats.columns.tolist(),
    )
    np.testing.assert_allclose(reused, calibrated[~reference_mask])
    query = pd.read_csv(EXAMPLE.with_name("calibration_query.csv"))
    reference = pd.read_csv(EXAMPLE.with_name("calibration_reference.csv"))
    supplied_anchors = json.loads(
        EXAMPLE.with_name("calibration_anchors.json").read_text()
    )
    features = feats.columns.tolist()
    assert list(query.columns) == ["compound"] + features
    np.testing.assert_allclose(query[features], feats.loc[~reference_mask])
    np.testing.assert_allclose(reference[features], feats.loc[reference_mask])
    combined = pd.concat(
        [
            reference.assign(is_reference=True),
            query.assign(is_reference=False),
        ],
        ignore_index=True,
    )
    supplied_meta = combined[["compound", "is_reference"]].copy()
    supplied_meta["is_calibration"] = supplied_meta["compound"].isin(supplied_anchors)
    pd.testing.assert_frame_equal(supplied_meta, meta)
    applied = calibrate(supplied_meta, combined[features], sameby=["compound"])
    np.testing.assert_allclose(applied, calibrated)
