"""Strictly topic-backed Omni v2 Dashboard and Look-Workbook builders.

Enforces Omni Documents v2 invariants:
  - Every tile carries all 12 required query collection fields.
  - Tile queries NEVER include ``modelId`` or ``model_extension_id``.
  - ``userEditedSQL`` is always ``""`` (no raw SQL fallback).
  - ``query.filters`` uses typed Omni filter objects (never bare string shorthand).
  - Pivoted queries always carry a numeric ``limit``.
  - Cartesian charts use the Layer compiler (``behaviors.useLayerCompiler: true``).
"""

from __future__ import annotations

import re
from typing import Any

from lib.http_client import OmniClient
from lib.router import canonical_url
from lib.workbook_model import WorkbookFieldSpec, apply_workbook_extensions, open_main_draft


REQUIRED_QUERY_KEYS = (
    "table",
    "fields",
    "limit",
    "join_paths_from_topic_name",
    "sorts",
    "filters",
    "calculations",
    "column_totals",
    "row_totals",
    "fill_fields",
    "pivots",
    "userEditedSQL",
)

FORBIDDEN_TILE_QUERY_KEYS = ("modelId", "model_extension_id")
UNSUPPORTED_STRING_TOKENS = frozenset({"null", "-null", "empty", "-empty"})


def filter_past_days(days: int, *, start_days_ago: int | None = None) -> dict[str, Any]:
    """Build an Omni relative date window.

    Supports both trailing windows (``30 days ago`` for ``30 days``) and shifted
    windows (``30 days ago`` for ``7 days``).
    """
    start = days if start_days_ago is None else start_days_ago
    return {
        "type": "date",
        "kind": "TIME_FOR_INTERVAL_DURATION",
        "ui_type": "PAST",
        "left_side": f"{start} days ago",
        "right_side": f"{days} days",
    }


def filter_date_between(start_iso: str, end_iso_exclusive: str) -> dict[str, Any]:
    """Build an Omni date BETWEEN filter (start-inclusive, end-exclusive)."""
    return {
        "type": "date",
        "kind": "BETWEEN",
        "left_side": start_iso,
        "right_side": end_iso_exclusive,
    }


def filter_string_equals(values: str | list[str], *, is_negative: bool = False) -> dict[str, Any]:
    vals = [values] if isinstance(values, str) else list(values)
    if not vals:
        raise ValueError("String EQUALS filter requires at least one value.")
    return {"type": "string", "kind": "EQUALS", "values": vals, "is_negative": is_negative}


def filter_number_equals(values: int | float | list[int | float], *, is_negative: bool = False) -> dict[str, Any]:
    vals = [values] if not isinstance(values, list) else list(values)
    if not vals:
        raise ValueError("Number EQUALS filter requires at least one value.")
    out: dict[str, Any] = {"type": "number", "kind": "EQUALS", "values": vals}
    if is_negative:
        out["is_negative"] = True
    return out


def filter_number_between(low: int | float, high: int | float) -> dict[str, Any]:
    """Build an Omni numeric BETWEEN filter (inclusive at both ends, using ``values``)."""
    return {"type": "number", "kind": "BETWEEN", "values": [low, high]}


def filter_not_null() -> dict[str, Any]:
    return {"type": "null", "is_negative": True}


