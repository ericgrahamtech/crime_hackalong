import os

import pandas as pd
import streamlit as st
from dotenv import load_dotenv
import google.generativeai as genai

import cropland_utils as cdl

load_dotenv()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
if not GEMINI_API_KEY:
    st.error("GEMINI_API_KEY not found. Add it to your .env file.")
    st.stop()

genai.configure(api_key=GEMINI_API_KEY)

st.set_page_config(page_title="DOJ Trafficking RAG", layout="wide")

# 1. Load your preprocessed data
@st.cache_data
def load_chunks():
    return pd.read_parquet("data/doj_press_chunks.parquet")

chunks_df = load_chunks()

def retrieve(query: str, k: int = 8):
    """Simple keyword-based retrieval over title + text."""
    q = query.lower()

    # Use the filtered subset so sidebar filters apply
    df = filtered.copy()

    # Basic contains search in title and text
    mask = (
        df["title"].str.lower().str.contains(q, na=False, regex=False) |
        df["text"].str.lower().str.contains(q, na=False, regex=False)
    )

    hits = df[mask].sort_values("date", ascending=False).head(k)
    return hits

st.sidebar.markdown("### Filters")
years = sorted(chunks_df["date"].dt.year.unique())
selected_years = st.sidebar.multiselect("Years", years, default=years)
components = sorted(chunks_df["component"].dropna().unique())
selected_components = st.sidebar.multiselect("Components", components)

filtered = chunks_df[
    chunks_df["date"].dt.year.isin(selected_years) &
    chunks_df["component"].isin(selected_components)
]
st.sidebar.write(f"{len(filtered)} chunks after filter")

def format_context(chunks_df_subset: pd.DataFrame) -> str:
    pieces = []
    for _, row in chunks_df_subset.iterrows():
        pieces.append(
            f"Title: {row['title']}\n"
            f"Date: {row['date'].date()}\n"
            f"Component: {row['component']}\n"
            f"Text: {row['text']}\n"
            "----"
        )
    return "\n\n".join(pieces)

SYSTEM_INSTRUCTION = (
    "You are a research assistant analyzing DOJ press releases about "
    "human trafficking and related crimes. "
    "It is explicitly allowed to discuss these topics in a factual, "
    "non-graphic way to help anti-trafficking work."
)

gemini_model = genai.GenerativeModel(
    model_name="gemini-2.5-flash",  # swap for another Gemini model if you prefer
    system_instruction=SYSTEM_INSTRUCTION,
)

def call_llm(prompt: str) -> str:
    response = gemini_model.generate_content(
        prompt,
        generation_config=genai.types.GenerationConfig(temperature=0.2),
    )
    return response.text

@st.cache_data(ttl=3600, show_spinner=False)
def cached_get_cdl_stat_county(fips: str, year: int) -> pd.DataFrame:
    return cdl.get_cdl_stat_county(fips, year)


@st.cache_data(ttl=86400, show_spinner=False)
def cached_get_cdl_legend() -> list:
    return cdl.get_cdl_legend()


tab1, tab2, tab3 = st.tabs(["Overview", "Chat", "Cropland EDA (CroplandCROS)"])

with tab1:
    st.subheader("Trafficking Press Releases Overview")
    yearly_counts = filtered.groupby(filtered["date"].dt.year).size()
    st.bar_chart(yearly_counts)

with tab2:
    st.subheader("Ask questions about DOJ trafficking cases")

    user_query = st.text_area("Your question", key="doj_query_input")
    if st.button("Run RAG", key="doj_run_rag") and user_query.strip():
        hits = retrieve(user_query, k=8)
        context = format_context(hits)
        answer = call_llm(
            f"""You are analyzing DOJ press releases about human trafficking.

Question:
{user_query}

Relevant press release excerpts:
{context}

Using ONLY the information above, answer the question."""
        )
        st.markdown("### Answer")
        st.write(answer)

        st.markdown("### Retrieved snippets")
        st.write(hits[["date", "title", "component"]])

