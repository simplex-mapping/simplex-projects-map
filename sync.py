"""
Simplex projects map - sync

Reads the monday "Projects Main Board", applies the display rules, extracts the
boundary polygons from each project's AOI files and writes
site/data/projects.geojson for the web map (site/index.html).
It also adds the fixed "אוצר" (Otzar) areas with their latest flight rounds, read from
the Otzar Google Sheet (see the OTZAR section below).

Read-only against monday and the sheet: this script never changes anything there.
"""
import csv
import datetime
import io
import json
import os
import re
import sys
import time
import urllib.parse
import warnings
import zipfile
import xml.etree.ElementTree as ET

import numpy as np
import requests
import shapefile  # pip install pyshp
import shapely  # pip install shapely  (2.0 or newer)
from pyproj import CRS, Geod, Transformer  # pip install pyproj
from shapely.geometry import MultiPolygon, Polygon, mapping, shape
from shapely.ops import unary_union
from shapely.validation import make_valid

# =============================================================================
# CONFIG
# =============================================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# True  = only read the board and print what would be shown / dropped.
#         No AOI downloads, no files written.
# False = full sync. The GitHub workflow sets DRY_RUN=0.
DRY_RUN = os.environ.get("DRY_RUN", "1") != "0"

# Boards to read. Both must have the same column ids (listed below).
# A column a board does not have is simply treated as empty.
BOARDS = [
    {"id": 4762701524, "name": "Projects Main Board"},
    {"id": 9936151051, "name": "Projects Main Board - Archive"},
]
MONDAY_API_URL = "https://api.monday.com/v2"
MONDAY_ITEM_URL = "https://simplexmapping.monday.com/boards/{board}/pulses/{item}"
# Token: environment variable MONDAY_TOKEN, or a monday_token.txt file next to this script.
MONDAY_TOKEN = os.environ.get("MONDAY_TOKEN", "")
TOKEN_FILE = os.path.join(BASE_DIR, "monday_token.txt")

# Board columns
COL_STATUS = "status"                 # Project General Status
COL_NEW_OR_EXIST = "status5"          # New or Exist
COL_PRODUCTS = "dropdown3"            # Products
COL_EXTRA_PRODUCTS = "dropdown"       # Additional Products
COL_ORDER_DATE = "date_mkxwkebk"      # תאריך כניסת ההזמנה
COL_ORDER_DATE_FALLBACK = "date_1"    # Order Date
COL_SUBMIT_DATE = "date_mkxwp899"     # תאריך הגשת ההזמנה
COL_SUBMIT_DATE_FALLBACK = "date2"    # DP Delivery Date
COL_AOI = "files"                     # AOI
COL_FLIGHT_DATES = "mirror57"         # Flight Date: dates of the flights linked in "Flights" (connect_boards4)

# Resolution columns (cm). A resolution is shown only when the project has the matching product:
# (product name shown on the map, column id, words that identify the product in Products / Additional Products)
RESOLUTIONS = [
    ("3D", "status52", ["3D"]),                           # 3d Res
    ("Oblique", "status41", ["Oblique"]),                 # Oblique Res
    ("Orthophoto", "status28", ["Orthophoto", "Ortho T"]),  # Ortho Res (Ortho T = the mapi Ortho T2/T6 products)
    ("True Ortho", "dup__of_______________1", ["True Ortho"]),  # True Ortho Res
]

# Product labels that mean the same product on different boards
PRODUCT_ALIASES = {"3Dsim": "3D"}

# Display rules
EXCLUDED_STATUSES = ["Flight Pipeline", "Pending Order"]
OFF_THE_SHELF_LABELS = ["Of The Shelf"]
OFF_THE_SHELF_NAME_HINTS = ["מהמדף"]
COPY_MARKER = "(copy)"
# A "(copy)" item is always dropped when an item with the same name (without the
# marker) exists on the board. True = a copy with no such original is still shown
# once, under the clean name. False = every "(copy)" item is dropped.
KEEP_COPY_IF_NO_ORIGINAL = True
# AOI files whose name contains one of these are not project boundaries.
AOI_SKIP_NAME_PATTERNS = ["tzenzura", "tsenzura", "censor", "צנזור"]

# Geometry
SIMPLIFY_TOLERANCE_M = 3
MAX_AOI_FILE_MB = 50

# Files
OUTPUT_GEOJSON = os.path.join(BASE_DIR, "site", "data", "projects.geojson")
CACHE_FILE = os.path.join(BASE_DIR, "cache", "aoi_cache.json")
REPORT_FILE = os.path.join(BASE_DIR, "reports", "sync_report.csv")
OTZAR_REPORT_FILE = os.path.join(BASE_DIR, "reports", "otzar_report.csv")

