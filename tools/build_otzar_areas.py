"""
Builds otzar/otzar_areas.geojson (the "אוצר" areas shown on the map) from the zilum areas shapefile.

Run it again whenever the zilum layer changes:

    python tools/build_otzar_areas.py "D:/path/zilum_areas_with_code_new_v7.shp"

Each area is found by its Zilum_Code (CODES below); "key" is the area's stable id on the map. The name must match the canonical area names
that sync.py uses for the Otzar sheet (OTZAR_ALIASES there).
Rules agreed for v7:
- Code 1 holds two areas: its largest part is "מרכז" including "מרכז מורחב", and a part lying inside it is
  "מרכז מורחב". So "מרכז" = the largest part minus "מרכז מורחב", plus any separate small parts of code 1.
- Every other code keeps only its largest part; the extra parts are not part of the area.
- Codes not listed (10K, 10K2: old areas) are skipped. A code that appears twice is read once.
"""
import json
import os
import sys

import numpy as np
import shapefile  # pip install pyshp
import shapely
from pyproj import CRS, Geod, Transformer
from shapely.geometry import MultiPolygon, Polygon, mapping, shape
from shapely.ops import unary_union
from shapely.validation import make_valid

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT = os.path.join(BASE_DIR, "otzar", "otzar_areas.geojson")

CODE_FIELD = "Zilum_Code"
CENTER_CODE = "1"
CENTER_NAME = "מרכז"
CENTER_INNER_NAME = "מרכז מורחב"
CODES = {
    "2B": "כרמל",
    "2C": "חיפה מורחב",
    "3": "ירושלים",
    "4": "גליל עליון",
    "5": "גליל תחתון",
    "6": "דרום מערב",
    "7": "דרום מזרח",
    "9D": "שפלה דרום",
    "9M": "שפלה מרכז",
    "9Y": "מטה יהודה",
    "21": "טבריה",
    "22": "חדרה",
    "23": "בית שמש",
    "24": "באר שבע",
}
SIMPLIFY_TOLERANCE_M = 3   # same as the project boundaries in sync.py
ITM = CRS.from_epsg(2039)
GEOD = Geod(ellps="WGS84")


def polygons(geom):
    if geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    return [p for g in getattr(geom, "geoms", []) for p in polygons(g)]


def parts_of(shp):
    """The record's parts as separate valid polygons (outer rings with their holes). Each part is
    repaired on its own: repairing the whole record would merge parts that overlap (code 1, 2C)."""
    geom = shape(shp.__geo_interface__)
    parts = getattr(geom, "geoms", [geom])
    return sorted((p for part in parts for p in polygons(make_valid(part))), key=lambda p: -p.area)


def as_geojson(geom):
    geom = geom.simplify(SIMPLIFY_TOLERANCE_M, preserve_topology=True)
    polys = polygons(make_valid(geom))
    geom = polys[0] if len(polys) == 1 else MultiPolygon(polys)
    tr = Transformer.from_crs(ITM, CRS.from_epsg(4326), always_xy=True)
    wgs = shapely.transform(geom, lambda c: np.column_stack(tr.transform(c[:, 0], c[:, 1])))
    km2 = abs(GEOD.geometry_area_perimeter(wgs)[0]) / 1e6
    return json.loads(json.dumps(mapping(wgs)), parse_float=lambda v: round(float(v), 6)), round(km2, 2)


def main(shp_path):
    prj = open(shp_path[:-4] + ".prj", encoding="utf-8", errors="replace").read()
    if "Israel" not in prj:
        sys.exit("Expected the layer in the Israeli TM Grid (got: %s)" % prj[:80])
    reader = shapefile.Reader(shp_path, encoding="utf-8")
    fields = [f[0] for f in reader.fields[1:]]
    areas, seen = {}, set()
    for rec, shp in zip(reader.iterRecords(), reader.iterShapes()):
        code = str(dict(zip(fields, rec))[CODE_FIELD]).strip()
        if code in seen:
            print("  %-5s appears again: skipped" % code)
            continue
        seen.add(code)
        parts = parts_of(shp)
        if code == CENTER_CODE:
            big = parts[0]
            inner = [p for p in parts[1:] if p.intersection(big).area > 0.9 * p.area]
            others = [p for p in parts[1:] if p not in inner]
            inner_geom = unary_union(inner)
            areas[CENTER_INNER_NAME] = (code, code + "-ext", inner_geom)
            areas[CENTER_NAME] = (code, code, unary_union([big.difference(inner_geom)] + others))
            print("  %-5s %s + %s (%d parts)" % (code, CENTER_NAME, CENTER_INNER_NAME, len(parts)))
        elif code in CODES:
            areas[CODES[code]] = (code, code, parts[0])
            dropped = sum(p.area for p in parts[1:]) / 1e6
            print("  %-5s %s%s" % (code, CODES[code], "  (dropped %d extra parts, %.1f km2)" % (len(parts) - 1, dropped) if dropped else ""))
        else:
            print("  %-5s not in CODES: skipped" % code)
    missing = [n for n in list(CODES.values()) + [CENTER_NAME, CENTER_INNER_NAME] if n not in areas]
    if missing:
        print("Missing from the layer: " + ", ".join(missing))

    features = []
    for name, (code, key, geom) in areas.items():
        geojson, km2 = as_geojson(geom)
        features.append({"type": "Feature", "geometry": geojson,
                         "properties": {"key": key, "name": name, "code": code, "area_km2": km2}})
        print("  %-12s %8.2f km2" % (name, km2))
    os.makedirs(os.path.dirname(OUTPUT), exist_ok=True)
    with open(OUTPUT, "w", encoding="utf-8") as f:
        json.dump({"type": "FeatureCollection", "meta": {"source": os.path.basename(shp_path)}, "features": features},
                  f, ensure_ascii=False, separators=(",", ":"))
    print("Wrote %d areas to %s (%.0f KB)" % (len(features), OUTPUT, os.path.getsize(OUTPUT) / 1024))


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].lower().endswith(".shp"):
        sys.exit('Usage: python tools/build_otzar_areas.py "path/to/zilum_areas.shp"')
    main(sys.argv[1])