def _strip_matching_quotes(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'"):
        return token[1:-1]
    return token


def translate_looker_filter(expr: str, field_type: str = "string") -> dict[str, Any]:
    """Translate Looker filter expressions into typed Omni filter objects.

    Raises ``ValueError`` rather than silently mis-translating unsupported Looker
    filter syntax (wildcards, NULL/EMPTY keywords, mixed include/exclude lists,
    empty strings, or quoted commas).
    """
    raw = str(expr).strip()
    if not raw:
        raise ValueError(f"Empty Looker filter expression for field_type={field_type!r}")

    if field_type == "date":
        m_past = re.match(r"^(\d+)\s+days?\s+ago\s+for\s+(\d+)\s+days?$", raw, flags=re.I)
        if m_past:
            start_days = int(m_past.group(1))
            duration_days = int(m_past.group(2))
            return filter_past_days(duration_days, start_days_ago=start_days)
        m_between = re.match(r"^(\d{4})[/-](\d{2})[/-](\d{2})\s+to\s+(\d{4})[/-](\d{2})[/-](\d{2})$", raw, flags=re.I)
        if m_between:
            s = f"{m_between.group(1)}-{m_between.group(2)}-{m_between.group(3)}"
            e = f"{m_between.group(4)}-{m_between.group(5)}-{m_between.group(6)}"
            return filter_date_between(s, e)
        raise ValueError(f"Unsupported Looker date filter expression: {expr!r}")

    if field_type == "number":
        m_rng = re.match(r"^\[(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\]$", raw)
        if m_rng:
            lo = float(m_rng.group(1))
            hi = float(m_rng.group(2))
            return filter_number_between(int(lo) if lo.is_integer() else lo, int(hi) if hi.is_integer() else hi)
        m_lte = re.match(r"^<=\s*(-?\d+(?:\.\d+)?)$", raw)
        if m_lte:
            v = float(m_lte.group(1))
            return {"type": "number", "kind": "LESS_THAN_OR_EQUAL_TO", "values": [int(v) if v.is_integer() else v]}
        m_gte = re.match(r"^>=\s*(-?\d+(?:\.\d+)?)$", raw)
        if m_gte:
            v = float(m_gte.group(1))
            return {"type": "number", "kind": "GREATER_THAN_OR_EQUAL_TO", "values": [int(v) if v.is_integer() else v]}
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        if not parts:
            raise ValueError(f"Unsupported Looker number filter expression: {expr!r}")
        nums: list[int | float] = []
        for p in parts:
            v = float(p)
            nums.append(int(v) if v.is_integer() else v)
        return filter_number_equals(nums)

    if field_type != "string":
        raise ValueError(f"Unsupported field_type {field_type!r}; expected 'string', 'number', or 'date'")

    # Reject quoted commas (ambiguous under naive comma splitting)
    in_quote = False
    for ch in raw:
        if ch == '"':
            in_quote = not in_quote
        elif ch == "," and in_quote:
            raise ValueError(f"Quoted commas in Looker string filter require manual translation: {expr!r}")

    raw_parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not raw_parts:
        raise ValueError(f"Empty Looker string filter expression: {expr!r}")

    neg_flags: list[bool] = []
    values: list[str] = []
    for tok in raw_parts:
        if tok.lower() in UNSUPPORTED_STRING_TOKENS:
            raise ValueError(f"Looker NULL/EMPTY string filter must use typed null/IS_EMPTY filter: {expr!r}")
        is_neg = tok.startswith("-")
        body = tok[1:].strip() if is_neg else tok
        unquoted = _strip_matching_quotes(body)
        if "%" in unquoted or "_" in unquoted and body.startswith("%"):
            raise ValueError(f"Wildcard Looker string filter requires CONTAINS/SQL_LIKE translation: {expr!r}")
        if "%" in unquoted:
            raise ValueError(f"Wildcard Looker string filter requires CONTAINS/SQL_LIKE translation: {expr!r}")
        if not unquoted:
            raise ValueError(f"Empty value inside Looker string filter: {expr!r}")
        neg_flags.append(is_neg)
        values.append(unquoted)

    if any(neg_flags) and not all(neg_flags):
        raise ValueError(f"Mixed positive and negated string filter requires composite filter: {expr!r}")

    return filter_string_equals(values, is_negative=all(neg_flags))


def build_topic_query(
    *,
    table: str,
    topic: str,
    fields: list[str],
    filters: dict[str, Any] | None = None,
    sorts: list[dict[str, Any]] | None = None,
    pivots: list[str] | None = None,
    calculations: list[dict[str, Any]] | None = None,
    limit: int = 500,
) -> dict[str, Any]:
    """Construct a valid 12-field topic-backed Omni tile query."""
    if not table or not topic:
        raise ValueError("Both table (base view name) and topic are required.")
    if not fields:
        raise ValueError("fields must be non-empty.")
    if limit is None or limit <= 0:
        raise ValueError("limit must be a positive integer.")
    if filters:
        for fk, fv in filters.items():
            if not isinstance(fv, dict):
                raise ValueError(f"Filter for {fk!r} must be a typed filter object, got {type(fv).__name__}")

    return {
        "table": table,
        "fields": list(fields),
        "limit": int(limit),
        "join_paths_from_topic_name": topic,
        "sorts": list(sorts or []),
        "filters": dict(filters or {}),
        "calculations": list(calculations or []),
        "column_totals": {},
        "row_totals": {},
        "fill_fields": [],
        "pivots": list(pivots or []),
        "userEditedSQL": "",
    }


def build_safe_divide_calc(
    calc_name: str,
    label: str,
    numerator_field: str,
    denominator_field: str,
    *,
    fmt: str = "#,##0.00",
) -> dict[str, Any]:
    """Build an Omni table calculation using SAFE_DIVIDE with ``swallow_errors: false``."""
    return {
        "calc_name": calc_name,
        "label": label,
        "format": fmt,
        "swallow_errors": False,
        "sql_expression": {
            "type": "call",
            "operator": "Omni.OMNI_FX_SAFE_DIVIDE",
            "operands": [
                {"type": "field", "field_name": numerator_field},
                {"type": "field", "field_name": denominator_field},
            ],
        },
    }


def layer_line_vis(
    x_field: str,
    y_fields: list[str],
    *,
    x_label: str = "",
    y_label: str = "",
    pivot_field: str | None = None,
    legend_pos: str = "bottom",
    show_points: bool = True,
) -> dict[str, Any]:
    series = []
    for yf in y_fields:
        entry: dict[str, Any] = {
            "field": {"name": yf},
            "yAxis": "y",
            "mark": {"type": "line", "line": {"point": show_points}},
        }
        if pivot_field:
            entry["color"] = {"field": {"name": pivot_field}}
        series.append(entry)

    all_fields = [x_field] + ([pivot_field] if pivot_field else []) + list(y_fields)
    cfg: dict[str, Any] = {
        "_dependentAxis": "y",
        "behaviors": {"stackMultiMark": False, "useLayerCompiler": True},
        "configType": "cartesian",
        "x": {"field": {"name": x_field}, "axis": {"title": {"value": x_label}}},
        "y": {"axis": {"title": {"value": y_label}}},
        "series": series,
        "tooltip": [{"field": {"name": f}} for f in all_fields],
        "version": 0,
    }
    if pivot_field:
        cfg["colorFields"] = {pivot_field: {"legendPosition": legend_pos}}
    else:
        cfg["color"] = {"legendPosition": legend_pos}

    return {
        "chartType": "lineColor" if (pivot_field or len(y_fields) > 1) else "line",
        "fields": all_fields,
        "version": 0,
        "visConfig": {"visType": "basic", "config": cfg},
    }


def layer_stacked_cartesian_vis(
    x_field: str,
    y_field: str,
    pivot_field: str,
    *,
    mark_type: str = "bar",
    stack_mode: str = "stack",
    x_label: str = "",
    y_label: str = "",
    legend_pos: str = "bottom",
    show_data_labels: bool = False,
) -> dict[str, Any]:
    """Build a Layer-compiled stacked column or stacked area chart spec."""
    if mark_type not in ("bar", "area"):
        raise ValueError(f"mark_type must be 'bar' or 'area', got {mark_type!r}")
    if stack_mode not in ("stack", "stack_percentage"):
        raise ValueError(f"stack_mode must be 'stack' or 'stack_percentage', got {stack_mode!r}")

    if mark_type == "bar":
        chart_type = "columnStackedPercentage" if stack_mode == "stack_percentage" else "columnStacked"
    else:
        chart_type = "areaStackedPercentage" if stack_mode == "stack_percentage" else "areaStacked"

    series_item: dict[str, Any] = {
        "field": {"name": y_field},
        "yAxis": "y",
        "mark": {"type": mark_type},
        "color": {"field": {"name": pivot_field}, "_stack": stack_mode},
        "dataLabel": {"enabled": show_data_labels},
    }
    if show_data_labels:
        series_item["dataLabel"]["useSparseLabelAlgorithm"] = True

    all_fields = [x_field, pivot_field, y_field]
    cfg: dict[str, Any] = {
        "_dependentAxis": "y",
        "behaviors": {"stackMultiMark": False, "useLayerCompiler": True},
        "configType": "cartesian",
        "x": {"field": {"name": x_field}, "axis": {"title": {"value": x_label}}},
        "y": {"axis": {"title": {"value": y_label}}},
        "series": [series_item],
        "colorFields": {pivot_field: {"legendPosition": legend_pos}},
        "tooltip": [{"field": {"name": f}} for f in all_fields],
        "version": 0,
    }
    return {
        "chartType": chart_type,
        "fields": all_fields,
        "version": 0,
        "visConfig": {"visType": "basic", "config": cfg},
    }


def scale_looker_layout(
    looker_components: list[dict[str, Any]],
    element_to_tile_key: dict[str, str],
    *,
    vertical_scale: int = 6,
) -> dict[str, dict[str, int]]:
    """Convert Looker's 24-column grid coordinates to Omni's 24-column grid without overlap."""
    if vertical_scale <= 0:
        raise ValueError("vertical_scale must be positive.")
    positions: dict[str, dict[str, int]] = {}
    for comp in looker_components:
        eid = str(comp.get("dashboard_element_id") or "")
        tkey = element_to_tile_key.get(eid)
        if not tkey:
            continue
        raw_h = int(comp.get("height") or 8)
        positions[tkey] = {
            "x": int(comp.get("column") or 0),
            "y": int(comp.get("row") or 0) * vertical_scale,
            "w": int(comp.get("width") or 12),
            "h": max(vertical_scale, raw_h * vertical_scale),
        }
    return positions


def validate_v2_envelope(payload: dict[str, Any]) -> list[str]:
    """Validate an Omni v2 document payload before calling the API."""
    errors: list[str] = []
    qp = payload.get("queryPresentations") or {}
    data = qp.get("data") or {}
    order = qp.get("order") or []

    if set(data.keys()) != set(order):
        errors.append(f"queryPresentations.data keys {sorted(data.keys())} != order {sorted(order)}")

    for key in order:
        if not str(key).isdigit():
            errors.append(f"Tile key {key!r} must be a numeric string ('1', '2', ...)")
        tile = data.get(key) or {}
        if not tile.get("topicName"):
            errors.append(f"Tile {key}: missing topicName")
        q = tile.get("query") or {}
        for req in REQUIRED_QUERY_KEYS:
            if req not in q:
                errors.append(f"Tile {key}: missing required query key {req!r}")
        for bad in FORBIDDEN_TILE_QUERY_KEYS:
            if bad in q:
                errors.append(f"Tile {key}: forbidden key {bad!r} inside tile query")
        if q.get("userEditedSQL", "") != "":
            errors.append(f"Tile {key}: non-empty userEditedSQL violates topic-backed invariant")
        if q.get("join_paths_from_topic_name") != tile.get("topicName"):
            errors.append(f"Tile {key}: join_paths_from_topic_name != topicName")
        if q.get("pivots") and not isinstance(q.get("limit"), int):
            errors.append(f"Tile {key}: pivoted query requires a numeric limit")
        for fk, fv in (q.get("filters") or {}).items():
            if not isinstance(fv, dict):
                errors.append(f"Tile {key}: filter {fk!r} must be a typed filter object")

    has_app = "app" in payload and payload["app"] is not None
    has_dash_slices = any(payload.get(k) is not None for k in ("containers", "controls", "settings"))
    if has_app and has_dash_slices:
        errors.append("app slice is mutually exclusive with containers, controls, and settings")
    return errors


def deploy_v2_dashboard(
    client: OmniClient,
    payload: dict[str, Any],
    *,
    existing_identifier: str | None = None,
    existing_draft_id: str | None = None,
    workbook_extensions: list[WorkbookFieldSpec] | None = None,
    target_mode: str = "dashboard",
) -> dict[str, Any]:
    """Create or update (via draft -> optional workbook extensions -> publish) an Omni v2 Dashboard.

    When ``workbook_extensions`` are provided on a new document, creates an empty
    document shell first, opens a draft, writes the combined workbook YAML, patches
    tiles referencing those fields onto the same draft, and publishes atomically.
    """
    errors = validate_v2_envelope(payload)
    if errors:
        raise ValueError("Invalid Omni v2 payload:\n  - " + "\n  - ".join(errors))

    shared_model_id = str(payload.get("modelId") or "")
    patch_keys = ("name", "description", "summary", "queryPresentations", "controls", "containers", "settings")
    patch_body = {k: payload[k] for k in patch_keys if k in payload}

    if existing_identifier:
        doc_id = existing_identifier
        draft_id, wb_model_id = open_main_draft(
            client,
            doc_id,
            summary=str(payload.get("summary") or f"Update {payload.get('name', doc_id)}"),
            existing_draft_id=existing_draft_id,
        )
        if workbook_extensions:
            apply_workbook_extensions(client, wb_model_id, shared_model_id, workbook_extensions)
        client.json("PATCH", f"/api/v2/documents/{doc_id}/draft/{draft_id}", body=patch_body)
        client.json("POST", f"/api/v2/documents/{doc_id}/draft/publish")
    elif workbook_extensions:
        shell = {
            "modelId": shared_model_id,
            "folderId": payload.get("folderId"),
            "name": payload["name"],
            "description": payload.get("description") or "",
            "summary": f"Create shell for {payload['name']} prior to workbook extensions",
            "queryPresentations": {"data": {}, "order": []},
        }
        res = client.json("POST", "/api/v2/documents", body=shell, ok_codes=(200, 201))
        doc_id = str(res["identifier"])
        draft_id, wb_model_id = open_main_draft(
            client,
            doc_id,
            summary=str(payload.get("summary") or f"Add workbook extensions and tiles to {payload['name']}"),
        )
        apply_workbook_extensions(client, wb_model_id, shared_model_id, workbook_extensions)
        client.json("PATCH", f"/api/v2/documents/{doc_id}/draft/{draft_id}", body=patch_body)
        client.json("POST", f"/api/v2/documents/{doc_id}/draft/publish")
    else:
        res = client.json("POST", "/api/v2/documents", body=payload, ok_codes=(200, 201))
        doc_id = str(res["identifier"])

    readback = client.json("GET", f"/api/v2/documents/{doc_id}")
    return {
        "identifier": doc_id,
        "url": canonical_url(client.base_url, target_mode, doc_id),
        "readback": readback,
    }
