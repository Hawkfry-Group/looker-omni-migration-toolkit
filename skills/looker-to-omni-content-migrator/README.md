# Looker to Omni Content Migrator (v1)

A stdlib-first Python toolkit and agent skill for migrating Looker Dashboards and standalone Looks into Omni as strictly topic-backed **Omni v2 Dashboards** or **Omni Apps**, placed in a mirrored folder hierarchy rooted under `migration/` (configurable).

## What It Does

- **Phase A (`capture`):** Extracts Looker Dashboard/Look IR, resolves merged queries, executes every tile query on a fixed closed date window, checks Looker System Activity for downstream dashboards referencing standalone Looks, downloads Looker PNG baselines, and locks the contract directory read-only (`0444`/`0555`).
- **Routing (`plan`):** Deterministically routes standard dashboards to native Omni v2 Dashboards (`/dashboards/<id>`), dashboards with cross-explore merged tiles to strictly topic-backed Omni Apps (`/apps/<id>`), and standalone Looks to single-tile Omni v2 Dashboards/Workbooks (`/dashboards/<id>`).
- **Folder Mirroring (`folders`):** Idempotently provisions Looker's folder tree (stripping Looker's `Shared` root). Use `--root-folder migration --scope restricted` during testing and UAT to isolate test runs, or `--root-folder ""` for production cutover so folders mirror Looker directly at the Omni root.
- **Governed Build (`lib/`):**
  - `omni_v2_builder.py`: enforces all 12 required v2 tile query fields, typed Omni filter objects, Layer-compiled chart specs, 24-column grid scaling, explicit per-tile filter maps, and zero raw SQL (`userEditedSQL: ""`).
  - `workbook_model.py`: extends only the document's draft workbook model via `mode: "combined"` whole-file writes, refusing writes if the target model ID equals the shared semantic model ID.
  - `omni_app_builder.py`: builds governed workbook query tabs plus self-contained Chart.js App HTML (`Chart.defaults.animation = false`, `window.omni` SDK lifecycle, client-side cross-explore merges, theme synchronization, Explore/Workbook buttons) and refuses publication when `PUT .../app` returns non-empty CSP/policy warnings.
- **Phase B Verification (`verify` + `lib/verifier.py`):** Verifies topic-backed governance readback, runs Omni Content Validator scoped to `/<root_folder>`, executes published tile queries with automatic HTTP 429 backoff, parses both unpivoted label-keyed rows and Omni's 2-row pivoted JSON format for cell-by-cell parity, and downloads headless Omni PNG renders for side-by-side visual comparison.

## Requirements

- Python 3.9+ (runtime uses Python standard library only; no third-party packages required).
- `pytest` for running the unit test suite.
- Environment variables for live runs (never commit credentials):
  - Looker (read-only): `LOOKERSDK_BASE_URL`, `LOOKERSDK_CLIENT_ID`, `LOOKERSDK_CLIENT_SECRET`
  - Omni: `OMNI_BASE_URL`, `OMNI_API_KEY` (or `OMNI_API_TOKEN`)

## Running Tests

```bash
pytest skills/looker-to-omni-content-migrator/tests -v
```

All tests use synthetic e-commerce fixtures (`orders`, `users`, `sessions`, `funnel_steps`) and make zero network calls.

## Known v1 Scope and Boundaries

- Requires target Omni topics to already exist on the shared semantic model (migrate views and explores first with `looker-to-omni-migrator`).
- Complex Looker table calculations beyond `SAFE_DIVIDE` ratios and complex custom HTML/Liquid visualizations require review or explicit mapping in the build script.
- Visual side-by-side PNG inspection remains a mandatory human or agent review step alongside automated numeric parity.