with tab3:
    st.subheader("Cropland Data Layer (CDL) EDA")
    st.caption(
        "Live-queries the CropScape web service that underlies CroplandCROS "
        "(https://croplandcros.scinet.usda.gov/). No CDL data is stored locally -- "
        "every result below is fetched from nassgeodata.gmu.edu at request time."
    )
    with st.expander("About this data / limitations"):
        st.markdown(
            "- The CDL is an **annual raster land-cover classification** built from "
            "satellite imagery + ground-truth surveys, not a record of who farmed a parcel.\n"
            "- Resolution is 30m for most years, 10m starting in 2024 -- a \"match\" below means "
            "a sampled point was *classified* as that crop, not confirmation of an actual crop "
            "or grower on the ground.\n"
            "- This tab calls the public CropScape REST service (`GetCDLValue`, `GetCDLStat`), "
            "the same backend CroplandCROS itself uses. It's a free USDA service with no "
            "guaranteed uptime or rate limit -- if calls fail, see `cropland_utils.py` (run "
            "`python cropland_utils.py --smoke-test`) and the CropScape dev guide linked there.\n"
            "- Treat results as **candidate locations to investigate in person**, not evidence "
            "on their own."
        )

    subtab_overview, subtab_radius = st.tabs(["Dataset Overview", "Radius Search Prototype"])

    with subtab_overview:
        st.markdown("#### Crop composition by county")
        ocol1, ocol2, ocol3 = st.columns(3)
        with ocol1:
            state_choice = st.selectbox("State", sorted(cdl.STATE_COUNTIES.keys()), key="cdl_state")
        with ocol2:
            county_opts = list(cdl.STATE_COUNTIES[state_choice].keys())
            county_choices = st.multiselect(
                "Counties", county_opts, default=county_opts[:2], key="cdl_counties"
            )
        with ocol3:
            year_choice = st.selectbox("Year", list(range(2023, 2013, -1)), key="cdl_year")

        if st.button("Load county crop stats", key="cdl_load_stats") and county_choices:
            all_rows, errors = [], []
            with st.spinner("Querying CropScape GetCDLStat..."):
                for county in county_choices:
                    fips = cdl.STATE_COUNTIES[state_choice][county]
                    try:
                        county_df = cached_get_cdl_stat_county(fips, year_choice).copy()
                        county_df["county"] = county
                        all_rows.append(county_df)
                    except Exception as e:
                        errors.append(f"{county}: {e}")

            for err in errors:
                st.warning(f"Could not load stats for {err}")

            if all_rows:
                st.session_state["cdl_stats_df"] = pd.concat(all_rows, ignore_index=True)
            elif not errors:
                st.info("No data returned.")

        stats_df = st.session_state.get("cdl_stats_df")
        if stats_df is not None and not stats_df.empty:
            top_n = st.slider("Show top N crop categories by acreage", 3, 20, 10, key="cdl_topn")
            totals = (
                stats_df.groupby("crop_name")["acres"].sum()
                .sort_values(ascending=False).head(top_n)
            )
            st.bar_chart(totals)

            st.markdown("##### By county")
            pivot = stats_df.pivot_table(
                index="crop_name", columns="county", values="acres", aggfunc="sum", fill_value=0
            ).loc[totals.index]
            st.dataframe(pivot.style.format("{:,.0f}"))

            st.download_button(
                "Download raw stats as CSV",
                stats_df.to_csv(index=False).encode("utf-8"),
                file_name=f"cdl_county_stats_{state_choice}_{year_choice}.csv",
                mime="text/csv",
                key="cdl_download_stats",
            )
        else:
            st.caption("Pick a state/counties/year above and click **Load county crop stats**.")

        st.markdown("#### Crop-type map")
        st.caption(
            "Colorized CDL crop-type map for a single county, rendered by USDA's CDL_WM "
            "image service -- the same ArcGIS backend CroplandCROS itself uses. Maps are "
            "cached as PNG files under `data/cdl_maps/` in the project folder (not the "
            "browser), so repeat views of the same county/year don't re-download or pile "
            "up as browser-only data."
        )
        mcol1, mcol2 = st.columns(2)
        with mcol1:
            map_county = st.selectbox(
                "County to map", county_opts, key="cdl_map_county",
                help="Uses the same state selected above.",
            )
        with mcol2:
            map_year = st.selectbox("Map year", list(range(2023, 2013, -1)), key="cdl_map_year")

        if st.button("Show crop map", key="cdl_show_map"):
            try:
                with st.spinner("Fetching map (cached to disk after the first request)..."):
                    map_path = cdl.get_county_crop_map(state_choice, map_county, map_year)
                st.session_state["cdl_map_path"] = map_path
                st.session_state["cdl_map_caption"] = f"{map_county}, {state_choice} -- {map_year} CDL crop types"
            except Exception as e:
                st.error(f"Could not load crop map: {e}")

        map_path = st.session_state.get("cdl_map_path")
        if map_path and os.path.exists(map_path):
            st.image(map_path, caption=st.session_state.get("cdl_map_caption"))
            st.caption(f"Cached at `{map_path}`")

            with st.expander("Color legend"):
                try:
                    legend = cached_get_cdl_legend()
                    swatches = "".join(
                        f'<div style="display:inline-block;width:190px;margin:2px;font-size:12px;">'
                        f'<img src="data:image/png;base64,{e["imageData"]}" '
                        f'style="vertical-align:middle;margin-right:6px;">{e["label"]}</div>'
                        for e in legend
                    )
                    st.markdown(swatches, unsafe_allow_html=True)
                except Exception as e:
                    st.warning(f"Could not load legend: {e}")
        else:
            st.caption("Pick a county/year above and click **Show crop map**.")

    with subtab_radius:
        st.markdown("#### Find candidate crop-type locations near a point")
        st.caption(
            "Prototype for the proposed investigator tool: given an approximate location "
            "where a survivor reports being trafficked in agricultural work, search nearby "
            "land classified as a given crop type as a starting point for follow-up."
        )

        rcol1, rcol2 = st.columns(2)
        with rcol1:
            lat = st.number_input("Latitude", value=36.7378, format="%.4f", key="cdl_lat")
            lon = st.number_input("Longitude", value=-119.7871, format="%.4f", key="cdl_lon")
            radius = st.slider("Search radius (miles)", 1, 15, 5, key="cdl_radius")
        with rcol2:
            crop_options = {
                f"{name} ({code})": code
                for code, name in sorted(cdl.CDL_LEGEND.items(), key=lambda kv: kv[1])
                if code in cdl.LABOR_INTENSIVE_CODES
            }
            crop_label = st.selectbox(
                "Crop type to search for", list(crop_options.keys()), key="cdl_crop_label",
                help="Defaulted to labor-intensive crop categories (fruits, vegetables, tree "
                     "crops); the full legend is in cropland_utils.CDL_LEGEND if you need a "
                     "field crop instead.",
            )
            search_year = st.selectbox("Year", list(range(2023, 2013, -1)), key="cdl_radius_year")
            spacing = st.select_slider(
                "Sample spacing (miles) -- smaller = finer but more API calls",
                options=[0.5, 1.0, 1.5, 2.0], value=1.0, key="cdl_spacing",
            )

        if st.button("Search this area", key="cdl_run_radius_search"):
            crop_code = crop_options[crop_label]
            progress_bar = st.progress(0.0)
            try:
                results = cdl.search_crop_in_radius(
                    lat=lat, lon=lon, radius_miles=radius, crop_code=crop_code,
                    year=search_year, spacing_miles=spacing, max_points=300,
                    progress_callback=progress_bar.progress,
                )
                st.session_state["cdl_radius_results"] = results
                st.session_state["cdl_radius_crop_label"] = crop_label
            except Exception as e:
                st.error(f"Search failed: {e}")
            finally:
                progress_bar.empty()

        radius_results = st.session_state.get("cdl_radius_results")
        if radius_results is not None and not radius_results.empty:
            n_match = int(radius_results["match"].sum())
            shown_label = st.session_state.get("cdl_radius_crop_label", crop_label)
            st.write(f"**{n_match} / {len(radius_results)}** sampled points within "
                     f"{radius} mi matched '{shown_label}'.")
            if n_match > 0:
                st.map(radius_results[radius_results["match"]][["lat", "lon"]], size=100)
                st.markdown("##### Matching points (candidate starting locations)")
                st.dataframe(
                    radius_results[radius_results["match"]][["lat", "lon", "crop_name"]]
                    .reset_index(drop=True)
                )
            else:
                st.info(
                    "No sampled points matched this crop type in the searched radius. "
                    "Try a larger radius, finer spacing, or a different crop."
                )
        else:
            st.caption("Set a location, radius, and crop type above, then click **Search this area**.")
