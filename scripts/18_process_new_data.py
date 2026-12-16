#!/usr/bin/env jupyter
# ---
# title: Process new data with the JUMP pipeline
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
# If you profiled your own plates with Cell Painting, you may want to compare them with JUMP. Your profiles can only be compared with
# JUMP's after they go through the same processing steps, *with the same parameters*. This notebook applies the
# JUMP compound pipeline to new well-level profiles. It then checks the result against the files JUMP published.
#
# ## Before you start
#
# For the separate frozen-reference workflow (save transformations once, calibrate
# each new dataset, and apply the saved fits during processing), see
# [Trommel + Kotva](https://broadinstitute.github.io/jump_hub/howto/notebooks/19_calibrate_with_kotva.html).
# It is an experimental alternative, not an exact out-of-sample Harmony transform.
#
# JUMP profiles are produced by three consecutive pipelines (see the [FAQ](https://broadinstitute.github.io/jump_hub/explanations/FAQ.html#what-are-the-data-analysis-pipelines-that-convert-raw-profiles-into-well-level-profiles)):
#
# 1. **CellProfiler** ([JUMP production pipelines](https://github.com/broadinstitute/imaging-platform-pipelines/tree/master/JUMP_production)): illumination correction, segmentation and single-cell feature extraction.
# 2. **profiling-recipe** ([permalink](https://github.com/jump-cellpainting/profiling-recipe/tree/51a3a4b36814c0a721a2062928a703ea46c169c4)): aggregation of single cells into one profile per well.
# 3. **jump-profiling-recipe** ([repository](https://github.com/broadinstitute/jump-profiling-recipe)): normalization, transformation, feature selection and batch correction of the well-level profiles.
#
# This notebook covers the third pipeline. It assumes your data already went through the first two, so you have:
#
# - One row per well, with the **same CellProfiler feature names** as JUMP (for example `Cells_AreaShape_Area`).
# - `Metadata_Source`, `Metadata_Plate` and `Metadata_Well` columns.
# - A perturbation identifier column (`Metadata_JCP2022` here). Every plate needs **negative control wells** (DMSO for compounds).
#
# Changing the cell line, microscope, staining protocol or CellProfiler pipeline creates differences that no amount
# of post-processing can fully undo. The steps below make the numbers comparable, but they cannot make the experiments identical.
#
# ## Which steps can be reused?
#
# The public `compound` profiles were produced by the pipeline `profiles_var_mad_int_featselect_harmony`.
# Each suffix is one step. Some steps use only the plate itself; others are fitted on the whole JUMP dataset:
#
# | Step | What it does | Fitted on | How to apply it to new data |
# |------|--------------|-----------|-----------------------------|
# | `var` | Drop features with zero or near-constant variation in any plate | All JUMP plates | Keep JUMP's feature list |
# | `mad` | Subtract each plate's DMSO median and divide by its DMSO median absolute deviation | Each plate | Recompute on each of your plates |
# | `int` | Rank-based inverse normal transformation of each feature | All JUMP wells | Rank your values within JUMP's distribution |
# | `featselect` | Drop low-variance, highly correlated and blocklisted features | All JUMP wells | Keep JUMP's feature list |
# | `harmony` | Batch correction across sources | All JUMP wells | Rerun jointly with JUMP (see the end of this notebook) |
#
# The first four steps can be reproduced (to float32 precision) by reusing what JUMP fitted, so we do them here. Harmony has no
# way to transform new samples without refitting, so the final section explains the options.

# %% Imports
import matplotlib.pyplot as plt
import numpy as np
import polars as pl
import requests
from scipy.stats import median_abs_deviation, norm

# %% [markdown]
# ## Locate JUMP's published files
#
# We take the compound profiles from the version-controlled manifest. The Cell Painting Gallery also publishes the
# output of every intermediate step next to the final file. We use them to read JUMP's fitted feature lists and
# value distributions, and to check our results.

# %% Locate the JUMP compound pipeline outputs
INDEX_FILE = "https://raw.githubusercontent.com/jump-cellpainting/datasets/v0.11.0/manifests/profile_index.json"
profile_index = requests.get(INDEX_FILE).json()
compound = next(entry for entry in profile_index if entry["subset"] == "compound")
# The Cell Painting Gallery moved these profiles from cpg0016-jump-assembled to cpg0016-jump.
compound_url = compound["url"].replace("/cpg0016-jump-assembled/", "/cpg0016-jump/")
JUMP_DIR = compound_url.rsplit("/", 1)[0]
print(compound_url)
print("Recipe:", compound["recipe_permalink"])

