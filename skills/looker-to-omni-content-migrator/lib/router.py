"""Deterministic target-mode classification and folder-hierarchy mirroring.

Routes Looker content to:
  - ``dashboard``: native Omni v2 Dashboard (default for dashboards without cross-explore merges)
  - ``app``: strictly topic-backed Omni App (when cross-explore merged tiles or explicit app override apply)
  - ``look_workbook``: single-tile Omni v2 Dashboard/Workbook for standalone Looks

Mirrors Looker folder paths beneath an optional root folder (e.g. ``migration`` for
testing/UAT, or ``""`` in production to mirror Looker's folders directly at Omni root),
stripping Looker's top-level container folder (default: ``Shared``).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any


DEFAULT_STRIP_ROOTS = ("Shared", "All Folders")


@dataclass(frozen=True)
class RoutingDecision:
    source_type: str
    source_id: str
    title: str
    target_mode: str
    reasons: list[str] = field(default_factory=list)
    target_folder_path: list[str] = field(default_factory=list)
    canonical_url_prefix: str = "/dashboards"
    merged_tile_count: int = 0
    workbook_custom_field_count: int = 0
    downstream_dashboards: list[dict[str, Any]] = field(default_factory=list)


def mirror_folder_path(
    source_folder_path: list[str],
    *,
    root_folder: str = "migration",
    strip_roots: tuple[str, ...] = DEFAULT_STRIP_ROOTS,
) -> list[str]:
    """Build the target Omni folder path, optionally rooted under ``root_folder``.

    Strips leading Looker system roots (such as ``Shared``), drops empty segments,
    and avoids duplicating ``root_folder`` if already present.
    """
    cleaned = [seg.strip() for seg in source_folder_path if seg and seg.strip()]
    strip_lower = {s.lower() for s in strip_roots}
    while cleaned and cleaned[0].lower() in strip_lower:
        cleaned = cleaned[1:]
    root_clean = root_folder.strip()
    if not root_clean:
        return cleaned
    if cleaned and cleaned[0].lower() == root_clean.lower():
        return cleaned
    return [root_clean] + cleaned


def count_merged_tiles(ir: dict[str, Any]) -> int:
    tiles = ir.get("tiles") or []
    return sum(1 for t in tiles if t.get("merge_result_id") or t.get("merge"))


def count_custom_measures_and_dims(ir: dict[str, Any]) -> int:
    """Count active Looker dynamic custom measures and dimensions across tiles."""
    seen: set[tuple[str, str]] = set()
    queries: list[dict[str, Any]] = []
    if ir.get("source_type") == "looker_look" and ir.get("query"):
        queries.append(ir["query"])
    for tile in ir.get("tiles") or []:
        if tile.get("query"):
            queries.append(tile["query"])
        merge = tile.get("merge") or {}
        for src in merge.get("sources") or []:
            if src.get("query"):
                queries.append(src["query"])

    for q in queries:
        raw_df = q.get("dynamic_fields")
        if not raw_df:
            continue
        try:
            items = json.loads(raw_df) if isinstance(raw_df, str) else raw_df
        except (TypeError, ValueError):
            continue
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict) or item.get("is_disabled"):
                continue
            cat = item.get("category")
            if cat in ("measure", "dimension") or (not cat and (item.get("measure") or item.get("dimension"))):
                kind = str(cat or ("measure" if item.get("measure") else "dimension"))
                name = str(item.get("measure") or item.get("dimension") or item.get("label") or "")
                if name:
                    seen.add((kind, name))
    return len(seen)


def canonical_url(base_url: str, target_mode: str, identifier: str) -> str:
    """Return the canonical Omni browser URL for a document.

    Omni Apps serve at ``/apps/<identifier>``; native dashboards and Look workbooks
    serve at ``/dashboards/<identifier>``.
    """
    prefix = "/apps" if target_mode == "app" else "/dashboards"
    return f"{base_url.rstrip('/')}{prefix}/{identifier}"


def route_content(
    ir: dict[str, Any],
    *,
    root_folder: str = "migration",
    force_mode: str | None = None,
    strip_roots: tuple[str, ...] = DEFAULT_STRIP_ROOTS,
) -> RoutingDecision:
    """Classify a Looker Dashboard or Look IR into its target Omni representation."""
    source_type = str(ir.get("source_type") or "looker_api_dashboard")
    source_id = str(ir.get("source_id") or "")
    title = str(ir.get("title") or f"Untitled {source_id}")
    source_folders = list(ir.get("source_folder_path") or [])
    target_folders = mirror_folder_path(
        source_folders,
        root_folder=root_folder,
        strip_roots=strip_roots,
    )

    merged_count = count_merged_tiles(ir)
    custom_count = count_custom_measures_and_dims(ir)
    downstream = list(ir.get("downstream_dashboards") or [])

    reasons: list[str] = []
    if force_mode in ("dashboard", "app", "look_workbook"):
        mode = force_mode
        reasons.append(f"Explicit target_mode override: {force_mode}")
    elif source_type == "looker_look":
        mode = "look_workbook"
        reasons.append("Standalone Looker Look maps to single-tile Omni v2 Dashboard/Workbook")
        if downstream:
            reasons.append(
                f"Referenced by {len(downstream)} downstream dashboard(s); document decoupling note required"
            )
    elif merged_count > 0:
        mode = "app"
        reasons.append(
            f"Contains {merged_count} cross-explore merged tile(s); topic-backed Omni App preserves "
            "governed topic queries while performing client-side merges"
        )
    else:
        mode = "dashboard"
        reasons.append("All tiles map cleanly to native Omni v2 Dashboard tiles over governed topics")

    if custom_count > 0:
        reasons.append(
            f"Contains {custom_count} active Looker custom measure/dimension definition(s); "
            "extend only the document's workbook model (never the shared semantic model)"
        )

    prefix = "/apps" if mode == "app" else "/dashboards"
    return RoutingDecision(
        source_type=source_type,
        source_id=source_id,
        title=title,
        target_mode=mode,
        reasons=reasons,
        target_folder_path=target_folders,
        canonical_url_prefix=prefix,
        merged_tile_count=merged_count,
        workbook_custom_field_count=custom_count,
        downstream_dashboards=downstream,
    )
