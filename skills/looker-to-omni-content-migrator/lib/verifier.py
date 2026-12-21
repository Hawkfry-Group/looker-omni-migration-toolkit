"""Phase B deterministic verification and render suite for migrated Omni content.

Performs four independent checks:
  1. Governance readback: every tile/tab uses a topic (``topicName`` +
     ``join_paths_from_topic_name``), ``userEditedSQL == ""``, ``isSql == False``,
     and lives inside the expected folder under the configured root prefix.
  2. Content Validator: runs Omni's full validation scoped to ``["/<root_folder>"]``.
  3. Cell-by-cell data parity against immutable Phase A Looker golden contracts,
     supporting both unpivoted queries (positional field remapping) and Omni's
     2-row pivoted JSON response format, plus client-side cross-explore merges.
  4. Headless Omni PNG renders for side-by-side visual audit against Looker PNGs.
"""

from __future__ import annotations

import datetime
import json
import math
import time
import urllib.parse
from pathlib import Path
from typing import Any

from lib.http_client import OmniClient
from lib.looker_capture import NON_CALENDAR_DATE_TOKENS


def to_number(val: Any) -> float | None:
    """Parse raw numbers, comma-formatted strings, or percent strings into float."""
    if val is None or val == "":
        return None
    if isinstance(val, bool):
        return float(val)
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", "")
    if s.endswith("%"):
        try:
            return float(s[:-1]) / 100.0
        except ValueError:
            return None
    try:
        return float(s)
    except ValueError:
        return None


def norm_date(val: Any) -> str | None:
    """Normalize ISO dates and Omni formatted dates (e.g. 'Dec 10, 2026') to YYYY-MM-DD."""
    if val is None:
        return None
    s = str(val).strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%Y/%m/%d"):
        try:
            return datetime.datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return s


def norm_dim(val: Any) -> str | None:
    if val is None or val == "":
        return None
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val)


def compare_cell(
    looker_val: Any,
    omni_val: Any,
    *,
    abs_tol: float = 1e-5,
    rel_tol: float = 1e-5,
    allow_int_trunc: bool = False,
) -> tuple[str, float]:
    """Compare one Looker golden cell against one Omni result cell."""
    ln = to_number(looker_val)
    on = to_number(omni_val)
    if ln is None and on is None:
        return "EXACT", 0.0
    if ln is None or on is None:
        return "MISMATCH", float("inf")
    diff = abs(ln - on)
    if diff == 0.0:
        return "EXACT", 0.0
    scale = max(abs(ln), abs(on), 1.0)
    if diff <= abs_tol or (diff / scale) <= rel_tol:
        return "WITHIN_TOL", diff
    if allow_int_trunc and math.trunc(on) == int(ln):
        return "KNOWN_DECISION", diff
    return "MISMATCH", diff


def diff_cell_maps(
    looker_map: dict[Any, Any],
    omni_map: dict[Any, Any],
    *,
    abs_tol: float = 1e-5,
    rel_tol: float = 1e-5,
    allow_int_trunc: bool = False,
) -> dict[str, Any]:
    """Diff two normalized key -> value cell maps and return a structured scorecard."""
    all_keys = set(looker_map.keys()) | set(omni_map.keys())
    exact = tol = known = mism = 0
    max_diff = 0.0
    examples: list[dict[str, Any]] = []
    for k in sorted(all_keys, key=str):
        lv = looker_map.get(k)
        ov = omni_map.get(k)
        if lv is None and ov is None:
            exact += 1
            continue
        status, d = compare_cell(lv, ov, abs_tol=abs_tol, rel_tol=rel_tol, allow_int_trunc=allow_int_trunc)
        if status == "EXACT":
            exact += 1
        elif status == "WITHIN_TOL":
            tol += 1
            max_diff = max(max_diff, d)
        elif status == "KNOWN_DECISION":
            known += 1
            max_diff = max(max_diff, d)
        else:
            mism += 1
            if len(examples) < 5:
                examples.append({"key": str(k), "looker": lv, "omni": ov})
    return {
        "total_cells": len(all_keys),
        "exact": exact,
        "within_tol": tol,
        "known_decision": known,
        "mismatches": mism,
        "max_diff": max_diff,
        "mismatch_examples": examples,
        "pass": mism == 0 and len(all_keys) > 0,
    }


def remap_unpivoted_rows(rows: list[dict[str, Any]], fields: list[str]) -> list[dict[str, Any]]:
    """Remap Omni ``resultType='json'`` label-keyed rows back to canonical ``view.field`` names."""
    if not rows or not fields:
        return rows
    if len(rows[0]) != len(fields):
        return rows
    out: list[dict[str, Any]] = []
    for r in rows:
        vals = list(r.values())
        out.append({fields[i]: vals[i] for i in range(len(fields))})
    return out