# -----------------------------------------------------------------------------
# OTZAR ("אוצר"): fixed areas + the flight rounds tracked in a Google Sheet
# -----------------------------------------------------------------------------
# The areas: built from the zilum layer by tools/build_otzar_areas.py.
OTZAR_AREAS_FILE = os.path.join(BASE_DIR, "otzar", "otzar_areas.geojson")
# The sheet and its tab ("gid" in the sheet's address) that lists every round.
OTZAR_SHEET_ID = "1nWZHdpBtmSRrCeCo1v5pWaXKvKhyDyP9bCpuOtDkOeE"
OTZAR_SHEET_GID = 1234057256  # "טבלת ניהול אוצר- חדשה"
OTZAR_SHEET_URL = "https://docs.google.com/spreadsheets/d/%s/edit#gid=%d" % (OTZAR_SHEET_ID, OTZAR_SHEET_GID)
# Read-only access through a Google service account: share the sheet with the account's e-mail as Viewer.
# Its key: the JSON text in the GOOGLE_SERVICE_ACCOUNT_JSON environment variable (GitHub secret),
# or a google_service_account.json file next to this script. No key = the Otzar areas are left out.
GOOGLE_KEY_ENV = "GOOGLE_SERVICE_ACCOUNT_JSON"
GOOGLE_KEY_FILE = os.path.join(BASE_DIR, "google_service_account.json")
SHEETS_API_URL = "https://sheets.googleapis.com/v4/spreadsheets/"
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
# Columns, found by a word in their header (row 1).
OTZAR_COLUMNS = {"area": "אזור", "round": "פעימה", "photo": "תאריך צילום", "delivered": "SHP"}
OTZAR_FROM = "2025-01-01"  # rounds photographed earlier are ignored
OTZAR_MAX_ROUNDS = 12      # rounds kept per area, newest first
# A round is shown only once its "SHP + PDF + EXCEL" cell holds a date.
# A row whose text holds one of these words (anywhere in the row) was photographed only in part.
OTZAR_PARTIAL_WORDS = ["חלקי", "השלמה", "לא צולם במלואו"]
OTZAR_PARTIAL_NOTE = "צולם חלקית נא לוודא כיסוי"
OTZAR_STATUS = "אוצר"           # shown as the area's status, with its own map colour
OTZAR_NAME_PREFIX = "אוצר - "
# Area names in the sheet that differ from the area names in otzar_areas.geojson.
# Names are compared after normalize_area_name(). An empty list = an area with no polygon (skipped).
# Also handled without an entry: "A + B" (both areas); "(...)" and the words "השלמה", "ערים" (dropped).
OTZAR_ALIASES = {
    "דרום": ["דרום מערב", "דרום מזרח"],  # before the south was split (March 2025)
    "דרום (רק החלק המערבי שצולם באפריל)": ["דרום מערב"],
    "דרום (רק החלק המערכי שצולם באפריל)": ["דרום מערב"],  # spelled so in the sheet (June 2026)
    "בש": ["באר שבע"],
    "מטה יהודה שלישוני": ["מטה יהודה"],
    "חיפה - כרמל": ["כרמל"],
    "ואדי": [],  # ואדי ערה: no polygon (old area)
    "ואדי ערה": [],
    "חיפה - ואדי ערה": [],
}
CACHE_VERSION = "v3"  # change to force every AOI to be parsed again

# Where projects are expected. A boundary outside all of these is flagged in the report,
# since it usually means a wrong coordinate system in the AOI file. [min lon, min lat, max lon, max lat]
KNOWN_AREAS = {
    "Israel": [34.2, 29.4, 35.95, 33.4],
    "Italy": [6.6, 35.4, 18.6, 47.1],
    "USA": [-125, 24, -66, 49.5],
    "Ecuador": [-81.2, -5.1, -75.1, 1.5],
}

# =============================================================================
# monday API
# =============================================================================
ITEMS_QUERY = """
query ($board: [ID!], $cursor: String, $cols: [String!]) {
  boards(ids: $board) {
    items_page(limit: 500, cursor: $cursor) {
      cursor
      items {
        id
        name
        created_at
        column_values(ids: $cols) {
          id
          text
          ... on FileValue { files { ... on FileAssetValue { name asset { id file_extension } } } }
          ... on MirrorValue { display_value }
        }
      }
    }
  }
}
"""

ASSETS_QUERY = "query ($ids: [ID!]!) { assets(ids: $ids) { id name file_size public_url } }"


def get_token():
    if MONDAY_TOKEN:
        return MONDAY_TOKEN.strip()
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, encoding="utf-8") as f:
            return f.read().strip()
    sys.exit("No monday token. Set MONDAY_TOKEN or create monday_token.txt next to sync.py.")


def gql(query, variables=None, retries=4):
    headers = {"Authorization": get_token(), "Content-Type": "application/json"}
    for attempt in range(retries):
        resp = requests.post(MONDAY_API_URL, json={"query": query, "variables": variables or {}},
                             headers=headers, timeout=90)
        if resp.status_code in (429, 500, 502, 503, 504):
            time.sleep(10 * (attempt + 1))
            continue
        body = resp.json()
        if "errors" in body:
            text = json.dumps(body["errors"])
            if "omplexity" in text or "RATE_LIMIT" in text.upper():
                time.sleep(20 * (attempt + 1))
                continue
            raise RuntimeError("monday API error: " + text)
        return body["data"]
    raise RuntimeError("monday API did not answer after %d attempts" % retries)


