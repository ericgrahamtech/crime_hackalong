"""
cropland_utils.py

Thin wrapper around the CropScape / Cropland Data Layer (CDL) web service that
powers CroplandCROS (https://croplandcros.scinet.usda.gov/). CroplandCROS
itself is a map viewer built on top of NASS's CropScape services, so this
module talks directly to the underlying CropScape REST endpoints:

    Base:        https://nassgeodata.gmu.edu/axis2/services/CDLService
    GetCDLValue: crop code for a single lat/lon point in a given year
    GetCDLStat:  pixel-count / acreage table for a county (by FIPS) in a
                 given year

Reference docs (verify against these if a call below stops working):
    - CropScape developer guide: https://nassgeodata.gmu.edu/CropScape/devhelp/help.html
    - CroplandCROS:              https://croplandcros.scinet.usda.gov/
    - CDL FAQ:                   https://www.nass.usda.gov/Research_and_Science/Cropland/sarsfaqs2.php

IMPORTANT: nassgeodata.gmu.edu and croplandcros.scinet.usda.gov are both
blocked from the sandbox this module was originally drafted in, so the first
version of this file guessed at the request/response format and it was
wrong -- GetCDLValue returned HTTP 500 because it was sent lat/lon degrees
instead of the CDL's native projection.

The functions below were corrected by reading the actual HTTP calls made by
the CropScapeR R package (https://github.com/cbw1243/CropScapeR), which is a
widely-used, working client for this exact API:
    https://github.com/cbw1243/CropScapeR/blob/master/R/utils.R

Key facts confirmed from that source:
    - GetCDLValue takes x/y in the CDL's native Albers Equal-Area Conic
      projection (meters), NOT lat/lon degrees:
        +proj=aea +lat_1=29.5 +lat_2=45.5 +lat_0=23 +lon_0=-96 +x_0=0 +y_0=0
        +ellps=GRS80 +towgs84=0,0,0,0,0,0,0 +units=m +no_defs
      This module converts lon/lat -> Albers meters with pyproj before
      calling the service.
    - GetCDLValue's response embeds "x:..,y:..,value:..,category:"..",
      color:.." inside a `...Result` XML tag pair.
    - GetCDLStat (by FIPS) requires `&format=txt` and its response embeds a
      `<returnURL>...</returnURL>` link to a delimited text file that has to
      be fetched separately -- the actual stats aren't inline.
    - FIPS must be a zero-padded 5-digit county code (or 2-digit state code).

Run `python cropland_utils.py --smoke-test` to check connectivity/parsing
still works before the hackalong -- USDA has been known to tweak response
formatting over the service's lifetime.

CROP-TYPE MAP IMAGES
---------------------
A teammate found a second, separate USDA endpoint for rendered CDL map
images (an Esri ArcGIS ImageServer, the same standard REST API CroplandCROS
itself is built on):

    https://pdi.scinet.usda.gov/image/rest/services/CDL_WM/ImageServer/exportImage

This was live-verified (bbox, mosaicRule, renderingRule, and the legend
endpoint all confirmed working with real requests) -- unlike the CropScape
endpoints above, which had to be corrected after a first guess failed.
Key params used here:
    - `bbox`/`bboxSR`/`imageSR`: Web Mercator (EPSG:3857) box to render.
    - `mosaicRule={"where": "Year=<year>"}`: this ImageServer is a
      multi-year mosaic (sorted by a `Year` field), so you must filter to a
      single year or you may get an arbitrary/most-recent one.
    - `renderingRule={"rasterFunction": "croptypes"}`: applies the standard
      CDL color legend instead of returning raw category codes as near-black
      pixels.
    - `f=image`: return raw PNG bytes directly (vs. `f=json`, which returns
      a `{"href": ...}` pointing at a temp file on USDA's server).

County bounding boxes come from the Census Bureau's public TIGERweb
service (also live-verified), queried by the same 5-digit FIPS/GEOID used
elsewhere in this module:
    https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/tigerWMS_Current/MapServer/82/query
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from dataclasses import dataclass
from typing import Optional

import pandas as pd
import requests
from pyproj import Transformer

CDL_BASE_URL = "https://nassgeodata.gmu.edu/axis2/services/CDLService"
CDL_IMAGE_SERVER = "https://pdi.scinet.usda.gov/image/rest/services/CDL_WM/ImageServer"
TIGERWEB_COUNTIES_URL = (
    "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/"
    "tigerWMS_Current/MapServer/82/query"
)
REQUEST_TIMEOUT = 20  # seconds
REQUEST_DELAY = 0.15  # seconds between calls in a batch, to be polite to a free gov service

# Where county crop-type map PNGs get cached on disk (inside the project
# folder, not the browser) so repeat views don't re-hit USDA's server or
# balloon browser/session memory. Relative to the working directory the
# Streamlit app is run from.
MAPS_CACHE_DIR = os.path.join("data", "cdl_maps")

# lon/lat (EPSG:4326) <-> Web Mercator (EPSG:3857), used for building a
# bounding box around an arbitrary point (see point_radius_bbox below) --
# distinct from the Albers transform above, which GetCDLValue needs but the
# CDL_WM ImageServer/exportImage endpoint does not.
_LONLAT_TO_WEBMERC = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
_WEBMERC_TO_LONLAT = Transformer.from_crs("EPSG:3857", "EPSG:4326", always_xy=True)
MILES_TO_METERS = 1609.344

# The CDL_WM ImageServer reports pixelSizeX/pixelSizeY = 30 (meters) and
# maxImageWidth/maxImageHeight = 4097 in its own service metadata -- i.e.
# its native ground resolution, and the hard cap on pixels-per-request.
# Used to auto-size exportImage requests to the most detail the service can
# actually give for a given bbox, rather than a fixed guess.
CDL_NATIVE_PIXEL_M = 30
CDL_MAX_IMAGE_DIM = 4000  # a bit under the service's 4097 hard cap, for safety margin

# CDL's native projection -- required for GetCDLValue x/y, confirmed from
# CropScapeR (see module docstring).
_ALBERS_PROJ4 = (
    "+proj=aea +lat_1=29.5 +lat_2=45.5 +lat_0=23 +lon_0=-96 +x_0=0 +y_0=0 "
    "+ellps=GRS80 +towgs84=0,0,0,0,0,0,0 +units=m +no_defs"
)
_LONLAT_TO_ALBERS = Transformer.from_crs("EPSG:4326", _ALBERS_PROJ4, always_xy=True)

# ---------------------------------------------------------------------------
# CDL crop legend (subset of the published USDA CDL classification codes).
# Full legend: https://www.nass.usda.gov/Research_and_Science/Cropland/docs/
# Codes below are the ones most relevant to labor-intensive agriculture
# (fruits, vegetables, tree crops) plus the major row/field crops.
# ---------------------------------------------------------------------------
CDL_LEGEND: dict[int, str] = {
    1: "Corn", 2: "Cotton", 3: "Rice", 4: "Sorghum", 5: "Soybeans",
    6: "Sunflower", 10: "Peanuts", 11: "Tobacco", 12: "Sweet Corn",
    13: "Pop or Orn. Corn", 21: "Barley", 22: "Durum Wheat",
    23: "Spring Wheat", 24: "Winter Wheat", 25: "Other Small Grains",
    27: "Rye", 28: "Oats", 29: "Millet", 31: "Canola", 32: "Flaxseed",
    33: "Safflower", 36: "Alfalfa", 37: "Other Hay/Non Alfalfa",
    41: "Sugarbeets", 42: "Dry Beans", 43: "Potatoes", 45: "Sugarcane",
    46: "Sweet Potatoes", 47: "Misc Vegs & Fruits", 48: "Watermelons",
    49: "Onions", 50: "Cucumbers", 53: "Peas", 54: "Tomatoes",
    55: "Caneberries", 56: "Hops", 57: "Herbs", 61: "Fallow/Idle Cropland",
    66: "Cherries", 67: "Peaches", 68: "Apples", 69: "Grapes",
    71: "Other Tree Crops", 72: "Citrus", 74: "Pecans", 75: "Almonds",
    76: "Walnuts", 77: "Pears", 82: "Developed", 83: "Water",
    87: "Wetlands", 92: "Aquaculture", 111: "Open Water",
    121: "Developed/Open Space", 122: "Developed/Low Intensity",
    123: "Developed/Med Intensity", 124: "Developed/High Intensity",
    141: "Deciduous Forest", 142: "Evergreen Forest", 143: "Mixed Forest",
    152: "Shrubland", 176: "Grassland/Pasture", 190: "Woody Wetlands",
    195: "Herbaceous Wetlands", 204: "Pistachios", 206: "Carrots",
    207: "Asparagus", 208: "Garlic", 209: "Cantaloupes", 210: "Prunes",
    211: "Olives", 212: "Oranges", 213: "Honeydew Melons", 214: "Broccoli",
    215: "Avocados", 216: "Peppers", 217: "Pomegranates", 218: "Nectarines",
    219: "Greens", 220: "Plums", 221: "Strawberries", 222: "Squash",
    223: "Apricots", 227: "Lettuce", 229: "Pumpkins", 242: "Blueberries",
    243: "Cabbage", 244: "Cauliflower", 245: "Celery", 246: "Radishes",
    247: "Turnips", 248: "Eggplants", 249: "Gourds", 250: "Cranberries",
}

# Crop codes generally associated with hand-harvested / labor-intensive
# agriculture -- useful for defaulting the radius-search tool to something
# relevant to labor-trafficking investigations rather than e.g. "Water".
LABOR_INTENSIVE_CODES = [
    47, 54, 55, 56, 57, 66, 67, 68, 69, 72, 74, 75, 76, 77, 204, 206, 207,
    208, 209, 210, 211, 212, 213, 214, 215, 216, 217, 218, 219, 220, 221,
    222, 223, 227, 229, 242, 243, 244, 245, 246, 247, 248, 249, 250, 11,
]

# Curated set of high-acreage / high-farmworker counties in states with
# documented agricultural labor-trafficking cases. Extend as needed --
# FIPS = 2-digit state code + 3-digit county code.
STATE_COUNTIES: dict[str, dict[str, str]] = {
    "California": {
        "Fresno County": "06019",
        "Kern County": "06029",
        "Tulare County": "06107",
        "Monterey County": "06053",
    },
    "Florida": {
        "Palm Beach County": "12099",
        "Hendry County": "12051",
        "Collier County": "12021",
        "Miami-Dade County": "12086",
    },
    "Texas": {
        "Hidalgo County": "48215",
        "Cameron County": "48061",
        "Starr County": "48427",
    },
    "North Carolina": {
        "Duplin County": "37061",
        "Sampson County": "37163",
        "Wayne County": "37191",
    },
    "Washington": {
        "Yakima County": "53077",
        "Grant County": "53025",
        "Benton County": "53005",
    },
}


class CDLServiceError(RuntimeError):
    """Raised when the CropScape/CDL service returns something we can't parse."""