for step in [
    "profiles",
    "profiles_var",
    "profiles_var_mad",
    "profiles_var_mad_int",
    "profiles_var_mad_int_featselect",
]:
    print(f"{JUMP_DIR}/{step}.parquet")

# %% [markdown]
# Reading a Parquet schema downloads only the column names, not the data. The columns of `profiles_var` are the
# features that survived the `var` step. The columns of `profiles_var_mad_int_featselect` are the features that
# survived `featselect`, in the order Harmony uses.


# %% Get JUMP's feature lists
def feature_columns(url: str) -> list[str]:
    return [
        col for col in pl.read_parquet_schema(url) if not col.startswith("Metadata")
    ]


var_features = feature_columns(f"{JUMP_DIR}/profiles_var.parquet")
featselect_features = feature_columns(
    f"{JUMP_DIR}/profiles_var_mad_int_featselect.parquet"
)
print(
    f"{len(var_features)} features after `var`, {len(featselect_features)} after `featselect`"
)

# %% [markdown]
# ## Load the new data
#
# For this example we pretend that one JUMP plate is new data. That lets us check every step against JUMP's published output.
# The well-level profiles of each plate are on the Cell Painting Gallery under
# `cpg0016-jump/<source>/workspace/profiles/<batch>/<plate>/<plate>.parquet`, and the perturbation in each well is in
# the [JUMP metadata](https://github.com/jump-cellpainting/datasets/tree/v0.11.0/metadata).
#
# **To use your own data**, replace this cell with one that loads your well-level profiles into `new_profiles`,
# with the columns listed above. Set `NEGCON` to the identifier of your negative control wells.

# %% Load the example plate and its metadata
METADATA = (
    "https://raw.githubusercontent.com/jump-cellpainting/datasets/v0.11.0/metadata"
)
NEGCON = "JCP2022_033924"  # DMSO
SOURCE, PLATE = "source_2", "1053597806"

batch = (
    pl.read_csv(f"{METADATA}/plate.csv.gz")
    .filter(pl.col("Metadata_Source") == SOURCE, pl.col("Metadata_Plate") == PLATE)
    .item(0, "Metadata_Batch")
)
wells = pl.read_csv(f"{METADATA}/well.csv.gz").filter(pl.col("Metadata_Plate") == PLATE)
raw = pl.read_parquet(
    f"https://cellpainting-gallery.s3.amazonaws.com/cpg0016-jump/{SOURCE}/workspace/profiles/{batch}/{PLATE}/{PLATE}.parquet"
)
new_profiles = raw.join(
    wells, on=["Metadata_Source", "Metadata_Plate", "Metadata_Well"], how="left"
)
print(new_profiles.shape)

# %% [markdown]
# ## Check the input
#
# Like the recipe, we drop wells without a usable perturbation identifier: missing, untreated, unknown or bad
# constructs ([source](https://github.com/broadinstitute/jump-profiling-recipe/blob/v0.6.0/src/jump_profiling_recipe/preprocessing/metadata.py#L26-L28)). We also check that every feature JUMP uses exists
# and has no missing values, and that every plate has negative controls.

# %% Validate the input
EXCLUDED = [
    "JCP2022_999999",
    "JCP2022_UNKNOWN",
    "JCP2022_900001",
]  # untreated, unknown, bad construct
new_profiles = new_profiles.filter(
    pl.col("Metadata_JCP2022").is_not_null(),
    ~pl.col("Metadata_JCP2022").is_in(EXCLUDED),
)

missing = sorted(set(var_features) - set(new_profiles.columns))
assert not missing, f"{len(missing)} JUMP features are missing, e.g. {missing[:5]}"

n_null = (
    new_profiles.select(pl.col(var_features).is_null() | pl.col(var_features).is_nan())
    .sum()
    .sum_horizontal()
    .item()
)
assert n_null == 0, f"{n_null} missing or NaN feature values"

negcon_per_plate = new_profiles.group_by("Metadata_Plate").agg(
    n_wells=pl.len(), n_negcon=(pl.col("Metadata_JCP2022") == NEGCON).sum()
)
assert (negcon_per_plate["n_negcon"] > 0).all(), "Some plates have no negative controls"
negcon_per_plate