def fetch_items():
    cols = [COL_STATUS, COL_NEW_OR_EXIST, COL_PRODUCTS, COL_EXTRA_PRODUCTS, COL_ORDER_DATE,
            COL_ORDER_DATE_FALLBACK, COL_SUBMIT_DATE, COL_SUBMIT_DATE_FALLBACK, COL_AOI,
            COL_FLIGHT_DATES] + [r[1] for r in RESOLUTIONS]
    items = []
    for board in BOARDS:
        raw, cursor = [], None
        while True:
            page = gql(ITEMS_QUERY, {"board": [str(board["id"])], "cursor": cursor, "cols": cols})
            page = page["boards"][0]["items_page"]
            raw += page["items"]
            cursor = page["cursor"]
            if not cursor:
                break
        print("  %-32s %d items" % (board["name"], len(raw)))
        items += [parse_item(it, board) for it in raw]
    return items


def split_labels(text):
    labels = []
    for p in (text or "").split(","):
        p = PRODUCT_ALIASES.get(p.strip(), p.strip())
        if p and p not in labels:
            labels.append(p)
    return labels


def parse_item(it, board):
    cv = {c["id"]: c for c in it["column_values"]}

    def text(col):
        return ((cv.get(col) or {}).get("text") or "").strip()

    files = []
    for f in (cv.get(COL_AOI) or {}).get("files") or []:
        asset = f.get("asset")
        if asset:
            files.append({"id": str(asset["id"]), "name": f.get("name") or ""})
    products = split_labels(text(COL_PRODUCTS))
    extra = split_labels(text(COL_EXTRA_PRODUCTS))
    resolution = []
    for product, col, words in RESOLUTIONS:
        value = text(col)
        has_product = any(w.lower() in p.lower() for p in products + extra for w in words)
        if value and has_product:
            resolution.append({"product": product, "cm": value})
    return {
        "id": str(it["id"]),
        "board_id": board["id"],
        "board_name": board["name"],
        "name": it["name"].strip(),
        "created": it.get("created_at") or "",
        "status": text(COL_STATUS),
        "new_or_exist": text(COL_NEW_OR_EXIST),
        "products": products,
        "extra": extra,
        "resolution": resolution,
        "flights": sorted(set(re.findall(r"\d{4}-\d{2}-\d{2}", (cv.get(COL_FLIGHT_DATES) or {}).get("display_value") or ""))),
        "order": text(COL_ORDER_DATE)[:10] or text(COL_ORDER_DATE_FALLBACK)[:10],
        "submitted": text(COL_SUBMIT_DATE)[:10] or text(COL_SUBMIT_DATE_FALLBACK)[:10],
        "files": files,
    }


# =============================================================================
# Display rules
# =============================================================================
def base_name(name):
    return re.sub(r"\s+", " ", name.replace(COPY_MARKER, " ")).strip()


def is_copy(name):
    return COPY_MARKER in name


def select_projects(items):
    """Apply the display rules. Returns (projects to show, {item id: reason dropped})."""
    dropped = {}
    originals_on_board = {base_name(i["name"]) for i in items if not is_copy(i["name"])}

    survivors = []
    for i in items:
        if i["new_or_exist"] in OFF_THE_SHELF_LABELS or any(h in i["name"] for h in OFF_THE_SHELF_NAME_HINTS):
            dropped[i["id"]] = "off the shelf"
        elif i["status"] in EXCLUDED_STATUSES:
            dropped[i["id"]] = "status: " + i["status"]
        elif not i["files"]:
            dropped[i["id"]] = "no AOI file"
        elif is_copy(i["name"]) and (not KEEP_COPY_IF_NO_ORIGINAL or base_name(i["name"]) in originals_on_board):
            dropped[i["id"]] = "copy"
        else:
            survivors.append(i)

    # Oldest item wins. Originals: one per name + order date. Copies: one per name.
    survivors.sort(key=lambda i: (i["created"], int(i["id"])))
    shown, seen = [], set()
    for i in survivors:
        key = ("copy", base_name(i["name"])) if is_copy(i["name"]) else (i["name"], i["order"])
        if key in seen:
            dropped[i["id"]] = "duplicate name + date"
            continue
        seen.add(key)
        shown.append(i)
    return shown, dropped


# =============================================================================
# AOI files -> boundary polygons (WGS84)
# =============================================================================
WGS84 = CRS.from_epsg(4326)
ITM = CRS.from_epsg(2039)
GEOD = Geod(ellps="WGS84")
POLYGON_SHAPE_TYPES = (5, 15, 25)  # Polygon, PolygonZ, PolygonM
SHAPE_TYPE_NAMES = {0: "empty", 1: "points", 3: "lines", 8: "points", 11: "points", 13: "lines",
                    18: "points", 21: "points", 23: "lines", 28: "points", 31: "multipatch"}
