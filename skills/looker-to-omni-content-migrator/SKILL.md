---
name: looker-to-omni-content-migrator
description: "Migrate Looker dashboards and Looks to Omni as strictly topic-backed Omni v2 Dashboards or topic-backed Omni Apps, mirrored beneath a configurable root folder (default: migration), with locked Looker golden contracts, workbook-scoped custom fields, cell-by-cell parity verification, and headless side-by-side PNG renders. Use when the user asks to migrate Looker dashboards, Looks, or merged-query content into Omni."
---

# Looker to Omni Content Migrator (v1)

A Python library (`lib/`) plus capture/plan/folders/verify CLI (`scripts/migrate_content.py`) for migrating Looker Dashboards and standalone Looks into Omni using a three-phase Software Factory workflow:

1. **Phase A (Immutable Contract):** Capture read-only Looker IR, golden query results on a fixed closed date window, downstream Look dependencies, and a Looker PNG baseline, then lock the contract directory read-only (`0444`/`0555`).
2. **Phase B (Governed Build and Deterministic Verification):** Provision mirrored Omni folders rooted under `migration/` (default `scope: "restricted"`), deploy native Omni v2 Dashboards or topic-backed Omni Apps, extend only the document's workbook model for dashboard-scoped custom fields, and verify governance readback, Content Validator, cell-by-cell data parity, and headless Omni PNG renders.
3. **Phase C (Independent Review):** Run a read-only cross-family review against `reference/REVIEW_CHECKLIST.md` before promoting content out of restricted UAT folders.

## Hard Governance Invariants

- **Strictly topic-backed:** Every tile or Omni App tab must set `topicName`, `table` (the topic's base view name), `join_paths_from_topic_name` equal to `topicName`, and `userEditedSQL: ""`. Never fall back to raw SQL.
- **Never mutate the shared semantic model:** Dashboard-specific custom measures or dimensions (and numeric sort helpers for string dimensions) go into the document's **workbook model** via draft -> `yaml-get --mode combined` -> whole-file `yaml-create --mode combined` -> publish.
- **Never mutate Looker:** All Looker API calls are strictly read-only.
- **Mirrored folders (testing vs production):** Strip Looker's top-level container (`Shared`). During UAT/testing, pass `--root-folder migration --scope restricted` to isolate migrated items safely under `migration / <original path>`. For production cutover, pass `--root-folder ""` to mirror Looker's folder hierarchy directly at the Omni root.
- **Visual PNG inspection is mandatory:** Always render both Looker and Omni PNGs and inspect them side-by-side. Data parity alone does not catch axis sort order (such as string-sorted numbers), color ramps, overlapping labels, or truncated charts.

## Routing Rules

- **Native Omni v2 Dashboard (`dashboard`, `/dashboards/<id>`):** Default for all Looker dashboards whose tiles each sit on a single topic. Uses the Layer compiler (`behaviors.useLayerCompiler: true`) and explicit per-tile `controls.data.<id>.map` bindings.
- **Topic-Backed Omni App (`app`, `/apps/<id>`):** Used when a Looker dashboard contains cross-explore merged tiles (`merge_result_id`) or requires custom interactive layouts not available in native dashboards. Each underlying query remains a governed workbook tab; merges execute client-side over `window.omni.runQueries(omni.queries)`. Always set `Chart.defaults.animation = false` for clean headless PNG exports and fail if `PUT .../app` returns non-empty `warnings`.
- **Standalone Look (`look_workbook`, `/dashboards/<id>`):** Migrates as a single-tile Omni v2 Dashboard/Workbook. Always check Looker System Activity for downstream dashboards referencing `look.id` and record a decoupling note in the Omni document description.

## Workflow Instructions

Run all commands from the user's working project directory (never store client contracts or manifests inside this toolkit repo).

### 1. Capture Phase A Contracts

```bash
python3 <skill-dir>/scripts/migrate_content.py capture \
  --dashboard 101 \
  --window "2026/01/01 to 2026/01/08" \
  --root-folder migration \
  --output ./contracts/dash_101
```

For a standalone Look:

```bash
python3 <skill-dir>/scripts/migrate_content.py capture \
  --look 42 \
  --window "2026/01/01 to 2026/01/08" \
  --root-folder migration \
  --output ./contracts/look_42
```

### 2. Inspect Routing Plan and Provision Folders

```bash
python3 <skill-dir>/scripts/migrate_content.py plan --ir ./contracts/dash_101/ir.json
# UAT / testing (isolated under migration/ with restricted visibility):
python3 <skill-dir>/scripts/migrate_content.py folders --ir ./contracts/dash_101/ir.json --root-folder migration --scope restricted
# Production (mirrors Looker folder structure directly at Omni root):
python3 <skill-dir>/scripts/migrate_content.py folders --ir ./contracts/dash_101/ir.json --root-folder "" --scope organization
```

### 3. Build and Deploy (Using `lib/`)

Add `<skill-dir>` to `PYTHONPATH` when importing the builders in your migration script:

```bash
PYTHONPATH=<skill-dir> python3 my_build_script.py
```

- For native dashboards and Looks, use `lib.omni_v2_builder` (`build_topic_query`, `translate_looker_filter`, `build_safe_divide_calc`, `layer_line_vis`, `layer_stacked_cartesian_vis`, `scale_looker_layout`, `deploy_v2_dashboard` with optional `workbook_extensions`).
- For dashboards with cross-explore merges, use `lib.omni_app_builder` (`make_app_query_tab`, `render_app_html`, `deploy_omni_app`).
- For dashboard-specific custom fields, pass `workbook_extensions: list[WorkbookFieldSpec]` to `deploy_v2_dashboard` or `deploy_omni_app` (or call `lib.workbook_model.open_main_draft` + `apply_workbook_extensions`). Opening a draft fails on HTTP 409 by default so another editor's draft is never hijacked; pass `existing_draft_id` explicitly only when continuing your own draft.
- Record each deployed item in `manifest.json`:

```json
{
  "dash_101": {
    "omni_identifier": "abc12345",
    "omni_folder_id": "00000000-0000-0000-0000-000000000001",
    "target_mode": "dashboard",
    "golden_path": "./contracts/dash_101/golden.json",
    "parity_tiles": [
      {
        "omni_tile_name": "Daily Revenue",
        "looker_tile_id": "10",
        "kind": "flat",
        "x_looker": "orders.created_date",
        "x_omni": "orders.created[date]",
        "is_date_dim": true,
        "columns": [{"looker": "orders.revenue", "omni": "orders.revenue"}]
      }
    ]
  }
}
```

- Remember canonical browser URLs: `/dashboards/<id>` for dashboards/Looks, `/apps/<id>` for Omni Apps.

### 4. Verify Governance, Parity, and Renders

```bash
python3 <skill-dir>/scripts/migrate_content.py verify \
  --manifest ./manifest.json \
  --output ./verify \
  --model-id <SHARED_MODEL_UUID> \
  --root-folder migration \
  --window-start 2026-01-01 \
  --window-end 2026-01-08 \
  --require-parity
```

Then visually inspect each `verify/<item>_omni.png` side-by-side against `contracts/<item>/looker.png` and complete `reference/REVIEW_CHECKLIST.md`.

## Reference Docs

- `reference/ARCHITECTURE.md`: Three-phase architecture, API invariants, and Omni quirks handled by the library.
- `reference/REVIEW_CHECKLIST.md`: Independent review gate rubric.