def extract_omni_pivoted_map(
    omni_rows: list[dict[str, Any]],
    row_dim: str,
    pivot_dim: str,
    val_field: str,
    *,
    val_labels: list[str] | None = None,
    row_dim_labels: tuple[str, ...] = ("activity date", "date", "created date", "order date", "month", "week", "day", "tier", "step", "category", "region", "country"),
    is_date_dim: bool = False,
) -> dict[tuple[str | None, str | None], Any]:
    """Parse either flat rows or Omni's 2-row pivoted JSON response into ``{(row_key, pivot_key): value}``.

    In Omni's ``resultType='json'`` output for pivoted queries, row 0 is a header row
    mapping ``{<pivot_dim_label>: <row_dim_label>, <pivot_value>: <measure_label>, ...}``
    and rows 1..N hold the data cells.
    """
    out: dict[tuple[str | None, str | None], Any] = {}
    if not omni_rows:
        return out
    sample = omni_rows[0]
    if row_dim in sample and pivot_dim in sample:
        for r in omni_rows:
            rk = norm_date(r.get(row_dim)) if is_date_dim else norm_dim(r.get(row_dim))
            pk = norm_dim(r.get(pivot_dim))
            out[(rk, pk)] = r.get(val_field)
        return out

    label_set = {lbl.lower() for lbl in ([val_field] + list(val_labels or []))}
    row_col: str | None = None
    for k, v in sample.items():
        sv = str(v).strip().lower()
        if sv in row_dim_labels or (label_set and sv not in label_set):
            row_col = k
            break
    if row_col is None:
        row_col = list(sample.keys())[0]

    for r in omni_rows[1:]:
        rk_raw = r.get(row_col)
        rk = None if rk_raw in (None, "") else (norm_date(rk_raw) if is_date_dim else norm_dim(rk_raw))
        for pk_raw, val in r.items():
            if pk_raw == row_col:
                continue
            pk = None if pk_raw in ("", "null", "None", "∅", "Unknown") else norm_dim(pk_raw)
            out[(rk, pk)] = None if val == "" else val
    return out


def extract_looker_pivoted_map(
    looker_rows: list[dict[str, Any]],
    row_dim: str,
    pivot_dim: str,
    val_field: str,
    *,
    is_date_dim: bool = False,
) -> dict[tuple[str | None, str | None], Any]:
    """Extract Looker nested-pivot JSON rows into ``{(row_key, pivot_key): value}``."""
    out: dict[tuple[str | None, str | None], Any] = {}
    for r in looker_rows:
        rk = norm_date(r.get(row_dim)) if is_date_dim else norm_dim(r.get(row_dim))
        val = r.get(val_field)
        if isinstance(val, dict):
            inner = val.get(pivot_dim, val)
            if isinstance(inner, dict):
                for pk, pv in inner.items():
                    pk_norm = None if pk in ("", "null", "None", "$$$__null__$$$") else norm_dim(pk)
                    out[(rk, pk_norm)] = pv
        else:
            out[(rk, norm_dim(r.get(pivot_dim)))] = val
    return out


def check_governance_readback(
    doc_state: dict[str, Any],
    *,
    folder_path: str,
    expected_root_prefix: str = "migration/",
    expected_folder_id: str | None = None,
    actual_folder_id: str | None = None,
    is_app: bool = False,
    app_html: str | None = None,
) -> dict[str, Any]:
    """Deterministically verify topic-backed governance and folder invariants."""
    qp = doc_state.get("queryPresentations") or {}
    qp_data = qp.get("data") or {}
    qp_order = qp.get("order") or []
    violations: list[str] = []

    if expected_root_prefix and not folder_path.startswith(expected_root_prefix):
        violations.append(f"folder_path={folder_path!r} does not start with {expected_root_prefix!r}")
    if expected_folder_id and actual_folder_id and expected_folder_id != actual_folder_id:
        violations.append(f"folder_id={actual_folder_id!r} != expected {expected_folder_id!r}")
    if len(qp_data) != len(qp_order) or set(qp_data.keys()) != set(qp_order):
        violations.append(f"queryPresentations.order ({len(qp_order)}) disagrees with data ({len(qp_data)})")

    for k in qp_order:
        tile = qp_data.get(k) or {}
        q = tile.get("query") or {}
        if not tile.get("topicName"):
            violations.append(f"tile {k}: missing topicName")
        if q.get("join_paths_from_topic_name") != tile.get("topicName"):
            violations.append(f"tile {k}: join_paths_from_topic_name != topicName")
        if (q.get("userEditedSQL") or "") != "":
            violations.append(f"tile {k}: non-empty userEditedSQL")
        if tile.get("isSql"):
            violations.append(f"tile {k}: isSql is True")

    if is_app and (app_html is None or len(app_html) < 200):
        violations.append("Omni App HTML is missing or unexpectedly short")

    return {
        "folder_path": folder_path,
        "tile_count": len(qp_order),
        "violations": violations,
        "pass": len(violations) == 0,
    }


