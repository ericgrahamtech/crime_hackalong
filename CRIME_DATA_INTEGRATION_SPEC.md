# Spec: Wire real crime data into the CA cropland/Leaflet map

## Context: what's already built

Two things exist and are working:

1. **`cropland_utils.py`** — a tested wrapper around USDA's CropScape/CDL
   image + stats services and Census TIGERweb (county boundaries/extents).
   Every function in it was built against live-verified request/response
   shapes and has unit tests against fixtures matching those shapes. Treat
   this as stable; you shouldn't need to touch it for a crime-data
   integration except possibly to add a new, analogous "geography lookup"
   helper if the crime data's geography needs one that doesn't exist yet
   (e.g. a ZCTA/ZIP boundary fetcher, parallel to `get_ca_counties_geojson`).

2. **`leaflet_ca_map.py`** — standalone Streamlit + folium app
   (`streamlit run leaflet_ca_map.py`). Currently has two real layers and
   one stub:
   - A statewide CA county choropleth, colored by a crop-composition metric
     (`data/ca_county_crop_stats_{year}.csv`, built by
     `pull_ca_county_crop_stats.py`).
   - A per-county detailed crop-type image overlay (`cdl.get_county_crop_map`),
     auto-sized to approximate the CDL's native ~30m/pixel resolution.
   - **A crime-data layer that's a stub — this is what you're filling in.**
     `add_crime_layer(m, df, geography, geojson)` currently only implements
     `geography="county"`, running on `mock_crime_df()` (five hardcoded,
     fabricated county counts, clearly labeled fake in the UI). `"zip"` and
     `"point"` both currently just raise `NotImplementedError` with a note
     on what each would need.

A prior version of this project explored a point-radius "hotspot" overlay
(pin a location, see real crop colors within N miles) but it's been pulled
out of the UI for now — the underlying functions
(`cdl.point_radius_bbox`, `cdl.get_point_radius_crop_map`) are still in
`cropland_utils.py`, tested, and ready to be reused if/when point-level
crime data makes a "what's near this incident" view worth building again.
Don't rebuild that from scratch if it comes up — it already exists.

## The integration contract (this is what matters regardless of data source)

Data source(s) for the crime statistics are still being sorted out — that
context will be supplied separately. What's fixed, and shouldn't change no
matter which source is chosen, is the shape the map layer needs:

**If the data is county-level** (the easiest path — this branch already
renders): produce a DataFrame with
- `fips` — 5-digit, **zero-padded string**, matching the `GEOID` field from
  `cdl.get_ca_counties_geojson()` (e.g. `"06019"`, not `6019`). **Read the
  NOTE at the top of `pull_ca_county_crop_stats.py` about `pd.read_csv`
  silently dropping the leading zero on this column — the same gotcha
  applies to any new county-keyed CSV you write; always
  `dtype={"fips": str}` on both write and read.**
- a value column (`case_count` is what `add_crime_layer` currently expects;
  rename/extend as needed, just keep `add_crime_layer`'s county branch in
  sync with whatever column name you settle on).

Load it the same way `load_ca_crop_stats` loads the crop CSV in
`leaflet_ca_map.py`: an `@st.cache_data`-wrapped function reading from
`data/`, returning `None` if the file doesn't exist yet, with a visible
"not available yet" message in the UI rather than a crash.

**If the data is ZIP-level:** the `"zip"` branch needs Census ZCTA
boundaries as the join target instead of counties. TIGERweb (the same
service `get_ca_counties_geojson` already uses) has a ZCTA layer in the
same `tigerWMS_Current/MapServer` service — you'll want an analogous
`get_ca_zctas_geojson()`-type helper, then a choropleth or marker layer
keyed on ZCTA code the same way the county one is keyed on GEOID.

**If the data is point-level (lat/lon incidents):** don't plot exact
incident coordinates directly — that's a real re-identification risk for
trafficking victims. Aggregate to county/ZIP, or deliberately bin/jitter
before display. `cdl.sample_grid_in_radius` and the point-radius overlay
functions mentioned above are relevant building blocks if a "candidate
area near this point" view is wanted instead of exact pins.

## Standing items (not related to which data source gets picked)

- **`Human Traffic data.ipynb`** is sitting in the repo, untracked in git,
  with a hardcoded API key in two cells. Whether or not its approach ends
  up being used, that key should be scrubbed or the notebook removed before
  it risks getting committed. Any new pull script should follow the
  existing convention in this repo: secrets go in `.env` (already
  gitignored), never hardcoded in a script or notebook.
- If you write a new data-pull script, mirror the style already established
  by `pull_ca_county_crop_stats.py`: a `main(...)` function, `argparse` CLI,
  progress printed per step, writes to `data/`, and — if it's a multi-item
  batch (many counties/ZIPs/agencies) — a `progress_callback` pattern like
  `cdl.build_ca_county_crop_stats` uses, so a future in-app "compute now"
  fallback can reuse the same loop instead of duplicating it.
- Once real data is wired in, remove the `st.warning(...)` "MOCK
  placeholder" banner near the top of `leaflet_ca_map.py` — don't leave a
  "this is fake" disclaimer sitting over real data.

## Verification bar to hold

Everything else in this repo was built by: verifying the actual data
format/API response live before writing parsing code against it (not
guessing), unit-testing the parsing/aggregation logic against fixtures
shaped like the confirmed real response, running `python -m py_compile` and
`python -m pyflakes` on everything touched, and being explicit in
docstrings/comments about what's been verified versus assumed. Hold
whatever gets built here to the same bar, especially any new geographic
join (county/ZIP matching is where subtle bugs hide — e.g. name mismatches
like "Fresno County" vs "Fresno", or FIPS losing a leading zero).

## Explicitly out of scope for this pass

- Multiple pin-drop UI for crime sites — intentionally not being built
  right now.
- Building out both `"zip"` and `"point"` branches speculatively — build
  whichever one actually matches the real data's shape once that's known,
  not all three defensively.
