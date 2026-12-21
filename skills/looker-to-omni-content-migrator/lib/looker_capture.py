"""Phase A: Deterministic read-only Looker golden contract capture.

Extracts Looker Dashboard or Look Intermediate Representation (IR), runs every
tile's query (and every merged query's source queries) against a fixed closed
date window, captures downstream Look dependencies, downloads a Looker PNG
baseline, and locks the contract directory read-only (0555/0444) so build and
verification phases treat it as an immutable oracle.
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
import urllib.parse
from pathlib import Path
from typing import Any

from lib.http_client import LookerClient
from lib.router import mirror_folder_path


# Matches calendar date filters (e.g. view.activity_date, view.created_date) while
# explicitly excluding integer offset/age fields like days_since_acquisition_date.
CALENDAR_DATE_FILTER_RE = re.compile(r"\.(activity|acquisition|created|event|order|session|updated|report|snapshot)?_?date$", re.I)
NON_CALENDAR_DATE_TOKENS = ("days_since_", "weeks_since_", "months_since_", "years_since_", "diff_")


def is_calendar_date_filter(field_name: str) -> bool:
    """Return True when ``field_name`` is a calendar date filter safe to pin to a parity window."""
    low = field_name.lower()
    if any(tok in low for tok in NON_CALENDAR_DATE_TOKENS):
        return False
    return bool(CALENDAR_DATE_FILTER_RE.search(low))


def apply_parity_window(
    filters: dict[str, Any] | None,
    *,
    dashboard_defaults: dict[str, Any] | None = None,
    listen: list[dict[str, Any]] | None = None,
    looker_window: str = "2026/01/01 to 2026/01/08",
) -> dict[str, Any]:
    """Apply dashboard default filters (via ``listen``) first, then pin calendar date filters."""
    merged = dict(filters or {})
    if dashboard_defaults and listen:
        for binding in listen:
            fname = binding.get("dashboard_filter_name")
            target_field = binding.get("field")
            if fname in dashboard_defaults and target_field:
                val = dashboard_defaults[fname]
                if val is not None and str(val).strip() != "":
                    merged[target_field] = val
    for k in list(merged.keys()):
        if is_calendar_date_filter(k):
            merged[k] = looker_window
    return merged


def resolve_folder_chain(client: LookerClient, folder_id: str | None) -> list[str]:
    """Walk Looker parent folders from leaf to root and return the full path segments."""
    chain: list[str] = []
    cur = folder_id
    seen: set[str] = set()
    while cur and cur not in seen:
        seen.add(cur)
        folder = client.json("GET", f"/folders/{cur}")
        name = str(folder.get("name") or "").strip()
        if name:
            chain.append(name)
        cur = folder.get("parent_id")
    chain.reverse()
    return chain


def run_looker_inline_query(client: LookerClient, query_obj: dict[str, Any], filters_override: dict[str, Any]) -> dict[str, Any]:
    """Execute a Looker inline query using ``json_detail``-compatible raw JSON rows."""
    body: dict[str, Any] = {
        "model": query_obj["model"],
        "view": query_obj["view"],
        "fields": query_obj.get("fields") or [],
        "pivots": query_obj.get("pivots") or [],
        "filters": filters_override,
        "sorts": query_obj.get("sorts") or [],
        "limit": str(query_obj.get("limit") or "500"),
    }
    if query_obj.get("column_limit"):
        body["column_limit"] = str(query_obj["column_limit"])
    if query_obj.get("dynamic_fields"):
        body["dynamic_fields"] = query_obj["dynamic_fields"]
    if query_obj.get("filter_expression"):
        body["filter_expression"] = query_obj["filter_expression"]
    if query_obj.get("fill_fields"):
        body["fill_fields"] = query_obj["fill_fields"]
    if query_obj.get("total") is not None:
        body["total"] = query_obj["total"]
    if query_obj.get("row_total") is not None:
        body["row_total"] = query_obj["row_total"]

    rows = client.json("POST", "/queries/run/json", body=body)
    return {
        "row_count": len(rows) if isinstance(rows, list) else 0,
        "filters_used": filters_override,
        "rows": rows if isinstance(rows, list) else [],
    }


def render_looker_png(client: LookerClient, kind: str, source_id: str, out_path: Path, width: int = 1600, height: int = 900) -> bool:
    """Render a Looker dashboard or Look to PNG via Looker's Render Tasks API."""
    if kind == "dashboard":
        task = client.json("POST", f"/render_tasks/dashboards/{source_id}/png?width={width}&height={height}", body={})
    elif kind == "look":
        task = client.json("POST", f"/render_tasks/looks/{source_id}/png?width={width}&height={height}", body={})
    else:
        raise ValueError(f"Unsupported render kind: {kind}")

    tid = task["id"]
    for _ in range(60):
        time.sleep(2.0)
        st = client.json("GET", f"/render_tasks/{tid}")
        status = st.get("status")
        if status == "success":
            code, raw = client.request("GET", f"/render_tasks/{tid}/results", binary=True)
            if code == 200 and isinstance(raw, bytes):
                out_path.write_bytes(raw)
                return True
            return False
        if status in ("failure", "error"):
            return False
    return False


