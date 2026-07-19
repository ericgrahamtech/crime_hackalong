"""
leaflet_ca_map.py

Standalone Leaflet map (via folium + streamlit-folium) focused on
California, built for the human-trafficking / agricultural-labor project.

Layers:
    1. Statewide choropleth of CA counties, colored by a crop-composition
       metric from the Cropland Data Layer (see cropland_utils.py and
       pull_ca_county_crop_stats.py).
    2. A per-county detailed crop-type image overlay (the same PNG export
       used in the hackathon EDA dashboard's Cropland tab), toggled for one
       selected county at a time via the sidebar. This is the primary/most
       detailed layer -- get_county_crop_map now auto-sizes each export to
       approximate the CDL's native ~30m/pixel resolution (capped by the
       image service's own size limit) instead of a fixed resolution, so
       small counties render at true native detail and even large counties
       get the best the service can give.
    3. A crime-data layer -- currently a MOCK placeholder, since the
       geography format (county / ZIP / point) the other subteam will
       deliver isn't decided yet. add_crime_layer() below is written as a
       small dispatcher so swapping in their real data later means calling
       it with a different `geography` argument, not redesigning the map.

Note: cropland_utils.py also has point_radius_bbox() / get_point_radius_crop_map(),
which do the same detailed-overlay trick for an arbitrary lat/lon + radius
instead of a whole county. That's not wired into this app's UI right now
(we're focused on the cropland side; the crime-data pins will come from the
other subteam later) -- but the capability is there and tested for when
point-level crime data lands and geography="point" in add_crime_layer needs
a "what's nearby" view.

Run with:
    streamlit run leaflet_ca_map.py

First-time setup: run `python pull_ca_county_crop_stats.py` once to build
the statewide choropleth data (or use the in-app "Compute now" fallback
below, which does the same thing but is slower to run inside a page load
than as a one-off script).
"""

import os

import folium
import pandas as pd
import streamlit as st
from streamlit_folium import st_folium

import cropland_utils as cdl

st.set_page_config(page_title="CA Trafficking / Cropland Map", layout="wide")
st.title("California Cropland Layer -- Leaflet Map")
st.caption(
    "Statewide crop-composition choropleth from the USDA Cropland Data Layer, plus "
    "a per-county detailed crop-type image. Source: USDA NASS Cropland Data Layer; "
    "county boundaries: US Census Bureau TIGERweb."
)
st.warning(
    "The crime-data layer on this map is a MOCK placeholder with fabricated numbers "
    "-- it exists only to prove the layer works, not to represent real trafficking "
    "data. It will be replaced once the data-extraction subteam's output is ready."
)

CA_STATS_DIR = "data"
CA_CENTER = [37.2, -119.4]
CA_ZOOM = 6


@st.cache_data(show_spinner=False)
def load_ca_geojson():
    return cdl.get_ca_counties_geojson()


def stats_csv_path(year: int) -> str:
    return os.path.join(CA_STATS_DIR, f"ca_county_crop_stats_{year}.csv")


@st.cache_data(show_spinner=False)
def load_ca_crop_stats(year: int):
    path = stats_csv_path(year)
    if not os.path.exists(path):
        return None
    # dtype=str on fips is required -- see the NOTE in pull_ca_county_crop_stats.py
    # about pandas silently dropping the leading zero on a plain read_csv.
    return pd.read_csv(path, dtype={"fips": str})


@st.cache_data(ttl=86400, show_spinner=False)
def load_legend():
    return cdl.get_cdl_legend()


def _polygon_centroid(geometry: dict):
    """Rough centroid (average of exterior-ring vertices) for a GeoJSON
    Polygon/MultiPolygon -- good enough for placing a marker, not for any
    real area/geometry calculation."""
    if geometry["type"] == "Polygon":
        coords = geometry["coordinates"][0]
    elif geometry["type"] == "MultiPolygon":
        coords = geometry["coordinates"][0][0]
    else:
        return None
    if not coords:
        return None
    lons = [c[0] for c in coords]
    lats = [c[1] for c in coords]
    return (sum(lons) / len(lons), sum(lats) / len(lats))