# Some AOI shapefiles are padded with zeros; pyshp reads them fine and only warns.
warnings.filterwarnings("ignore", message="Declared file size")


def crs_from_prj(prj_text):
    if not prj_text:
        return None
    if re.search(r"Israel(i)?_TM|Israel_1993", prj_text, flags=re.I):
        return ITM
    # Old Israeli grid (Palestine 1923, Cassini). It comes in two variants that differ only by
    # 1,000,000 m of false northing, so pick the variant by that parameter, never by a loose match.
    if re.search(r"Palestine_1923", prj_text, flags=re.I) or (
            re.search(r"Cassini", prj_text, flags=re.I) and "35.212" in prj_text):
        m = re.search(r'false_northing"\s*,\s*(-?[\d.]+)', prj_text, flags=re.I)
        return CRS.from_epsg(28193 if m and float(m.group(1)) > 500000 else 28191)
    try:
        crs = CRS.from_wkt(prj_text)
    except Exception:
        return None
    try:
        epsg = crs.to_epsg(min_confidence=70)  # a loose match can pick a look-alike grid
        if epsg:
            return CRS.from_epsg(epsg)
    except Exception:
        pass
    return crs


def guess_crs(bounds):
    """Coordinate system for a layer that came without one, judged by its extent."""
    minx, miny, maxx, maxy = bounds
    if -180 <= minx and maxx <= 180 and -90 <= miny and maxy <= 90:
        return WGS84
    if 100000 < minx and maxx < 300000:
        if 350000 < miny and maxy < 850000:
            return ITM                      # Israeli TM Grid
        if -100000 < miny and maxy < 350000:
            return CRS.from_epsg(28191)     # old grid, north
        if 850000 < miny and maxy < 1400000:
            return CRS.from_epsg(28193)     # old grid, south (+1,000,000)
    if 500000 < minx and maxx < 900000 and 3200000 < miny and maxy < 3750000:
        return CRS.from_epsg(32636)         # UTM 36N
    return None


def to_wgs84(geoms, crs):
    """Reproject shapely geometries to lon/lat and drop Z."""
    if not geoms:
        return []
    if crs is None:
        crs = guess_crs(unary_union([g.envelope for g in geoms]).bounds)
    if crs is None:
        raise ValueError("unknown coordinate system")
    tr = Transformer.from_crs(crs, WGS84, always_xy=True)
    out = []
    for g in geoms:
        g2 = shapely.transform(g, lambda c: np.column_stack(tr.transform(c[:, 0], c[:, 1])))
        minx, miny, maxx, maxy = g2.bounds
        if not (-180 <= minx <= maxx <= 180 and -90 <= miny <= maxy <= 90):
            raise ValueError("coordinates outside the world after reprojection")
        out.append(g2)
    return out


def only_polygons(geom):
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    if hasattr(geom, "geoms"):
        return [p for g in geom.geoms for p in only_polygons(g)]
    return []


def open_shapefile(shp_bytes, shx_bytes):
    """Returns (layer shape type, shapes). Reads the .shp on its own first: a broken
    .shx index is common in the AOI files and is not needed to read the shapes."""
    error = None
    for shx in ([None, shx_bytes] if shx_bytes else [None]):
        try:
            reader = shapefile.Reader(shp=io.BytesIO(shp_bytes), shx=io.BytesIO(shx) if shx else None)
            return reader.shapeType, list(reader.iterShapes())
        except Exception as e:
            error = e
    raise error


class NotPolygons(Exception):
    pass


def read_shapefile(shp_bytes, shx_bytes, prj_text):
    shape_type, shapes = open_shapefile(shp_bytes, shx_bytes)
    if shape_type not in POLYGON_SHAPE_TYPES:
        raise NotPolygons("not a polygon layer (%s)" % SHAPE_TYPE_NAMES.get(shape_type, "type %s" % shape_type))
    geoms = []
    for shp in shapes:
        if shp.shapeType in POLYGON_SHAPE_TYPES and len(shp.points) >= 3:
            geoms += only_polygons(make_valid(shape(shp.__geo_interface__)))
    return to_wgs84(geoms, crs_from_prj(prj_text))


def kml_ring(coordinates_text):
    pts = []
    for token in (coordinates_text or "").split():
        parts = token.split(",")
        if len(parts) >= 2:
            pts.append((float(parts[0]), float(parts[1])))
    return pts