@dataclass
class CDLPoint:
    lat: float
    lon: float
    year: int
    code: Optional[int]
    crop_name: str


# ---------------------------------------------------------------------------
# Low-level HTTP + parsing
# ---------------------------------------------------------------------------

def _get(url: str, params: dict) -> str:
    resp = requests.get(url, params=params, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    return resp.text


def _extract_tagged(raw: str, tag: str) -> Optional[str]:
    """Extract text between an XML tag pair, tolerant of namespace prefixes
    and attributes on the opening tag, e.g. <ns1:returnURL>VALUE</...>.
    """
    m = re.search(rf"{tag}[^>]*>(.*?)</[^>]*{tag}>", raw, re.IGNORECASE | re.DOTALL)
    return m.group(1).strip() if m else None


def _parse_cdl_value_response(raw: str) -> tuple[Optional[int], Optional[str]]:
    """Parse a GetCDLValue response.

    Confirmed (via CropScapeR) shape: a `...Result` tag pair wrapping
    comma-separated `key:value` pairs, e.g.:
        <GetCDLValueResult>x:108777,y:2125055,value:1,category:"Corn",
        color:"..."</GetCDLValueResult>
    Returns (crop_code, category_name_from_response_or_None).
    """
    content = _extract_tagged(raw, "Result") or raw

    code = None
    code_m = re.search(r"value\s*:\s*\"?(\d+)", content, re.IGNORECASE)
    if code_m:
        code = int(code_m.group(1))
    else:
        # Fallback patterns in case USDA tweaks the wording.
        for pat in (r"Category[:\s]+(\d+)", r">(\d+)<"):
            m = re.search(pat, raw, re.IGNORECASE)
            if m:
                code = int(m.group(1))
                break

    name = None
    name_m = re.search(r'category\s*:\s*"([^"]+)"', content, re.IGNORECASE)
    if name_m:
        name = name_m.group(1).strip()

    return code, name


def _parse_cdl_stat_response(raw: str) -> pd.DataFrame:
    """Parse a GetCDLStat (fips, format=txt) response.

    Confirmed (via CropScapeR) shape: the response is a small XML/SOAP
    wrapper containing `<returnURL>...</returnURL>`, a link to a separate
    delimited text file with the actual per-category table. That file is
    fetched here and parsed defensively (column order in the real file
    wasn't directly observable, so this infers columns by type: first
    numeric field = crop code, last numeric field (if a second one exists)
    = acreage, first non-numeric field = crop name -- falling back to
    CDL_LEGEND for the name if the file doesn't include one).
    """
    table_url = _extract_tagged(raw, "returnURL")
    if not table_url:
        url_match = re.search(r"https?://\S+", raw)
        table_url = url_match.group(0).rstrip("<>\"'") if url_match else None

    if table_url:
        table_resp = requests.get(table_url, timeout=REQUEST_TIMEOUT)
        table_resp.raise_for_status()
        raw_table = table_resp.text
    else:
        raw_table = raw

    rows = []
    for line in raw_table.splitlines():
        parts = [p.strip().strip('"') for p in re.split(r"[,\t]", line) if p.strip() != ""]
        if len(parts) < 2:
            continue

        numeric_idxs = []
        for i, p in enumerate(parts):
            try:
                float(p)
                numeric_idxs.append(i)
            except ValueError:
                pass

        if not numeric_idxs:
            continue  # likely a header row

        code_idx = numeric_idxs[0]
        acres_idx = numeric_idxs[-1] if len(numeric_idxs) > 1 else None
        try:
            code = int(float(parts[code_idx]))
        except ValueError:
            continue

        non_numeric_idxs = [i for i in range(len(parts)) if i not in numeric_idxs]
        name_idx = non_numeric_idxs[0] if non_numeric_idxs else None
        crop_name = parts[name_idx] if name_idx is not None else None
        if not crop_name:
            crop_name = CDL_LEGEND.get(code, f"Code {code}")

        acres = float(parts[acres_idx]) if acres_idx is not None else float("nan")
        rows.append((code, crop_name, acres))

    if not rows:
        raise CDLServiceError(
            "Could not parse a crop/acreage table out of the GetCDLStat "
            f"response. Raw response (first 500 chars): {raw[:500]!r}. "
            "Check the format against "
            "https://nassgeodata.gmu.edu/CropScape/devhelp/help.html and "
            "update _parse_cdl_stat_response()."
        )

    return pd.DataFrame(rows, columns=["category", "crop_name", "acres"])


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def lonlat_to_albers(lon: float, lat: float) -> tuple[float, float]:
    """Convert WGS84 lon/lat degrees to the CDL's native Albers x/y (meters)."""
    x, y = _LONLAT_TO_ALBERS.transform(lon, lat)
    return x, y


def get_cdl_value(lat: float, lon: float, year: int) -> CDLPoint:
    """Look up the CDL crop code at a single point for a given year.

    NOTE: GetCDLValue requires coordinates in the CDL's Albers projection,
    not lat/lon degrees -- the conversion happens here so callers can keep
    working in plain lat/lon.
    """
    x, y = lonlat_to_albers(lon, lat)
    raw = _get(f"{CDL_BASE_URL}/GetCDLValue", {"year": year, "x": x, "y": y})
    code, resp_name = _parse_cdl_value_response(raw)
    if code is None:
        raise CDLServiceError(
            f"Could not parse a crop code from GetCDLValue response: {raw[:300]!r}"
        )
    return CDLPoint(lat=lat, lon=lon, year=year, code=code,
                     crop_name=resp_name or CDL_LEGEND.get(code, f"Code {code}"))


def get_cdl_stat_county(fips: str, year: int) -> pd.DataFrame:
    """Fetch the crop-category acreage table for a county (by FIPS) and year."""
    raw = _get(f"{CDL_BASE_URL}/GetCDLStat", {"year": year, "fips": fips, "format": "txt"})
    return _parse_cdl_stat_response(raw)


# ---------------------------------------------------------------------------
# Crop-type map images (CDL_WM ImageServer + Census TIGERweb for county
# extents). See the "CROP-TYPE MAP IMAGES" section of the module docstring.
# ---------------------------------------------------------------------------

def _slugify(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")


def get_county_extent(fips: str, out_sr: int = 102100) -> tuple[float, float, float, float]:
    """Look up a county's bounding box from the Census Bureau's TIGERweb
    service, by 5-digit FIPS/GEOID, in whatever spatial reference `out_sr`
    is (102100/3857 = Web Mercator, meters -- what the CDL image service
    wants; 4326 = plain lon/lat degrees -- what Leaflet/folium want for
    placing an ImageOverlay on the map).
    """
    params = {
        "where": f"GEOID='{fips}'",
        "returnExtentOnly": "true",
        "outSR": out_sr,
        "f": "json",
    }
    resp = requests.get(TIGERWEB_COUNTIES_URL, params=params, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    data = resp.json()
    ext = data.get("extent")
    if not ext:
        raise CDLServiceError(f"TIGERweb returned no extent for FIPS {fips!r}: {data}")
    return ext["xmin"], ext["ymin"], ext["xmax"], ext["ymax"]


def get_county_extent_3857(fips: str) -> tuple[float, float, float, float]:
    """Backwards-compatible alias -- see get_county_extent()."""
    return get_county_extent(fips, out_sr=102100)


def get_cdl_map_png(bbox_3857: tuple[float, float, float, float], year: int,
                     size: tuple[int, int] = (1024, 1024),
                     rendering_rule: str = "croptypes") -> bytes:
    """Fetch a colorized CDL crop-type map (PNG bytes) for a bounding box and
    year from the USDA CDL_WM ImageServer -- the same backend CroplandCROS
    itself uses to render its map. `rendering_rule` applies the standard CDL
    color legend; pass None for raw (near-black, code-valued) pixels.
    """
    xmin, ymin, xmax, ymax = bbox_3857
    params = {
        "bbox": f"{xmin},{ymin},{xmax},{ymax}",
        "bboxSR": 102100,
        "imageSR": 102100,
        "size": f"{size[0]},{size[1]}",
        "format": "png",
        "f": "image",
        "mosaicRule": json.dumps({"where": f"Year={year}"}),
    }
    if rendering_rule:
        params["renderingRule"] = json.dumps({"rasterFunction": rendering_rule})

    resp = requests.get(f"{CDL_IMAGE_SERVER}/exportImage", params=params, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    if resp.headers.get("Content-Type", "").startswith("application/json"):
        # The service falls back to a JSON error body when it can't render.
        raise CDLServiceError(f"CDL map export failed: {resp.text[:300]}")
    return resp.content


def _detail_size_for_bbox(bbox_3857: tuple[float, float, float, float],
                           native_pixel_m: float = CDL_NATIVE_PIXEL_M,
                           max_dim: int = CDL_MAX_IMAGE_DIM) -> tuple[int, int]:
    """Pick exportImage `size` (width_px, height_px) for a Web Mercator bbox
    so the image approximates the CDL's native ~30m/pixel resolution --
    i.e. the most detail actually available -- capped at `max_dim` so we
    never exceed the ImageServer's own per-request pixel limit.

    For a county roughly max_dim*native_pixel_m across (~75 miles at the
    defaults) or smaller, this hits true native resolution. Larger counties
    get capped at max_dim and end up coarser than native, but still far
    better than a one-size-fits-all fixed resolution -- e.g. a fixed 1024px
    export of a 150-mile-wide county is ~4x coarser than what capping at
    4000px gives you.
    """
    xmin, ymin, xmax, ymax = bbox_3857
    width_m = xmax - xmin
    height_m = ymax - ymin
    w_px = min(max_dim, max(1, round(width_m / native_pixel_m)))
    h_px = min(max_dim, max(1, round(height_m / native_pixel_m)))
    return (w_px, h_px)


def get_county_crop_map(state: str, county: str, year: int,
                         size: Optional[tuple[int, int]] = None,
                         cache_dir: str = MAPS_CACHE_DIR,
                         fips: Optional[str] = None) -> str:
    """Return a local file path to a cached colorized crop-type map PNG for a
    county, fetching + saving it to `cache_dir` if it isn't already cached
    there. Repeat calls for the same state/county/year/size are free (disk
    cache hit, no network call).

    `size` defaults to None, which auto-sizes the export to approximate the
    CDL's native ~30m/pixel resolution for this county's actual extent (see
    _detail_size_for_bbox) -- pass an explicit (w, h) to override.

    `fips` can be passed directly (e.g. from a full CA county list pulled
    via get_ca_counties_geojson) for counties not in the curated
    STATE_COUNTIES dict; otherwise it's looked up from STATE_COUNTIES as
    before.
    """
    if fips is None:
        fips = STATE_COUNTIES[state][county]

    bbox = get_county_extent_3857(fips)
    if size is None:
        size = _detail_size_for_bbox(bbox)

    os.makedirs(cache_dir, exist_ok=True)
    filename = f"{_slugify(state)}_{_slugify(county)}_{year}_{size[0]}x{size[1]}.png"
    path = os.path.join(cache_dir, filename)
    if os.path.exists(path):
        return path

    png_bytes = get_cdl_map_png(bbox, year, size=size)
    with open(path, "wb") as f:
        f.write(png_bytes)
    return path


def point_radius_bbox(lat: float, lon: float,
                       radius_miles: float) -> tuple[tuple, tuple]:
    """Build a square bounding box of `radius_miles` centered on (lat, lon),
    returned in both the CDL image service's native Web Mercator (for
    exportImage) and WGS84 lon/lat (for placing the resulting image as a
    Leaflet/folium ImageOverlay).

    Both bboxes describe the exact same square -- the 4326 one is derived by
    inverse-projecting the 3857 one's corners, not computed separately via a
    degrees-per-mile approximation -- so the rendered image and the overlay
    bounds line up with no skew.

    Returns (bbox_3857, bbox_4326), each an (xmin, ymin, xmax, ymax) tuple
    (for bbox_4326 that's (lon_min, lat_min, lon_max, lat_max)).

    NOTE: Web Mercator's scale factor is 1/cos(latitude), i.e. one meter of
    map-projected distance covers *less* real ground the further you are
    from the equator -- at CA's latitudes (~33-42N) that's a ~20-35%
    discrepancy, not a rounding error. Without correcting for it, asking
    for a "5 mile radius" would actually draw a ~4 mile radius. The
    `/ cos(lat)` below corrects the map-unit radius so the real ground
    distance to each edge matches `radius_miles` at the center latitude
    (there's a small residual skew toward the north vs. south edge, since
    the scale factor itself varies slightly across the box -- negligible
    for the box sizes this tool uses).
    """
    x0, y0 = _LONLAT_TO_WEBMERC.transform(lon, lat)
    r_m = radius_miles * MILES_TO_METERS / math.cos(math.radians(lat))
    bbox_3857 = (x0 - r_m, y0 - r_m, x0 + r_m, y0 + r_m)

    lon_min, lat_min = _WEBMERC_TO_LONLAT.transform(bbox_3857[0], bbox_3857[1])
    lon_max, lat_max = _WEBMERC_TO_LONLAT.transform(bbox_3857[2], bbox_3857[3])
    bbox_4326 = (lon_min, lat_min, lon_max, lat_max)

    return bbox_3857, bbox_4326


def _coord_tag(val: float) -> str:
    """Filesystem-safe tag for a lat/lon value, e.g. -119.7871 -> 'n1197871'."""
    sign = "n" if val < 0 else "p"
    return f"{sign}{abs(round(val, 4)):.4f}".replace(".", "")


def get_point_radius_crop_map(lat: float, lon: float, radius_miles: float, year: int,
                               size: Optional[tuple[int, int]] = None,
                               cache_dir: str = MAPS_CACHE_DIR) -> tuple[str, tuple]:
    """Point-radius analog of get_county_crop_map: fetch (and disk-cache) a
    colorized crop-type map PNG for a square area of `radius_miles` around
    an arbitrary (lat, lon) -- e.g. a reported trafficking location -- rather
    than a whole county. Meant to answer "what farms/fields are actually
    near this specific point" instead of "what does this whole county look
    like," which a statewide choropleth or county-wide image can't do.

    `size` defaults to None, which auto-sizes to the CDL's native ~30m/pixel
    resolution for this radius (see _detail_size_for_bbox) -- pass an
    explicit (w, h) to override. Not currently wired into any app UI; kept
    here for when point-level crime data (real pins) lands.

    Returns (local_png_path, bbox_4326); bbox_4326 is what the caller should
    hand to folium's ImageOverlay `bounds` (as [[lat_min, lon_min],
    [lat_max, lon_max]]) so the image lines up exactly with what was fetched.
    """
    bbox_3857, bbox_4326 = point_radius_bbox(lat, lon, radius_miles)
    if size is None:
        size = _detail_size_for_bbox(bbox_3857)

    os.makedirs(cache_dir, exist_ok=True)
    filename = (
        f"pt_{_coord_tag(lat)}_{_coord_tag(lon)}_r{radius_miles}_{year}_"
        f"{size[0]}x{size[1]}.png"
    )
    path = os.path.join(cache_dir, filename)
    if os.path.exists(path):
        return path, bbox_4326

    png_bytes = get_cdl_map_png(bbox_3857, year, size=size)
    with open(path, "wb") as f:
        f.write(png_bytes)
    return path, bbox_4326


def get_cdl_legend(rendering_rule: str = "croptypes") -> list[dict]:
    """Fetch the CDL color legend (label + tiny base64 PNG swatch per crop
    category) from the ImageServer's `legend` endpoint, for annotating maps.
    Returns a list of {"label": str, "imageData": base64-str} dicts.
    """
    params = {"f": "json", "renderingRule": json.dumps({"rasterFunction": rendering_rule})}
    resp = requests.get(f"{CDL_IMAGE_SERVER}/legend", params=params, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    data = resp.json()
    try:
        entries = data["layers"][0]["legend"]
    except (KeyError, IndexError) as e:
        raise CDLServiceError(f"Unexpected legend response shape: {data}") from e

    seen = set()
    out = []
    for entry in entries:
        label = (entry.get("label") or "").strip()
        if not label or label in seen:
            continue
        seen.add(label)
        out.append({"label": label, "imageData": entry.get("imageData", "")})
    return out


# ---------------------------------------------------------------------------
# Statewide (California) support -- for the Leaflet map, which needs full
# county coverage rather than the curated few-counties-per-state dict above.
# ---------------------------------------------------------------------------

CA_STATE_FIPS = "06"

# CDL codes that are land cover, not a farmed crop -- excluded from
# "agricultural acres" and from "dominant crop" so that e.g. a mountainous
# or urban county doesn't get labeled by its forest/development instead of
# whatever it actually farms. Kept separate from LABOR_INTENSIVE_CODES,
# which is a *subset of crop* codes, not a land-cover exclusion list.
NON_CROP_CODES = {
    61, 63, 64, 65, 81, 82, 83, 87, 88, 92,
    111, 112, 121, 122, 123, 124, 131,
    141, 142, 143, 152, 176, 190, 195,
}


def get_ca_counties_geojson(cache_path: str = os.path.join("data", "ca_counties.geojson")) -> dict:
    """Fetch all California county boundaries (GeoJSON, WGS84 lon/lat -- what
    Leaflet/folium expect) from Census TIGERweb, caching to disk since county
    boundaries essentially never change between hackathon sessions.
    """
    if os.path.exists(cache_path):
        with open(cache_path, "r", encoding="utf-8") as f:
            return json.load(f)

    params = {
        "where": f"STATE='{CA_STATE_FIPS}'",
        "outFields": "GEOID,NAME,BASENAME",
        "returnGeometry": "true",
        "outSR": 4326,
        "f": "geojson",
    }
    resp = requests.get(TIGERWEB_COUNTIES_URL, params=params, timeout=REQUEST_TIMEOUT * 2)
    resp.raise_for_status()
    geojson = resp.json()

    if not geojson.get("features"):
        raise CDLServiceError(f"TIGERweb returned no CA county features: {geojson}")

    os.makedirs(os.path.dirname(cache_path) or ".", exist_ok=True)
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(geojson, f)
    return geojson


def compute_county_crop_summary(fips: str, year: int) -> dict:
    """Summarize one county's CDL stats into map-friendly metrics:
    total acres, agricultural acres (total minus NON_CROP_CODES), percent of
    agricultural acres that are labor-intensive crops, and the single
    dominant agricultural crop by acreage. Used to build the statewide
    choropleth (one row per county) -- see pull_ca_county_crop_stats.py for
    the batch driver.
    """
    df = get_cdl_stat_county(fips, year)
    total_acres = float(df["acres"].sum())

    ag_df = df[~df["category"].isin(NON_CROP_CODES)]
    ag_acres = float(ag_df["acres"].sum())

    labor_acres = float(ag_df.loc[ag_df["category"].isin(LABOR_INTENSIVE_CODES), "acres"].sum())
    pct_labor_intensive = (labor_acres / ag_acres * 100) if ag_acres > 0 else 0.0

    if not ag_df.empty:
        top_row = ag_df.loc[ag_df["acres"].idxmax()]
        dominant_crop, dominant_crop_acres = top_row["crop_name"], float(top_row["acres"])
    else:
        dominant_crop, dominant_crop_acres = "None", 0.0

    return {
        "fips": fips,
        "year": year,
        "total_acres": total_acres,
        "ag_acres": ag_acres,
        "labor_intensive_acres": labor_acres,
        "pct_labor_intensive": pct_labor_intensive,
        "dominant_crop": dominant_crop,
        "dominant_crop_acres": dominant_crop_acres,
    }


def build_ca_county_crop_stats(year: int, progress_callback=None) -> pd.DataFrame:
    """Loop compute_county_crop_summary over every California county and
    return the results as one DataFrame (counties that error out are
    skipped, not raised -- one flaky response shouldn't kill a 58-county
    batch). Shared by pull_ca_county_crop_stats.py and leaflet_ca_map.py's
    in-app "compute now" fallback, so there's exactly one place this loop
    is implemented.

    `progress_callback(i, total, county_name, error_or_None)` is called
    after each county, if provided, so callers can render progress (a
    print statement for the CLI script, a Streamlit progress bar for the
    app) without duplicating the loop itself.
    """
    geojson = get_ca_counties_geojson()
    counties = [
        (f["properties"]["GEOID"], f["properties"].get("NAME", f["properties"]["GEOID"]))
        for f in geojson["features"]
    ]

    rows = []
    for i, (fips, name) in enumerate(counties, start=1):
        error = None
        try:
            summary = compute_county_crop_summary(fips, year)
            summary["county_name"] = name
            rows.append(summary)
        except Exception as e:
            error = str(e)
        if progress_callback:
            progress_callback(i, len(counties), name, error)
        time.sleep(REQUEST_DELAY)

    return pd.DataFrame(rows)


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 3958.8  # Earth radius, miles
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def sample_grid_in_radius(lat: float, lon: float, radius_miles: float,
                           spacing_miles: float, max_points: int = 400) -> list[tuple[float, float]]:
    """Generate a lat/lon grid covering a circle of `radius_miles` around a
    point, spaced roughly `spacing_miles` apart, capped at `max_points`.

    This is a coarse point-sampling stand-in for a proper polygon-buffer +
    raster-clip search (which would need rasterio/GDAL). Good enough for a
    hackathon prototype of "find candidate parcels of crop X near point Y".
    """
    lat_deg_per_mile = 1 / 69.0
    lon_deg_per_mile = 1 / (69.0 * max(math.cos(math.radians(lat)), 0.1))

    step_lat = spacing_miles * lat_deg_per_mile
    step_lon = spacing_miles * lon_deg_per_mile

    n_steps = max(1, int(radius_miles / spacing_miles))
    points = []
    for i in range(-n_steps, n_steps + 1):
        for j in range(-n_steps, n_steps + 1):
            plat = lat + i * step_lat
            plon = lon + j * step_lon
            if haversine_miles(lat, lon, plat, plon) <= radius_miles:
                points.append((plat, plon))

    if len(points) > max_points:
        # Evenly subsample rather than truncate, so coverage stays roughly uniform.
        stride = len(points) / max_points
        points = [points[int(i * stride)] for i in range(max_points)]

    return points


def search_crop_in_radius(lat: float, lon: float, radius_miles: float,
                           crop_code: int, year: int, spacing_miles: float = 1.0,
                           max_points: int = 400,
                           progress_callback=None) -> pd.DataFrame:
    """Sample a grid within `radius_miles` of (lat, lon) and flag which
    sampled points match `crop_code` for `year`. Returns a DataFrame of all
    sampled points with a `match` column, meant to be plotted on a map so an
    investigator can see candidate clusters worth visiting in person.
    """
    grid = sample_grid_in_radius(lat, lon, radius_miles, spacing_miles, max_points)
    rows = []
    for idx, (plat, plon) in enumerate(grid):
        try:
            pt = get_cdl_value(plat, plon, year)
            rows.append({"lat": plat, "lon": plon, "code": pt.code,
                         "crop_name": pt.crop_name, "match": pt.code == crop_code})
        except CDLServiceError:
            rows.append({"lat": plat, "lon": plon, "code": None,
                         "crop_name": "unknown", "match": False})
        if progress_callback:
            progress_callback((idx + 1) / len(grid))
        time.sleep(REQUEST_DELAY)
    return pd.DataFrame(rows)


if __name__ == "__main__":
    import sys

    if "--smoke-test" in sys.argv:
        print("Testing GetCDLValue near Fresno, CA (2022)...")
        try:
            result = get_cdl_value(36.7378, -119.7871, 2022)
            print(f"  -> {result}")
        except Exception as e:
            print(f"  FAILED: {e}")

        print("Testing GetCDLStat for Fresno County, CA (2022)...")
        try:
            df = get_cdl_stat_county(STATE_COUNTIES["California"]["Fresno County"], 2022)
            print(df.head())
        except Exception as e:
            print(f"  FAILED: {e}")
    else:
        print("Run with --smoke-test to check live connectivity to the CDL service.")
