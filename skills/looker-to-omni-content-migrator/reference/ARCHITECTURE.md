# Content Migrator v1 Architecture

## Three-Phase Software Factory Flow

```mermaid
flowchart LR
    A["Phase A: Capture<br/>Looker IR + Golden Rows + PNG<br/>(locked read-only)"] --> B["Phase B: Build & Verify<br/>Mirrored Folders + v2 Dashboard / App<br/>Parity + Content Validator + Omni PNG"]
    B --> C["Phase C: Independent Review<br/>Cross-family checklist + visual audit<br/>before UAT sign-off"]
```

## Key Omni API Invariants Encoded in v1

1. **Canonical URL routing:** Native Omni v2 Dashboards and Look Workbooks serve at `/dashboards/<identifier>`, whereas Omni Apps serve at `/apps/<identifier>`. Opening an App at `/dashboards/<identifier>` returns HTTP 400 (`document has no dashboard`).
2. **Required 12-field tile query envelope:** Every tile in `queryPresentations.data` must include `table`, `fields`, `limit`, `join_paths_from_topic_name`, `sorts`, `filters`, `calculations`, `column_totals`, `row_totals`, `fill_fields`, `pivots`, and `userEditedSQL`. Tile queries must omit `modelId` and `model_extension_id`, which are anchored server-side to the document's workbook model.
3. **Typed filter objects:** Bare filter strings are rejected by Omni v2. Date ranges use `{"type": "date", "kind": "BETWEEN", "left_side": "...", "right_side": "..."}` (start-inclusive, end-exclusive). Numeric ranges use `{"type": "number", "kind": "BETWEEN", "values": [low, high]}` (inclusive at both ends).
4. **Calendar date pinning safety:** Parity date overrides inspect field names and filter types so numeric offset fields (such as `days_since_acquisition_date`) are never overwritten by calendar date windows.
5. **Workbook-model isolation:** Dashboard-scoped custom measures and dimensions are written via `POST /api/v1/models/{draftWorkbookModelId}/yaml` using `mode: "combined"` after reading the full combined file via `GET .../yaml?mode=combined`. Writing a partial file in combined mode marks omitted shared fields as `ignored: true`. `workbookModelId` rotates on every draft-to-publish cycle and must always be read fresh.
6. **Omni Apps headless rendering and CSP:** Setting `Chart.defaults.animation = false` ensures headless PNG captures (`POST /api/v1/apps/{id}/download`) paint complete marks instead of mid-animation frames. `PUT .../app` returns HTTP 200 even when external CDN hosts violate org CSP, reporting them in `warnings`; the builder fails fast when `warnings` is non-empty.
7. **Omni `resultType: "json"` response shapes:**
   - Unpivoted queries return label-keyed objects matching `query.fields` in positional order, with dates formatted such as `"Dec 10, 2026"`.
   - Pivoted queries return a 2-row header structure where row `0` maps `{<pivot_label>: <row_dim_label>, <pivot_value>: <measure_label>}` and rows `1..N` contain data cells.
8. **String-typed numeric dimensions:** Looker's auto-scaled x-axis parses numeric strings as numbers, whereas Omni sorts `STRING` dimensions lexicographically (`"1", "10", "11", ..., "2"`). When visual inspection catches this, adding a workbook-scoped integer-cast dimension fixes axis order without modifying the shared semantic model.
9. **Rate limiting:** Shared Omni workspaces enforce API rate limits (commonly ~60 req/min). All API clients pace requests and back off cleanly on HTTP 429.
10. **Content Validator folder scoping:** `GET /api/v1/models/{modelId}/content-validator` expects `folder_paths` as a JSON-encoded array with leading slashes (for example `["/migration"]`).