def read_kml(data):
    root = ET.fromstring(data)
    local = lambda el: el.tag.rsplit("}", 1)[-1]
    geoms = []
    for el in root.iter():
        if local(el) != "Polygon":
            continue
        outer, holes = None, []
        for boundary in el:
            ring = next((kml_ring(c.text) for c in boundary.iter() if local(c) == "coordinates"), [])
            if len(ring) < 3:
                continue
            if local(boundary) == "outerBoundaryIs":
                outer = ring
            elif local(boundary) == "innerBoundaryIs":
                holes.append(ring)
        if outer:
            geoms += only_polygons(make_valid(Polygon(outer, holes)))
    return geoms


def read_geojson(data):
    doc = json.loads(data.decode("utf-8-sig"))
    if doc.get("type") == "FeatureCollection":
        raw = [f.get("geometry") for f in doc.get("features") or []]
    elif doc.get("type") == "Feature":
        raw = [doc.get("geometry")]
    else:
        raw = [doc]
    geoms = []
    for g in raw:
        if g and g.get("type") in ("Polygon", "MultiPolygon"):
            geoms += only_polygons(make_valid(shape(g)))
    crs = None
    m = re.search(r"EPSG:+(\d+)", json.dumps(doc.get("crs") or ""))
    if m:
        crs = CRS.from_epsg(int(m.group(1)))
    elif doc.get("crs") and "CRS84" in json.dumps(doc["crs"]):
        crs = WGS84
    return to_wgs84(geoms, crs)


def read_zip(data, depth=0):
    geoms, notes = [], []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        lower = {n.lower(): n for n in names}
        for n in names:
            low = n.lower()
            try:
                if low.endswith(".shp"):
                    shx = lower.get(low[:-4] + ".shx")
                    prj = lower.get(low[:-4] + ".prj")
                    geoms += read_shapefile(z.read(n), z.read(shx) if shx else None,
                                            z.read(prj).decode("utf-8", "replace") if prj else None)
                elif low.endswith(".kml"):
                    geoms += read_kml(z.read(n))
                elif low.endswith((".geojson", ".json")):
                    geoms += read_geojson(z.read(n))
                elif low.endswith((".zip", ".kmz")) and depth < 2:
                    g, nt = read_zip(z.read(n), depth + 1)
                    geoms += g
                    notes += nt
            except Exception as e:
                notes.append("%s: %s" % (os.path.basename(n), e))
        if not geoms and not notes:
            kinds = sorted({os.path.splitext(n)[1].lower() or "(no extension)" for n in names})
            notes.append("no shapefile, KML or GeoJSON inside (holds: %s)" % ", ".join(kinds[:8]))
    return geoms, notes


def read_aoi_files(files):
    """files: [{'name', 'data'}] for one project. Returns (polygons in WGS84, notes)."""
    geoms, notes = [], []
    by_name = {f["name"].lower(): f for f in files}
    for f in files:
        low = f["name"].lower()
        ext = os.path.splitext(low)[1]
        if any(p in low for p in AOI_SKIP_NAME_PATTERNS):
            notes.append("%s: skipped by name" % f["name"])
            continue
        try:
            if ext in (".zip", ".kmz"):
                g, nt = read_zip(f["data"])
                geoms += g
                notes += ["%s > %s" % (f["name"], n) for n in nt]
            elif ext == ".kml":
                geoms += read_kml(f["data"])
            elif ext in (".geojson", ".json"):
                geoms += read_geojson(f["data"])
            elif ext == ".shp":  # loose shapefile parts uploaded one by one
                shx = by_name.get(low[:-4] + ".shx")
                prj = by_name.get(low[:-4] + ".prj")
                geoms += read_shapefile(f["data"], shx["data"] if shx else None,
                                        prj["data"].decode("utf-8", "replace") if prj else None)
            elif ext not in (".shx", ".dbf", ".prj", ".cpg", ".sbn", ".sbx", ".qix", ".xml"):
                notes.append("%s: unsupported file type" % f["name"])
        except Exception as e:
            notes.append("%s: %s" % (f["name"], e))
    return geoms, notes


def build_boundary(geoms):
    """Merge a project's polygons into one simplified (Multi)Polygon, as GeoJSON."""
    polys = only_polygons(unary_union(geoms)) if geoms else []
    if not polys:
        return None, 0.0
    merged = polys[0] if len(polys) == 1 else MultiPolygon(polys)
    simple = merged.simplify(SIMPLIFY_TOLERANCE_M / 111000.0, preserve_topology=True)
    polys = only_polygons(make_valid(simple)) or polys
    merged = polys[0] if len(polys) == 1 else MultiPolygon(polys)
    area_km2 = abs(GEOD.geometry_area_perimeter(merged)[0]) / 1e6
    geojson = json.loads(json.dumps(mapping(merged)), parse_float=lambda v: round(float(v), 6))
    return geojson, round(area_km2, 2)


def in_known_area(geometry):
    c = shape(geometry).centroid
    return any(b[0] <= c.x <= b[2] and b[1] <= c.y <= b[3] for b in KNOWN_AREAS.values())