# %% [markdown]
# ## `var` and `mad`: per-plate normalization
#
# We keep JUMP's variant features. Then, for each plate, we subtract the median of its negative control wells and divide by their
# median absolute deviation (MAD). The compound pipeline uses only negative controls for these statistics
# (`"use_mad_negcon": true` in the
# [configuration](https://github.com/broadinstitute/jump-profiling-recipe/blob/v0.6.0/inputs/config/compound.json)),
# and the MAD is *not* rescaled by 1.4826
# ([source](https://github.com/broadinstitute/jump-profiling-recipe/blob/v0.6.0/src/jump_profiling_recipe/preprocessing/stats.py#L75-L78)).
#
# JUMP dropped any feature whose MAD was zero on *any* of its plates. If one of your plates has a zero MAD in a JUMP
# feature, the division gives infinity. That usually means the plate has too few control wells or a technical problem.


# %% MAD-normalize each plate against its negative controls
def mad_normalize(
    profiles: pl.DataFrame, features: list[str], negcon: str
) -> pl.DataFrame:
    plates = []
    for (plate_id,), plate in profiles.group_by(
        ["Metadata_Plate"], maintain_order=True
    ):
        controls = (
            plate.filter(pl.col("Metadata_JCP2022") == negcon)
            .select(features)
            .to_numpy()
        )
        median = np.median(controls, axis=0)
        mad = median_abs_deviation(controls, axis=0)
        zero_mad = [feat for feat, value in zip(features, mad) if value == 0]
        assert not zero_mad, f"Plate {plate_id}: zero control MAD in {zero_mad[:5]}"
        values = (plate.select(features).to_numpy() - median) / mad
        plates.append(
            plate.select(pl.col("^Metadata_.*$")).hstack(
                pl.DataFrame(values.astype(np.float32), schema=features)
            )
        )
    return pl.concat(plates)


normalized = mad_normalize(new_profiles, var_features, NEGCON)
normalized.select(pl.col("^Metadata_.*$"), *var_features[:3]).head()

# %% [markdown]
# ## `int`: rank within JUMP's distribution
#
# The recipe ranks every value of a feature among all of JUMP's ~800,000 wells, then converts the rank to a
# normal quantile ([source](https://github.com/broadinstitute/jump-profiling-recipe/blob/v0.6.0/src/jump_profiling_recipe/preprocessing/transform.py#L12-L55)):
#
# $$\mathrm{INT}(x) = \Phi^{-1}\left(\frac{\mathrm{rank}(x) - 3/8}{n + 1/4}\right)$$
#
# Running this on your data alone would rank your wells among themselves. Their values would then depend on what else is in
# your experiment. Instead we rank each value among JUMP's MAD-normalized values (`profiles_var_mad`). That is what
# you would get by adding your wells to JUMP before the transformation, because a few extra wells barely change the
# ranks of 800,000.
#
# We need only the features that survive `featselect`. We stream JUMP's columns in chunks to keep memory low (each
# feature is ~4 MB to download).


# %% Rank-based inverse normal transformation against the JUMP reference
def jump_rank_int(values: np.ndarray, reference: np.ndarray) -> np.ndarray:
    reference = np.sort(reference)
    # Ties get the average rank (1-based); the recipe breaks them at random.
    rank = (
        np.searchsorted(reference, values, "left")
        + np.searchsorted(reference, values, "right")
    ) / 2 + 0.5
    return norm.ppf((rank - 3 / 8) / (len(reference) + 1 / 4))


CHUNK = 100
new_int = np.empty((len(normalized), len(featselect_features)), dtype=np.float32)
for start in range(0, len(featselect_features), CHUNK):
    chunk = featselect_features[start : start + CHUNK]
    reference = pl.read_parquet(f"{JUMP_DIR}/profiles_var_mad.parquet", columns=chunk)
    for offset, feature in enumerate(chunk):
        new_int[:, start + offset] = jump_rank_int(
            normalized[feature].to_numpy(), reference[feature].to_numpy()
        )

# %% [markdown]
# ## `featselect`
#
# We already transformed only JUMP's selected features, so this step consists of keeping JUMP's feature order.

# %% Assemble the processed profiles
processed = pl.concat(
    [
        normalized.select(pl.col("^Metadata_.*$")),
        pl.DataFrame(new_int, schema=featselect_features),
    ],
    how="horizontal",
)
processed.select(pl.col("^Metadata_.*$"), *featselect_features[:3]).head()

# %% [markdown]
# ## Check against JUMP
#
# Because our example plate is part of JUMP, its processed profiles should match the published
# `profiles_var_mad_int_featselect` file. The only expected differences are float32 rounding and the handling of ties.
#
# With your own data, skip this cell: no published values exist to compare against.

