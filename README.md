# Simplex projects map

A web map of the projects on the monday **Projects Main Board** and its **Archive** board
(list in `BOARDS` at the top of `sync.py`), plus the fixed "אוצר" areas with their latest flight rounds. Each project is drawn
from its AOI boundary and shows its Project General Status, products, the date it
entered as an order and the date it was submitted.

- `sync.py` reads the board, applies the rules below, extracts the boundary polygons
  and writes `site/data/projects.geojson`. It never changes anything on monday.
- `site/index.html` is the map. It reloads the data every 5 minutes while open.
  Its libraries (`site/vendor/`) and the Simplex brand files (`site/simplex-brand/`) are served with the
  page, so only map tiles come from outside (tile.openstreetmap.org, server.arcgisonline.com).
- Project card: products, resolution per ordered product, flight dates (from the flights linked in the
  "Flights" column), order and submission dates, area.

## Simplex brand

The page follows the simplex-brand skill. `site/simplex-brand/` is generated from a simplex-brand
checkout; when the brand changes, run (needs `pip install fonttools brotli`):

```
python tools/update_brand.py
```

Set `BRAND_DIR` at the top of the script (or the `SIMPLEX_BRAND_DIR` environment variable) to the
checkout folder first.
  Filters: order year, status and products (each a checklist with live counts) plus name search.
  Area check: draw a shape on the map or load a file (zipped shapefile, SHP with its PRJ,
  KML, KMZ, GeoJSON; drag and drop works) to list the projects that overlap it, with the
  share of the shape each one covers. The file is read in the browser and is not uploaded anywhere.
- `.github/workflows/sync.yml` runs the sync and publishes `site/` on every push to `main` and on "Run workflow" (see "Online").

## Which projects appear

A project is shown when all of these hold (all configurable at the top of `sync.py`):

1. *New or Exist* is not "Of The Shelf", and the name does not contain "מהמדף".
2. *Project General Status* is not "Flight Pipeline" or "Pending Order".
3. It has an AOI file, and that file holds at least one **polygon** layer
   (zipped or loose shapefile, KML, KMZ, GeoJSON). Lines, points, DWG and RAR are ignored.
   Files named like `TZENZURA` are skipped.
4. It is not a `(copy)` of an item that exists on the board. A copy whose original
   no longer exists is shown once, under the clean name
   (`KEEP_COPY_IF_NO_ORIGINAL = False` drops those too).
5. Two items with the same name and the same order date: only the older one is shown.

Dates: "entered as order" is `תאריך כניסת ההזמנה`, falling back to `Order Date`.
"Submitted" is `תאריך הגשת ההזמנה`, falling back to `DP Delivery Date`.

## "אוצר" (Otzar) areas

The map also shows the fixed Otzar areas, in their own colour (status "אוצר", dashed outline),
with the latest flight rounds of each area. Clicking an area opens its last 12 rounds (newest first).

- **Areas:** `otzar/otzar_areas.geojson`, built from the zilum layer (`Zilum_Code`) by
  `python tools/build_otzar_areas.py "path/to/zilum_areas_with_code_new_v7.shp"`. Run it again when
  the layer changes. Code 1 is split into "מרכז" and "מרכז מורחב"; other codes keep only their main part;
  10K / 10K2 are left out (old areas). "ואדי ערה" has no polygon, so its rounds are not shown.
- **Rounds:** read from the Otzar Google Sheet, tab "טבלת ניהול אוצר- חדשה" (`OTZAR_SHEET_ID` /
  `OTZAR_SHEET_GID` in `sync.py`). A row becomes a round when:
  1. it was photographed on or after 2025-01-01 (`OTZAR_FROM`), and
  2. its **SHP + PDF + EXCEL** cell holds a date (an empty cell, "-" or "/" = not delivered yet).

  A row whose text holds "חלקי", "השלמה" or "לא צולם במלואו" (in any column) is shown with the note
  "צולם חלקית נא לוודא כיסוי". To mark a round as partial, write "חלקי" in its notes.
- **Area names:** the sheet's area column is matched to the area names after removing quotes,
  "(...)", "השלמה" and "ערים"; "A + B" counts for both areas. Other names go in `OTZAR_ALIASES`.
  `reports/otzar_report.csv` lists every row since 2025 and what happened to it; a name the script
  does not know is also printed in the sync log.