# =============================================================================
# Cache + downloads
# =============================================================================
def load_cache():
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def cache_key(project):
    return CACHE_VERSION + ":" + ",".join(sorted(f["id"] for f in project["files"]))


def download_assets(asset_ids):
    """Returns {asset id: bytes}. Raises on a failed download so nothing wrong gets cached."""
    out = {}
    for start in range(0, len(asset_ids), 50):
        chunk = asset_ids[start:start + 50]
        for a in gql(ASSETS_QUERY, {"ids": chunk})["assets"]:
            if (a.get("file_size") or 0) > MAX_AOI_FILE_MB * 1024 * 1024:
                out[str(a["id"])] = None
                continue
            resp = requests.get(a["public_url"], timeout=120)
            resp.raise_for_status()
            out[str(a["id"])] = resp.content
    return out


def resolve_boundaries(projects, cache):
    """Fill cache entries for projects whose AOI files were not parsed yet."""
    todo = [p for p in projects if cache_key(p) not in cache]
    print("AOI: %d projects cached, %d to download" % (len(projects) - len(todo), len(todo)))
    for n, p in enumerate(todo, 1):
        try:
            blobs = download_assets([f["id"] for f in p["files"]])
        except Exception as e:
            print("  download failed for %s (%s): %s" % (p["id"], p["name"], e))
            continue  # not cached: tried again on the next run
        files = [{"name": f["name"], "data": blobs[f["id"]]} for f in p["files"] if blobs.get(f["id"])]
        try:
            geoms, notes = read_aoi_files(files)
            notes += ["%s: larger than %d MB, skipped" % (f["name"], MAX_AOI_FILE_MB)
                      for f in p["files"] if f["id"] in blobs and blobs[f["id"]] is None]
            geometry, area = build_boundary(geoms)
            if geometry and not in_known_area(geometry):
                notes.append("boundary lies outside %s: check the AOI's coordinate system" % ", ".join(KNOWN_AREAS))
                print("  outside known areas: %s (%s)" % (p["id"], p["name"]))
        except Exception as e:  # one broken boundary must not stop the whole sync
            print("  boundary failed for %s (%s): %s" % (p["id"], p["name"], e))
            geometry, area, notes = None, 0.0, ["boundary could not be built: %s" % e]
        cache[cache_key(p)] = {"geometry": geometry, "area_km2": area, "notes": notes}
        if n % 25 == 0:
            print("  %d / %d" % (n, len(todo)))
            save_json(CACHE_FILE, cache)
    return cache


# =============================================================================
# Otzar ("אוצר") areas and their rounds from the Google Sheet
# =============================================================================
SHEETS_EPOCH = datetime.date(1899, 12, 30)  # Google Sheets date serial 0


def google_token():
    """Access token for the service account, or None when no key is set up."""
    info = os.environ.get(GOOGLE_KEY_ENV, "").strip()
    if not info and os.path.exists(GOOGLE_KEY_FILE):
        with open(GOOGLE_KEY_FILE, encoding="utf-8") as f:
            info = f.read().strip()
    if not info:
        return None
    from google.oauth2 import service_account  # pip install google-auth
    import google.auth.transport.requests
    creds = service_account.Credentials.from_service_account_info(json.loads(info), scopes=[SHEETS_SCOPE])
    creds.refresh(google.auth.transport.requests.Request())
    return creds.token


def sheets_get(path, token, params=None, retries=4):
    url = SHEETS_API_URL + OTZAR_SHEET_ID + path
    for attempt in range(retries):
        resp = requests.get(url, params=params or {}, headers={"Authorization": "Bearer " + token}, timeout=60)
        if resp.status_code in (429, 500, 502, 503, 504):
            time.sleep(10 * (attempt + 1))
            continue
        if resp.status_code in (403, 404):
            raise RuntimeError("Otzar sheet: no access (%d). Share the sheet with the service account's e-mail "
                               "as Viewer." % resp.status_code)
        resp.raise_for_status()
        return resp.json()
    raise RuntimeError("Google Sheets did not answer after %d attempts" % retries)


def fetch_otzar_rows():
    """All rows of the Otzar tab as lists of cell values (dates as serial numbers), or None
    when no service account key is set up."""
    token = google_token()
    if not token:
        return None
    meta = sheets_get("", token, {"fields": "sheets.properties(sheetId,title)"})
    title = next((s["properties"]["title"] for s in meta.get("sheets", [])
                  if s["properties"]["sheetId"] == OTZAR_SHEET_GID), None)
    if title is None:
        raise RuntimeError("Otzar sheet: no tab with gid %d" % OTZAR_SHEET_GID)
    rng = urllib.parse.quote("'%s'!A:Z" % title.replace("'", "''"), safe="")
    body = sheets_get("/values/" + rng, token, {"valueRenderOption": "UNFORMATTED_VALUE",
                                                 "dateTimeRenderOption": "SERIAL_NUMBER"})
    return body.get("values", [])