def mock_crime_df() -> pd.DataFrame:
    """Fake county-level case counts, purely to prove the crime layer's
    plumbing before real data exists. NOT real data -- see the warning
    banner at the top of the app."""
    return pd.DataFrame([
        {"fips": "06019", "case_count": 12},  # Fresno
        {"fips": "06029", "case_count": 8},   # Kern
        {"fips": "06107", "case_count": 5},   # Tulare
        {"fips": "06037", "case_count": 21},  # Los Angeles
        {"fips": "06073", "case_count": 15},  # San Diego
    ])


def add_crime_layer(m: folium.Map, df: pd.DataFrame, geography: str, geojson: dict):
    """Dispatch crime data onto the map based on its geography type. This is
    intentionally the ONLY place that needs to change once the real crime
    data's format is settled -- everything else (choropleth, county detail
    overlay) is independent of it.

    `df` must have a value column named `case_count` plus a geography key
    column: `fips` for county, `zip` for ZIP, or `lat`/`lon` for point data.
    """
    if geography == "county":
        fg = folium.FeatureGroup(name="Crime data (county, MOCK)")
        # Bubble markers at county centroids, scaled by case_count -- avoids
        # a second Choropleth fighting the crop-composition one for the same
        # counties' fill color.
        centroids = {
            feat["properties"]["GEOID"]: _polygon_centroid(feat["geometry"])
            for feat in geojson["features"]
        }
        for _, row in df.iterrows():
            centroid = centroids.get(row["fips"])
            if not centroid:
                continue
            folium.CircleMarker(
                location=[centroid[1], centroid[0]],
                radius=4 + row["case_count"] ** 0.5 * 2,
                color="#8b0000",
                fill=True,
                fill_opacity=0.6,
                popup=f"FIPS {row['fips']}: {row['case_count']} cases (MOCK DATA)",
            ).add_to(fg)
        fg.add_to(m)

    elif geography == "zip":
        raise NotImplementedError(
            "ZIP-level crime data needs Census ZCTA boundaries (TIGERweb has a "
            "'2020 Census ZIP Code Tabulation Areas' layer) joined the same way "
            "as the county choropleth below. Not wired up yet -- there's no real "
            "ZIP data to build/test it against."
        )

    elif geography == "point":
        raise NotImplementedError(
            "Point-level crime data should be aggregated or spatially binned "
            "before display -- plotting exact incident locations for trafficking "
            "victims is a re-identification risk. Not wired up yet -- there's no "
            "real point data to build/test it against."
        )

    else:
        raise ValueError(f"Unknown geography type: {geography!r}")


# ---------------------------------------------------------------------------
# Sidebar controls
# ---------------------------------------------------------------------------

st.sidebar.header("Controls")
year = st.sidebar.selectbox("CDL year", list(range(2023, 2013, -1)), key="map_year")

metric_options = {
    "% agricultural acreage that's labor-intensive crops": "pct_labor_intensive",
    "Agricultural acres": "ag_acres",
    "Labor-intensive crop acres": "labor_intensive_acres",
}
metric_label = st.sidebar.selectbox("Choropleth metric", list(metric_options.keys()), key="map_metric")
metric_col = metric_options[metric_label]

show_crime_mock = st.sidebar.checkbox("Show crime layer (MOCK placeholder)", value=True, key="show_crime_mock")

st.sidebar.markdown("---")
st.sidebar.markdown("**County crop-type detail**")

geojson = load_ca_geojson()
county_options = {
    f["properties"].get("NAME", f["properties"]["GEOID"]): f["properties"]["GEOID"]
    for f in geojson["features"]
}
detail_name = st.sidebar.selectbox("County", sorted(county_options.keys()), key="detail_county")
detail_fips = county_options[detail_name]
show_detail = st.sidebar.checkbox("Show crop-type detail overlay for this county", key="show_detail")

# ---------------------------------------------------------------------------
# Load statewide crop stats (or offer to compute them)
# ---------------------------------------------------------------------------

crop_stats = load_ca_crop_stats(year)