def find_downstream_dashboards_for_look(client: LookerClient, look_id: str) -> list[dict[str, Any]]:
    """Query Looker System Activity (read-only) to find dashboards referencing ``look_id``."""
    try:
        body = {
            "model": "system__activity",
            "view": "dashboard",
            "fields": ["dashboard.id", "dashboard.title", "dashboard_element.id", "look.id"],
            "filters": {"look.id": str(look_id)},
            "limit": "100",
        }
        rows = client.json("POST", "/queries/run/json", body=body)
        return rows if isinstance(rows, list) else []
    except RuntimeError:
        return []


def lock_contract_readonly(contract_dir: Path) -> None:
    """Lock captured Phase A contract artifacts read-only (0444 files, 0555 dirs)."""
    for root, dirs, files in os.walk(contract_dir, topdown=False):
        for fname in files:
            os.chmod(Path(root) / fname, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        for dname in dirs:
            os.chmod(Path(root) / dname, stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
    os.chmod(contract_dir, stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)


def capture_dashboard_contract(
    client: LookerClient,
    dashboard_id: str,
    out_dir: Path,
    *,
    looker_window: str,
    root_folder: str = "migration",
    capture_png: bool = True,
    lock_readonly: bool = True,
) -> dict[str, Any]:
    """Capture a Looker dashboard's full IR, golden query outputs, and optional PNG."""
    out_dir.mkdir(parents=True, exist_ok=True)
    dash = client.json("GET", f"/dashboards/{urllib.parse.quote(str(dashboard_id))}")
    folder_id = (dash.get("folder") or {}).get("id") or dash.get("folder_id")
    src_folders = resolve_folder_chain(client, str(folder_id) if folder_id else None)
    tgt_folders = mirror_folder_path(src_folders, root_folder=root_folder)

    dash_filters = dash.get("dashboard_filters") or []
    dash_defaults = {f["name"]: f.get("default_value") for f in dash_filters if f.get("name")}

    layout_components: list[dict[str, Any]] = []
    for lay in dash.get("dashboard_layouts") or []:
        if lay.get("active"):
            layout_components = lay.get("dashboard_layout_components") or []
            break
    if not layout_components and (dash.get("dashboard_layouts") or []):
        layout_components = dash["dashboard_layouts"][0].get("dashboard_layout_components") or []

    tiles_ir: list[dict[str, Any]] = []
    golden_tiles: dict[str, Any] = {}

    for elem in dash.get("dashboard_elements") or []:
        eid = str(elem["id"])
        listen = (elem.get("result_maker") or {}).get("filterables") or []
        flat_listen: list[dict[str, Any]] = []
        for fbl in listen:
            for item in fbl.get("listen") or []:
                flat_listen.append(item)

        merge_id = elem.get("merge_result_id")
        tile_rec: dict[str, Any] = {
            "id": eid,
            "title": elem.get("title"),
            "type": elem.get("type"),
            "title_hidden": elem.get("title_hidden"),
            "note_text": elem.get("note_text"),
            "body_text": elem.get("body_text"),
            "subtitle_text": elem.get("subtitle_text"),
            "look_id": elem.get("look_id"),
            "merge_result_id": merge_id,
            "query": elem.get("query"),
            "listen": flat_listen,
        }

        if merge_id:
            merge_obj = client.json("GET", f"/merge_queries/{merge_id}")
            sources_ir: list[dict[str, Any]] = []
            sources_golden: list[dict[str, Any]] = []
            for src in merge_obj.get("source_queries") or []:
                sq = client.json("GET", f"/queries/{src['query_id']}")
                eff_filters = apply_parity_window(
                    sq.get("filters"),
                    dashboard_defaults=dash_defaults,
                    listen=flat_listen,
                    looker_window=looker_window,
                )
                sources_ir.append({"name": src.get("name"), "merge_fields": src.get("merge_fields"), "query": sq})
                sources_golden.append({"name": src.get("name"), "result": run_looker_inline_query(client, sq, eff_filters)})
            tile_rec["merge"] = {
                "vis_config": merge_obj.get("vis_config"),
                "dynamic_fields": merge_obj.get("dynamic_fields"),
                "sources": sources_ir,
            }
            golden_tiles[eid] = {"is_merge": True, "sources": sources_golden}
        elif elem.get("query"):
            q = elem["query"]
            eff_filters = apply_parity_window(
                q.get("filters"),
                dashboard_defaults=dash_defaults,
                listen=flat_listen,
                looker_window=looker_window,
            )
            golden_tiles[eid] = {"is_merge": False, "result": run_looker_inline_query(client, q, eff_filters)}

        tiles_ir.append(tile_rec)

    ir = {
        "source_type": "looker_api_dashboard",
        "source_id": str(dashboard_id),
        "title": dash.get("title"),
        "description": dash.get("description") or "",
        "source_folder_path": src_folders,
        "target_folder_path": tgt_folders,
        "crossfilter_enabled": bool(dash.get("crossfilter_enabled")),
        "filters": dash_filters,
        "layout": [
            {
                "dashboard_element_id": str(c.get("dashboard_element_id")),
                "row": c.get("row"),
                "column": c.get("column"),
                "width": c.get("width"),
                "height": c.get("height"),
            }
            for c in layout_components
        ],
        "tiles": tiles_ir,
    }
    golden = {"window": looker_window, "tiles": golden_tiles}

    (out_dir / "ir.json").write_text(json.dumps(ir, indent=2), encoding="utf-8")
    (out_dir / "golden.json").write_text(json.dumps(golden, indent=2), encoding="utf-8")
    if capture_png:
        render_looker_png(client, "dashboard", str(dashboard_id), out_dir / "looker.png")
    if lock_readonly:
        lock_contract_readonly(out_dir)
    return {"ir": ir, "golden": golden}


def capture_look_contract(
    client: LookerClient,
    look_id: str,
    out_dir: Path,
    *,
    looker_window: str,
    root_folder: str = "migration",
    capture_png: bool = True,
    lock_readonly: bool = True,
) -> dict[str, Any]:
    """Capture a standalone Looker Look's IR, downstream dashboard dependencies, golden rows, and PNG."""
    out_dir.mkdir(parents=True, exist_ok=True)
    look = client.json("GET", f"/looks/{urllib.parse.quote(str(look_id))}")
    folder_id = (look.get("folder") or {}).get("id") or look.get("folder_id")
    src_folders = resolve_folder_chain(client, str(folder_id) if folder_id else None)
    tgt_folders = mirror_folder_path(src_folders, root_folder=root_folder)
    downstream = find_downstream_dashboards_for_look(client, str(look_id))

    q = look["query"]
    eff_filters = apply_parity_window(q.get("filters"), looker_window=looker_window)
    result = run_looker_inline_query(client, q, eff_filters)

    ir = {
        "source_type": "looker_look",
        "source_id": str(look_id),
        "title": look.get("title"),
        "description": look.get("description") or "",
        "source_folder_path": src_folders,
        "target_folder_path": tgt_folders,
        "downstream_dashboards": downstream,
        "query": q,
    }
    golden = {"window": looker_window, "result": result}

    (out_dir / "ir.json").write_text(json.dumps(ir, indent=2), encoding="utf-8")
    (out_dir / "golden.json").write_text(json.dumps(golden, indent=2), encoding="utf-8")
    if capture_png:
        render_looker_png(client, "look", str(look_id), out_dir / "looker.png")
    if lock_readonly:
        lock_contract_readonly(out_dir)
    return {"ir": ir, "golden": golden}