# %% Compare with the published profiles
published = pl.read_parquet(
    f"{JUMP_DIR}/profiles_var_mad_int_featselect.parquet",
    columns=["Metadata_Plate", "Metadata_Well", *featselect_features],
).filter(pl.col("Metadata_Plate") == PLATE)
paired = processed.join(
    published, on=["Metadata_Plate", "Metadata_Well"], suffix="_jump"
)
ours = paired.select(featselect_features).to_numpy()
theirs = paired.select(
    [f"{feature}_jump" for feature in featselect_features]
).to_numpy()
print(
    f"{len(paired)} of {len(processed)} wells matched, maximum absolute difference: {np.abs(ours - theirs).max():.2g}"
)

# %%
feature = "Cells_Intensity_MeanIntensity_DNA"
fig, axes = plt.subplots(1, 2, figsize=(9, 4))
axes[0].scatter(normalized[feature], processed[feature], s=8)  # same row order
axes[0].set(
    xlabel=f"{feature} after `mad`", ylabel="after `int`", title="Rank transformation"
)
axes[1].scatter(paired[f"{feature}_jump"], paired[feature], s=8)
axes[1].axline((0, 0), slope=1, color="grey", linestyle="--")
axes[1].set(xlabel="published by JUMP", ylabel="this notebook", title=feature)
fig.tight_layout()

# %% [markdown]
# Your profiles are now in the same feature space and on the same scale as JUMP's `profiles_var_mad_int_featselect`.
# You can concatenate them with that file and use the other tutorials, e.g.
# [calculate phenotypic activity](https://broadinstitute.github.io/jump_hub/howto/notebooks/13_calculate_activity.html) on your plates, or compare your compounds to JUMP's.
# Save them with `processed.write_parquet("my_profiles_var_mad_int_featselect.parquet")`.
#
# ## Batch correction with Harmony
#
# The public `compound` profiles have one more step, [Harmony](https://github.com/slowkow/harmonypy), which removes
# differences between sources. Harmony clusters all wells together and corrects each batch towards the clusters,
# so its output for a well depends on every other well. There is no fitted model to apply to new wells. You have
# two options:
#
# 1. **Compare before batch correction.** Use the profiles from this notebook with JUMP's `profiles_var_mad_int_featselect`.
#    This is exact and cheap, but differences between your lab and JUMP's sources remain. Check how your negative controls
#    compare with JUMP's before you draw conclusions.
# 2. **Rerun the pipeline with your data added.** The jump-profiling-recipe includes a
#    [converter](https://github.com/broadinstitute/jump-profiling-recipe/blob/main/DOCUMENTATION.md#converting-non-jump-data)
#    that puts your profiles in the JUMP layout, so you can add them as one more source:
#
#    ```bash
#    git clone https://github.com/broadinstitute/jump-profiling-recipe.git
#    cd jump-profiling-recipe
#    pixi install
#    source download_data.sh compound  # JUMP's plates, into inputs/profiles/
#    # my_files.txt lists your plate files, stored as <batch>/<plate>/<file>
#    pixi run python -m jump_profiling_recipe.cli.converter convert my_files.txt \
#        --output-dir inputs/profiles/MY_LAB/workspace \
#        --source MY_LAB \
#        --default-plate-type COMPOUND \
#        --jcp2022-cols Metadata_JCP2022 \
#        --mandatory-feature-cols-file inputs/metadata/cpg0016_mandatory_feature_columns_without_image_columns.txt
#    ```
#
#    Then copy `inputs/config/compound.json`, add `"MY_LAB"` to `sources` and set `"search_additional_metadata": true`
#    (as in [`jump_addons.json`](https://github.com/broadinstitute/jump-profiling-recipe/blob/main/inputs/config/jump_addons.json)),
#    and run `pixi run snakemake -c4 --configfile inputs/config/my_compound.json`.
#
#    This refits every step on JUMP plus your data, so the JUMP profiles change too. Compare your wells with the JUMP
#    wells *from the same run*, not with the published file. JUMP's compound profiles alone are ~10 GB, so
#    plan for a large machine. The recipe recognizes negative controls by their identifier, so label your DMSO wells
#    `JCP2022_033924` like JUMP's.
#
# ## Other JUMP datasets
#
# The ORF and CRISPR profiles use longer pipelines (`profiles_wellpos_cc_var_mad_outlier_featselect_sphering_harmony`,
# plus chromosome arm correction for CRISPR). They include well position correction, cell count regression, outlier
# removal and sphering, and their MAD statistics use all wells rather than controls. You can find the steps in the
# `config_permalink` of each [manifest entry](https://broadinstitute.github.io/jump_hub/howto/notebooks/11_retrieve_profiles.html). Apply the same reasoning: recompute per-plate steps on your plates,
# reuse JUMP's feature lists, and refit dataset-wide transformations together with JUMP.