if crop_stats is None:
    st.warning(
        f"No cached crop stats for {year} (looked for `{stats_csv_path(year)}`). "
        f"Run `python pull_ca_county_crop_stats.py --year {year}` once, or compute "
        "it now below (takes roughly a minute for all 58 counties)."
    )
    if st.button(f"Compute {year} stats now", key="compute_now"):
        progress_bar = st.progress(0.0)
        status = st.empty()

        def progress_cb(i, total, name, error):
            progress_bar.progress(i / total)
            status.text(f"[{i}/{total}] {name}" + (f" -- FAILED: {error}" if error else ""))

        with st.spinner("Pulling CDL stats for all CA counties..."):
            df = cdl.build_ca_county_crop_stats(year, progress_callback=progress_cb)
        if df.empty:
            st.error("No counties succeeded -- the USDA service may be down. Try again shortly.")
        else:
            os.makedirs(CA_STATS_DIR, exist_ok=True)
            df.to_csv(stats_csv_path(year), index=False)
            st.success(f"Computed and cached stats for {len(df)} counties.")
            st.cache_data.clear()
            st.rerun()
    st.stop()

# ---------------------------------------------------------------------------
# Build the map
# ---------------------------------------------------------------------------

m = folium.Map(location=CA_CENTER, zoom_start=CA_ZOOM, tiles="cartodbpositron")

folium.Choropleth(
    geo_data=geojson,
    data=crop_stats,
    columns=["fips", metric_col],
    key_on="feature.properties.GEOID",
    fill_color="YlOrRd",
    fill_opacity=0.75,
    line_opacity=0.3,
    legend_name=metric_label,
    name="Crop composition (choropleth)",
).add_to(m)

# Transparent overlay purely for hover tooltips -- folium.Choropleth doesn't
# support per-feature tooltips on its own.
stats_by_fips = crop_stats.set_index("fips").to_dict(orient="index")
for feat in geojson["features"]:
    fips = feat["properties"]["GEOID"]
    row = stats_by_fips.get(fips, {})
    metric_val = row.get(metric_col)
    metric_str = f"{metric_val:.1f}" if metric_val is not None else "n/a"
    feat["properties"]["_tooltip"] = (
        f"{feat['properties'].get('NAME', fips)} -- "
        f"dominant crop: {row.get('dominant_crop', 'n/a')}, "
        f"{metric_label}: {metric_str}"
    )

folium.GeoJson(
    geojson,
    style_function=lambda _: {"fillOpacity": 0, "color": "transparent"},
    tooltip=folium.GeoJsonTooltip(fields=["_tooltip"], aliases=[""], labels=False),
    name="County info (hover)",
).add_to(m)

if show_crime_mock:
    add_crime_layer(m, mock_crime_df(), geography="county", geojson=geojson)

if show_detail:
    try:
        with st.spinner(f"Loading crop-type detail for {detail_name}..."):
            image_path = cdl.get_county_crop_map("California", detail_name, year, fips=detail_fips)
            xmin, ymin, xmax, ymax = cdl.get_county_extent(detail_fips, out_sr=4326)
        folium.raster_layers.ImageOverlay(
            image=image_path,
            bounds=[[ymin, xmin], [ymax, xmax]],
            opacity=0.85,
            name=f"{detail_name} crop-type detail",
        ).add_to(m)
        m.fit_bounds([[ymin, xmin], [ymax, xmax]])
    except Exception as e:
        st.error(f"Could not load crop-type detail for {detail_name}: {e}")

folium.LayerControl(collapsed=False).add_to(m)

st_folium(m, width=1100, height=650, key="ca_map")

with st.expander("Crop color legend"):
    try:
        legend = load_legend()
        swatches = "".join(
            f'<div style="display:inline-block;width:190px;margin:2px;font-size:12px;">'
            f'<img src="data:image/png;base64,{e["imageData"]}" '
            f'style="vertical-align:middle;margin-right:6px;">{e["label"]}</div>'
            for e in legend
        )
        st.markdown(swatches, unsafe_allow_html=True)
    except Exception as e:
        st.warning(f"Could not load legend: {e}")