- **Access (read-only):** a Google service account with the `spreadsheets.readonly` scope, shared on the
  sheet as **Viewer**. Without its key the sync runs as before and leaves the Otzar areas out. When the
  key is set but the sheet cannot be read, the sync stops, so the map online keeps its last data.

Set up the service account once:

1. Google Cloud console > a project > APIs & Services > enable **Google Sheets API**.
2. IAM & Admin > Service accounts > Create (no roles needed) > Keys > Add key > JSON. Keep the file private.
3. Share the Otzar sheet with the account's e-mail (`...@....iam.gserviceaccount.com`) as **Viewer**.
4. GitHub: Settings > Secrets and variables > Actions > New repository secret
   `GOOGLE_SERVICE_ACCOUNT_JSON` = the whole content of the JSON file.
5. On your computer: save the same file as `google_service_account.json` next to `sync.py`
   (it is in `.gitignore`), or set the `GOOGLE_SERVICE_ACCOUNT_JSON` environment variable.

## Run it on your computer

```
pip install -r requirements.txt
```

Put a monday API token in `monday_token.txt` next to `sync.py` (or in the
`MONDAY_TOKEN` environment variable), and the Otzar service account key in
`google_service_account.json` (optional, see above), then:

```
python sync.py
```

`DRY_RUN` is on by default: it reads the board and prints how many projects pass or
are dropped by each rule, without downloading or writing anything. Set
`DRY_RUN = False` (or `DRY_RUN=0`) for the full sync. The first full run downloads
every AOI (a few minutes); later runs only download new ones.

After a full run:

- `reports/sync_report.csv` lists every board item and why it is shown or dropped.
- `reports/otzar_report.csv` lists every Otzar sheet row since 2025 and whether it is shown.
- `python -m http.server 8000 --directory site` serves the map at http://localhost:8000

Tests: `python tests/test_sync.py`

## Online

**Address:** https://projects-map.simplex3d.com (sign in with your `@simplex3d.com` Google account).

`site/` is served from the company AWS (S3 + CloudFront, Reals account) behind Google sign-in that lets in
only `@simplex3d.com` accounts. The server checks every file, `data/projects.geojson` included. A sign-in
lasts 7 days; when it ends while the map is open, the page reloads to sign in again (no click when you are
still signed in to Google). The infrastructure is the `Internal-Sites` Terraform root in
`simplex-mapping/NextDimInfra`.

`.github/workflows/sync.yml`:

- **Pull requests:** runs the tests.
- **Every push to `main`, and "Run workflow"** (Actions > Sync projects map): restores the AOI cache
  from S3, runs the full sync, saves the cache back, uploads `site/`, refreshes CloudFront and checks that
  the address still asks for sign-in. There is no schedule: to show new monday or Otzar data, run the workflow.
- Signs in to AWS without stored keys (GitHub OIDC). Secrets: `MONDAY_TOKEN`, `GOOGLE_SERVICE_ACCOUNT_JSON`,
  `AWS_ROLE_ARN`, `S3_BUCKET`, `CF_DISTRIBUTION_ID` (the last three: Terraform output `github_secrets`).
  Repository variables (Terraform output `github_variables`): `AWS_REGION`, `SITE_URL`.

The AOI cache lives in the bucket (`cache/aoi_cache.json`, never served), not in git. If it is ever lost,
the next run downloads every AOI again (a few minutes).

## Locality search

"יישוב" in the area check picks a locality and uses its boundary as the area, so projects are found by where
they are, not by name. The boundaries come from the Interior Ministry local committees layer
(`Vaadim_Mekomiyim`): the committees of the regional councils (name in `Vaad_Heb`, council in `Muni_Heb`), every
other authority whole (name in `Muni_Heb`), and each regional council as a whole. "שטח כללי" and "ללא שיפוט"
areas are not offered by themselves.

The layer is kept private, in the bucket, not in git. When the layer changes:

    python tools/build_localities.py "path/to/Vaadim_Mekomiyim_v3.shp"
    aws s3 cp site/data/localities.geojson "s3://$BUCKET/localities/localities.geojson" --content-type application/json

then "Run workflow": every deploy copies `localities/localities.geojson` into `site/data/`. The page loads it
(about 4.6 MB, 1.2 MB compressed) only when "יישוב" is opened.
