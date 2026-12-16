#!/usr/bin/env jupyter
# ---
# title: Calibrate your data to a JUMP reference
# jupyter:
#   jupytext:
#     text_representation:
#       extension: .py
#       format_name: percent
#       format_version: '1.3'
#       jupytext_version: 1.17.2
#   kernelspec:
#     display_name: Python 3
#     language: python
#     name: python3
# ---

# %% [markdown]
# Start with an existing JUMP reference, your preprocessed profiles, and a list
# of shared anchors. Anchors may be negative or positive controls measured in
# both datasets. Fit a separate calibration for each query/JUMP reference pair.
# This example uses a small real-JUMP reference, not published JUMP/Harmony coordinates.

# %% Imports
import pandas as pd
from kotva import calibrate

# %% [markdown]
# ## 1. Choose the reference and anchors
# Both tables contain `compound` and the same numeric feature columns.
# Replace these files with your reference, query, and supplied anchor list.

# %%
jump_dataset = "jump_target2_example"
DATA_URL = (
    "https://raw.githubusercontent.com/broadinstitute/jump_hub/main/howto/notebooks"
)
reference = pd.read_csv(f"{DATA_URL}/calibration_reference.csv")
query = pd.read_csv(f"{DATA_URL}/calibration_query.csv")
anchors = pd.read_json(f"{DATA_URL}/calibration_anchors.json", typ="series").tolist()

# %% [markdown]
# ## 2. Fit and apply
# Mark the supplied anchors in both datasets. Kotva uses them to fit the
# calibration, then applies it to all query rows; the reference stays unchanged.

# %%
profiles = pd.concat(
    [
        reference.assign(is_reference=True),
        query.assign(is_reference=False),
    ],
    ignore_index=True,
)
meta = profiles[["compound", "is_reference"]].copy()
meta["is_calibration"] = meta["compound"].isin(anchors)
features = reference.columns.drop("compound").tolist()
calibrated = calibrate(meta, profiles[features], sameby=["compound"])
query[features] = calibrated[~meta["is_reference"]]
query.head()

# %% [markdown]
# ## 3. Export calibrated profiles (optional)
# To target another JUMP dataset, load its reference and compatible preprocessed
# query profiles, supply their shared anchors, and fit again. Do not reuse a
# calibration across different reference spaces.

# %%
query.to_csv(f"{jump_dataset}_calibrated_profiles.csv", index=False)