def override_omni_calendar_dates(
    query: dict[str, Any],
    *,
    start_iso: str,
    end_iso_exclusive: str,
) -> dict[str, Any]:
    """Pin date-typed filters (excluding numeric age/offset fields) to an exact closed parity window."""
    q2 = json.loads(json.dumps(query))
    flt = q2.get("filters") or {}
    window = {"type": "date", "kind": "BETWEEN", "left_side": start_iso, "right_side": end_iso_exclusive}
    for k, v in list(flt.items()):
        low = k.lower()
        if any(tok in low for tok in NON_CALENDAR_DATE_TOKENS):
            continue
        if isinstance(v, dict) and v.get("type") == "date":
            flt[k] = dict(window)
    q2["filters"] = flt
    return q2


def run_omni_query_json(client: OmniClient, query_obj: dict[str, Any]) -> list[dict[str, Any]]:
    """Run a single Omni query with ``resultType: "json"`` and remap unpivoted rows by field order."""
    parsed = client.json("POST", "/api/v1/query/run", body={"query": query_obj, "resultType": "json"})
    if isinstance(parsed, dict) and parsed.get("error"):
        raise RuntimeError(str(parsed["error"]))
    if not isinstance(parsed, list):
        raise RuntimeError(f"Expected JSON list of rows from Omni query/run, got {type(parsed).__name__}")
    if not (query_obj.get("pivots") or []):
        return remap_unpivoted_rows(parsed, list(query_obj.get("fields") or []))
    return parsed


def run_content_validator(
    client: OmniClient,
    shared_model_id: str,
    *,
    root_folder: str = "migration",
    target_identifiers: set[str] | None = None,
) -> dict[str, Any]:
    """Run Omni Content Validator, scoped to ``/<root_folder>`` when a prefix is set."""
    clean = root_folder.strip("/")
    if clean:
        fp_param = urllib.parse.quote(json.dumps(["/" + clean]))
        url = f"/api/v1/models/{shared_model_id}/content-validator?folder_paths={fp_param}&force_full_validation=true"
    else:
        url = f"/api/v1/models/{shared_model_id}/content-validator?force_full_validation=true"
    data = client.json("GET", url)
    checked: dict[str, Any] = {}
    for entry in data.get("content") or []:
        eid = str(entry.get("identifier") or entry.get("document_identifier") or entry.get("id") or "")
        if target_identifiers and eid not in target_identifiers:
            continue
        q_issues = entry.get("query_issues") or entry.get("issues") or []
        f_issues = entry.get("filter_issues") or entry.get("dashboard_filter_issues") or []
        d_err = entry.get("error") or entry.get("document_error")
        checked[eid] = {
            "name": entry.get("name"),
            "query_issues": q_issues,
            "filter_issues": f_issues,
            "document_error": d_err,
            "pass": (len(q_issues) == 0 and len(f_issues) == 0 and not d_err),
        }
    return {
        "checked": checked,
        "pass": all(v["pass"] for v in checked.values()),
    }


def download_omni_png(client: OmniClient, target_mode: str, doc_id: str, out_path: Path) -> tuple[bool, str]:
    """Render a published Omni Dashboard or Omni App headlessly to PNG."""
    kind = "apps" if target_mode == "app" else "dashboards"
    init = client.json("POST", f"/api/v1/{kind}/{doc_id}/download", body={"format": "png"}, ok_codes=(200, 201, 202))
    job_id = init.get("job_id")
    if not job_id:
        return False, f"No job_id returned for {kind}/{doc_id}"

    for _ in range(45):
        time.sleep(2.0)
        st = client.json("GET", f"/api/v1/{kind}/{doc_id}/download/{job_id}/status")
        status = st.get("status")
        if status == "complete":
            code, raw = client.request("GET", f"/api/v1/{kind}/{doc_id}/download/{job_id}", binary=True)
            if code == 200 and isinstance(raw, bytes):
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(raw)
                return True, f"saved {len(raw)} bytes -> {out_path}"
            return False, f"Fetch PNG failed (HTTP {code})"
        if status == "error":
            return False, f"Render job error: {st.get('error')}"
    return False, "PNG render timed out"
