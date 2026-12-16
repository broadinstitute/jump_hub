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
# Use a saved JUMP reference, preprocessed query profiles, and shared calibration
# controls. The controls must be measured in both datasets. Fit a new calibration
# for each pair of query data and reference data. The example uses a small JUMP
# reference. It does not use the published JUMP Harmony coordinates. Both tables
# must come from the same saved reference transform.

# %% Imports
import pandas as pd
from kotva import calibrate

# %% [markdown]
# ## 1. Choose the reference and calibration compounds
# The reference and query tables contain a `compound` column and the same numeric
# feature columns. Matching names are not enough because both tables must use the
# same fitted transform. Replace the example files with your own reference,
# query, and list of shared calibration compounds.

# %%
jump_dataset = "jump_reference_example"
DATA_URL = (
    "https://raw.githubusercontent.com/broadinstitute/jump_hub/"
    "6a7b33a8e0c7eb02ccf3a4f8ee7a33336a5020ab/howto/notebooks"
)
reference = pd.read_csv(f"{DATA_URL}/calibration_reference.csv")
query = pd.read_csv(f"{DATA_URL}/calibration_query.csv")
calibration_compounds = pd.read_json(
    f"{DATA_URL}/calibration_anchors.json", typ="series"
).tolist()

# %% [markdown]
# ## 2. Fit and apply the calibration
# Mark the shared calibration compounds in both tables. Kotva fits the calibration
# from those rows and applies it to every query row. The reference rows stay
# unchanged.

# %%
profiles = pd.concat(
    [
        reference.assign(is_reference=True),
        query.assign(is_reference=False),
    ],
    ignore_index=True,
)
meta = profiles[["compound", "is_reference"]].copy()
meta["is_calibration"] = meta["compound"].isin(calibration_compounds)
features = reference.columns.drop("compound").tolist()
calibrated = calibrate(meta, profiles[features], sameby=["compound"])
query[features] = calibrated[~meta["is_reference"]]
query.head()

# %% [markdown]
# ## 3. Export the calibrated profiles
# Fit a new calibration when you change the JUMP reference or the assay context.
# Load the matching reference and compatible query profiles, and provide the
# shared calibration compounds again. Do not reuse a calibration with a different
# reference.

# %%
query.to_csv(f"{jump_dataset}_calibrated_profiles.csv", index=False)
