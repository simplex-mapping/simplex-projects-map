"""
Builds localities.geojson (the boundaries behind "search by locality" on the map) from the
Interior Ministry local committees layer (Vaadim_Mekomiyim):

    python tools/build_localities.py "D:/path/Vaadim_Mekomiyim_v3.shp"

The file is kept private: it is NOT committed (the repo is public). Upload it to the bucket, from where
every deploy copies it into site/data/ (see README "Locality search"):

    aws s3 cp site/data/localities.geojson "s3://$BUCKET/localities/localities.geojson" --content-type application/json

How the layer is read:
- Regional councils (Sug_Muni "מועצה אזורית") are split into local committees: the committee is in Vaad_Heb,
  the council in Muni_Heb. Each committee becomes one feature (kind "committee"), its parts merged.
- Every other authority (city, local council, industrial council) has an empty Vaad_Heb: its name is Muni_Heb
  and it becomes one feature (kind "authority").
- "שטח כללי" pieces of a regional council are merged into one feature per council (kind "general"). They are
  not searchable by themselves; the page uses them only when a whole regional council is chosen.
- "ללא שיפוט" areas are left out.
Boundaries are simplified together (shared borders stay shared) at SIMPLIFY_TOLERANCE_M. Needs shapely >= 2.1.
"""
import json
import os
import sys
from collections import defaultdict

import numpy as np
import shapefile  # pip install pyshp
import shapely
from pyproj import CRS, Geod, Transformer
from shapely.geometry import MultiPolygon, Polygon, mapping, shape
from shapely.ops import unary_union
from shapely.validation import make_valid

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT = os.path.join(BASE_DIR, "site", "data", "localities.geojson")

REGIONAL = "מועצה אזורית"
NO_JURISDICTION = "ללא שיפוט"
GENERAL = "שטח כללי"
SIMPLIFY_TOLERANCE_M = 10
DECIMALS = 5   # about 1 m
ITM = CRS.from_epsg(2039)
GEOD = Geod(ellps="WGS84")


def polygons(geom):
    if geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    return [p for g in getattr(geom, "geoms", []) for p in polygons(g)]


def as_multi(geom):
    polys = polygons(geom)
    return polys[0] if len(polys) == 1 else MultiPolygon(polys)


def text(value):
    return str(value or "").strip()


def read(shp_path):
    """{(code, name): dict(props, parts)} for every unit in the layer, in reading order."""
    reader = shapefile.Reader(shp_path, encoding="utf-8")
    fields = [f[0] for f in reader.fields[1:]]
    units = {}
    for rec, shp in zip(reader.iterRecords(), reader.iterShapes()):
        r = dict(zip(fields, rec))
        muni, kind_of_muni, code = text(r["Muni_Heb"]), text(r["Sug_Muni"]), text(r["CR_PNIM"])
        vaad = text(r["Vaad_Heb"])
        if not muni or kind_of_muni == NO_JURISDICTION:
            continue
        if kind_of_muni == REGIONAL:
            if not vaad or vaad.startswith(GENERAL):
                key, props = (code, GENERAL), {"kind": "general", "name": muni + " - " + GENERAL, "council": muni,
                                               "en": text(r["Muni_Eng"])}
            else:
                key, props = (code, vaad), {"kind": "committee", "name": vaad, "council": muni,
                                            "en": text(r["Vaad_Eng"]), "committee_code": text(r["CV_PNIM"]).lstrip("0")}
        else:
            key, props = (code, muni), {"kind": "authority", "name": muni, "en": text(r["Muni_Eng"])}
        props.update({"code": code, "type": kind_of_muni})
        unit = units.setdefault(key, {"props": props, "parts": []})
        unit["parts"].extend(polygons(make_valid(shape(shp.__geo_interface__))))
    return units


def main(shp_path):
    prj = open(shp_path[:-4] + ".prj", encoding="utf-8", errors="replace").read()
    if "Israel" not in prj:
        sys.exit("Expected the layer in the Israeli TM Grid (got: %s)" % prj[:80])
    units = list(read(shp_path).values())
    merged = [as_multi(unary_union(u["parts"])) for u in units]
    simplified = shapely.coverage_simplify(np.array(merged, dtype=object), SIMPLIFY_TOLERANCE_M)

    tr = Transformer.from_crs(ITM, CRS.from_epsg(4326), always_xy=True)
    features, counts = [], defaultdict(int)
    for unit, geom in zip(units, simplified):
        geom = as_multi(make_valid(geom))
        if geom.is_empty:
            print("  empty after simplifying: %s" % unit["props"]["name"])
            continue
        wgs = shapely.transform(geom, lambda c: np.column_stack(tr.transform(c[:, 0], c[:, 1])))
        props = dict(unit["props"], area_km2=round(abs(GEOD.geometry_area_perimeter(wgs)[0]) / 1e6, 2))
        props = {k: v for k, v in props.items() if v != ""}
        features.append({"type": "Feature", "properties": props,
                         "geometry": json.loads(json.dumps(mapping(wgs)), parse_float=lambda v: round(float(v), DECIMALS))})
        counts[props["kind"]] += 1

    os.makedirs(os.path.dirname(OUTPUT), exist_ok=True)
    with open(OUTPUT, "w", encoding="utf-8") as f:
        json.dump({"type": "FeatureCollection",
                   "meta": {"source": os.path.basename(shp_path), "simplify_m": SIMPLIFY_TOLERANCE_M},
                   "features": features}, f, ensure_ascii=False, separators=(",", ":"))
    print("  " + ", ".join("%s: %d" % kv for kv in sorted(counts.items())))
    print("Wrote %d features to %s (%.1f MB)" % (len(features), OUTPUT, os.path.getsize(OUTPUT) / 1e6))


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].lower().endswith(".shp"):
        sys.exit('Usage: python tools/build_localities.py "path/to/Vaadim_Mekomiyim_v3.shp"')
    main(sys.argv[1])
