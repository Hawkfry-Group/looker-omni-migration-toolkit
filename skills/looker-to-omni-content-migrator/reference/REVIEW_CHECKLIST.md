# Phase C Independent Content Review Checklist

Run this review with an independent read-only reviewer (ideally a different model family from the builder) before promoting migrated content out of restricted `migration/` folders.

## 1. Semantic Governance
- [ ] Every tile/tab has a non-empty `topicName` matching `query.join_paths_from_topic_name`.
- [ ] Every tile/tab has `userEditedSQL == ""` and `isSql == False`.
- [ ] Zero edits were made to the shared semantic model; any custom fields live exclusively in the document's workbook model.
- [ ] Omni Content Validator reports zero query, filter, or document issues under `/<root_folder>`.

## 2. Folder Structure and Isolation
- [ ] Looker's `Shared` root is stripped and the folder hierarchy matches Looker (prefixed under `migration/` with `scope: "restricted"` during UAT/testing, or mirrored directly at the Omni root via `--root-folder ""` for production cutover).
- [ ] Standalone Looks include a description note listing any downstream Looker dashboards that reference `look.id`.

## 3. Data Parity
- [ ] Phase A Looker golden contracts were captured on a fixed closed date window and locked read-only prior to verification.
- [ ] Every non-merged tile matches Looker cell-by-cell within tolerance (`1e-5` relative/absolute), with any intentional semantic differences explicitly documented as `KNOWN_DECISION`.
- [ ] Every dashboard filter control (including cross-topic remapped controls) was tested across a non-default filter value.
- [ ] Every cross-explore merged chart in an Omni App matches Looker's merged formula cell-by-cell.

## 4. Visual Side-by-Side Audit (Mandatory)
- [ ] Looker PNG (`looker.png`) and Omni headless PNG (`*_omni.png`) were both generated and inspected side-by-side.
- [ ] X-axis ordering matches (watch for numeric strings sorting lexicographically `1, 10, 11...` in Omni).
- [ ] Chart types, stacking modes (absolute vs 100% stacked), legends, subtitles, and series colors are legible and free of overlapping labels.
- [ ] For Omni Apps: `PUT .../app` returned zero `warnings`, `Chart.defaults.animation = false` is set, canonical `/apps/<id>` URL loads cleanly, and `onData` callbacks never trigger `setFilter` or `runQueries`.

## Verdict
Record either `CLEAN` or `NEEDS_FIX` with file/tile references for every finding. Fix blockers in at most one bounded pass and re-verify before UAT handoff.