def sheet_date(value):
    """A sheet cell as an ISO date: a date serial number, or text written day/month/year."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if 20000 < value < 80000:  # 1954 .. 2119
            return (SHEETS_EPOCH + datetime.timedelta(days=int(value))).isoformat()
        return None
    m = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4}|\d{2})", str(value or "").strip())
    if not m:
        return None
    day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        return datetime.date(year + 2000 if year < 100 else year, month, day).isoformat()
    except ValueError:
        return None


def normalize_area_name(name):
    name = re.sub(r"[\"'׳״“”]", "", str(name or ""))
    name = re.sub(r"\bוואדי\b", "ואדי", name)
    return re.sub(r"\s+", " ", name).strip()


def otzar_area_names(sheet_name, known):
    """Area names (from otzar_areas.geojson) for a name in the sheet. [] = an area with no
    polygon, None = a name this script does not know."""
    name = normalize_area_name(sheet_name)
    if name in OTZAR_ALIASES:
        return list(OTZAR_ALIASES[name])
    if name in known:
        return [name]
    if "+" in name:
        out = []
        for piece in name.split("+"):
            names = otzar_area_names(piece, known)
            if names is None:
                return None
            out += [n for n in names if n not in out]
        return out
    base = normalize_area_name(re.sub(r"\(.*?\)|\bהשלמה\b|\bערים\b", " ", name))
    if base and base != name:
        return otzar_area_names(base, known)
    return None


def round_label(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(int(value))
    m = re.match(r"\s*(\d+)", str(value or ""))
    return m.group(1) if m else ""


def find_columns(header):
    cols = {}
    for key, word in OTZAR_COLUMNS.items():
        idx = next((i for i, h in enumerate(header) if word in str(h)), None)
        if idx is None:
            raise RuntimeError("Otzar sheet: no column with '%s' in its header" % word)
        cols[key] = idx
    return cols


def parse_otzar_rows(rows, known):
    """Returns ({area name: [rounds, newest first]}, report rows)."""
    if not rows:
        return {}, []
    cols = find_columns(rows[0])
    rounds, report = {}, []
    for n, row in enumerate(rows[1:], start=2):
        cell = lambda key: row[cols[key]] if cols[key] < len(row) else ""
        sheet_name = str(cell("area")).strip()
        if not sheet_name:
            continue
        photo = sheet_date(cell("photo"))
        if photo and photo < OTZAR_FROM:
            continue
        delivered_cell = cell("delivered")
        delivered = sheet_date(delivered_cell)
        names = otzar_area_names(sheet_name, known)
        if not photo:
            result = "waiting: no photo date"
        elif not (delivered or re.search(r"\d", str(delivered_cell))):
            result = "waiting: SHP + PDF + EXCEL is empty"
        elif names is None:
            result = "unknown area name: add it to OTZAR_ALIASES"
        elif not names:
            result = "no polygon for this area"
        else:
            text = " ".join(str(v) for v in row)
            partial = any(w in text for w in OTZAR_PARTIAL_WORDS)
            for name in names:
                rounds.setdefault(name, []).append({"date": photo, "round": round_label(cell("round")),
                                                     "delivered": delivered, "partial": partial, "row": n})
            result = "shown: " + ", ".join(names) + (" (partial)" if partial else "")
        report.append([n, sheet_name, photo or "", str(delivered_cell), result])

    for name, items in rounds.items():
        by_date = {}
        for r in sorted(items, key=lambda r: r["row"]):
            if r["date"] in by_date:  # two rows for one area and date: one round, partial only if both are
                by_date[r["date"]]["partial"] = by_date[r["date"]]["partial"] and r["partial"]
            else:
                by_date[r["date"]] = r
        newest = sorted(by_date.values(), key=lambda r: r["date"], reverse=True)
        rounds[name] = newest[:OTZAR_MAX_ROUNDS]
        for r in newest[OTZAR_MAX_ROUNDS:]:
            report.append([r["row"], name, r["date"], "", "older than the last %d rounds" % OTZAR_MAX_ROUNDS])
    return rounds, report


def load_otzar_areas():
    with open(OTZAR_AREAS_FILE, encoding="utf-8") as f:
        return json.load(f)["features"]


def otzar_features(rows):
    """Map features for the Otzar areas, with their rounds. Returns (features, report rows)."""
    areas = load_otzar_areas()
    rounds, report = parse_otzar_rows(rows, {a["properties"]["name"] for a in areas})
    features = []
    for a in areas:
        p = a["properties"]
        items = rounds.get(p["name"], [])
        features.append({
            "type": "Feature",
            "geometry": a["geometry"],
            "properties": {
                "id": "otzar-" + p["key"],
                "kind": "otzar",
                "name": OTZAR_NAME_PREFIX + p["name"],
                "area_name": p["name"],
                "code": p["code"],
                "status": OTZAR_STATUS,
                "products": [],
                "extra": [],
                "resolution": [],
                "flights": sorted(r["date"] for r in items),
                "rounds": [{"date": r["date"], "round": r["round"], "delivered": r["delivered"],
                            "note": OTZAR_PARTIAL_NOTE if r["partial"] else None} for r in items],
                "order": None,
                "submitted": None,
                "area_km2": p["area_km2"],
                "board": "אוצר",
                "url": OTZAR_SHEET_URL,
            },
        })
    return features, report


def write_otzar_report(report):
    os.makedirs(os.path.dirname(OTZAR_REPORT_FILE), exist_ok=True)
    with open(OTZAR_REPORT_FILE, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["sheet row", "area in sheet", "photo date", "SHP + PDF + EXCEL", "result"])
        w.writerows(sorted(report, key=lambda r: r[0]))


def read_otzar():
    """(features, report) for the Otzar areas, or (None, None) when the sheet key is not set up."""
    rows = fetch_otzar_rows()
    if rows is None:
        print("Otzar: no Google service account key (%s or %s): the Otzar areas are left out."
              % (GOOGLE_KEY_ENV, os.path.basename(GOOGLE_KEY_FILE)))
        return None, None
    features, report = otzar_features(rows)
    shown = sum(len(f["properties"]["rounds"]) for f in features)
    print("Otzar: %d areas, %d rounds shown (from %s, last %d per area)" % (len(features), shown, OTZAR_FROM, OTZAR_MAX_ROUNDS))
    for result in sorted({r[4] for r in report if not r[4].startswith("shown")}):
        names = sorted({str(r[1]) for r in report if r[4] == result})
        print("  %-45s %s" % (result, ", ".join(names)))
    return features, report


# =============================================================================
# Output
# =============================================================================
def build_feature(p, entry):
    return {
        "type": "Feature",
        "geometry": entry["geometry"],
        "properties": {
            "id": p["id"],
            "name": base_name(p["name"]),
            "status": p["status"],
            "products": p["products"],
            "extra": p["extra"],
            "resolution": p["resolution"],
            "flights": p["flights"],
            "order": p["order"] or None,
            "submitted": p["submitted"] or None,
            "area_km2": entry["area_km2"],
            "board": p["board_name"],
            "url": MONDAY_ITEM_URL.format(board=p["board_id"], item=p["id"]),
        },
    }


def write_report(items, decisions):
    os.makedirs(os.path.dirname(REPORT_FILE), exist_ok=True)
    with open(REPORT_FILE, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["board", "item id", "name", "result", "status", "new or exist", "order date", "AOI files", "notes"])
        for i in items:
            result, notes = decisions.get(i["id"], ("", ""))
            w.writerow([i["board_name"], i["id"], i["name"], result, i["status"], i["new_or_exist"], i["order"],
                        "; ".join(f["name"] for f in i["files"]), notes])


def summarize(decisions):
    counts = {}
    for result, _ in decisions.values():
        counts[result] = counts.get(result, 0) + 1
    for result, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        print("  %4d  %s" % (n, result))


def main():
    # The sheet is read first: if it is set up but cannot be read, the sync stops here and the
    # map that is online stays as it was, instead of losing the Otzar areas until the next run.
    print("Reading the Otzar sheet ...")
    otzar, otzar_report = read_otzar()

    print("Reading monday boards ...")
    items = fetch_items()
    print("%d items in total" % len(items))
    shown, dropped = select_projects(items)
    decisions = {item_id: ("dropped: " + reason, "") for item_id, reason in dropped.items()}

    if DRY_RUN:
        for p in shown:
            decisions[p["id"]] = ("passes the rules (AOI not checked in dry run)", "")
        summarize(decisions)
        print("DRY_RUN is on: nothing downloaded, nothing written. Set DRY_RUN = False for a full sync.")
        return

    cache = resolve_boundaries(shown, load_cache())
    features = []
    for p in shown:
        entry = cache.get(cache_key(p))
        notes = "; ".join(entry["notes"]) if entry else ""
        if entry is None:
            decisions[p["id"]] = ("dropped: AOI download failed", "")
        elif not entry["geometry"]:
            decisions[p["id"]] = ("dropped: no boundary polygon in AOI", notes)
        else:
            decisions[p["id"]] = ("shown", notes)
            features.append(build_feature(p, entry))

    # Keep only cache entries that are still in use.
    in_use = {cache_key(p) for p in shown}
    cache = {k: v for k, v in cache.items() if k in in_use}

    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    collection = {
        "type": "FeatureCollection",
        "meta": {"generated_at": now, "boards": [b["id"] for b in BOARDS]},
        "features": features + (otzar or []),
    }
    save_json(OUTPUT_GEOJSON, collection)
    save_json(CACHE_FILE, cache)
    write_report(items, decisions)
    if otzar_report is not None:
        write_otzar_report(otzar_report)
    summarize(decisions)
    print("Wrote %d projects and %d Otzar areas to %s" % (len(features), len(otzar or []), OUTPUT_GEOJSON))


if __name__ == "__main__":
    main()
