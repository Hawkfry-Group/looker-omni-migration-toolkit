"""Safe draft-scoped workbook-model extensions for Omni documents.

Dashboard-specific custom measures and dimensions belong in the document's
workbook model, NEVER in the shared semantic model. Omni's ``mode: "combined"``
requires reading the full resolved topic or view file and pushing back the whole
file with the new field(s) appended so inherited fields are not marked ignored.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from typing import Any

from lib.http_client import OmniClient


@dataclass(frozen=True)
class WorkbookFieldSpec:
    topic_file: str
    view_name: str
    section: str  # "dimensions" or "measures"
    field_name: str
    yaml_block: str  # 6-space-indented YAML block defining `<field_name>:`


def inject_field_into_topic_yaml(
    yaml_text: str,
    *,
    view_name: str,
    section: str,
    field_name: str,
    field_block: str,
) -> str:
    """Idempotently inject a dimension or measure into a topic YAML's ``views:`` block.

    Preserves all existing lines, comments, and formatting from ``--mode combined``.
    """
    if section not in ("dimensions", "measures"):
        raise ValueError(f"section must be 'dimensions' or 'measures', got {section!r}")

    lines = yaml_text.splitlines()
    block_lines = field_block.rstrip("\n").splitlines()
    if not block_lines:
        raise ValueError("field_block must not be empty")

    # Find top-level `views:` block
    views_idx = next((i for i, ln in enumerate(lines) if re.match(r"^views:\s*$", ln)), None)
    if views_idx is None:
        return (
            yaml_text.rstrip()
            + f"\n\nviews:\n  {view_name}:\n    {section}:\n"
            + "\n".join(block_lines)
            + "\n"
        )

    # Locate `<view_name>:` under `views:` (2-space indent) and its end index
    view_idx: int | None = None
    view_end = len(lines)
    views_end = len(lines)
    for i in range(views_idx + 1, len(lines)):
        ln = lines[i]
        if ln and not ln.startswith(" ") and not ln.startswith("#"):
            views_end = i
            if view_idx is not None:
                view_end = i
            break
        if re.match(rf"^  {re.escape(view_name)}:\s*$", ln):
            view_idx = i
            continue
        if view_idx is not None and re.match(r"^  [A-Za-z0-9_]+:\s*$", ln):
            view_end = i
            break

    if view_idx is None:
        insert = ["", f"  {view_name}:", f"    {section}:"] + block_lines
        return "\n".join(lines[:views_end] + insert + lines[views_end:]) + "\n"

    # Check if field_name already exists inside this view's target section (6-space indent)
    sec_idx: int | None = None
    sec_end = view_end
    for i in range(view_idx + 1, view_end):
        ln = lines[i]
        if re.match(rf"^    {re.escape(section)}:\s*$", ln):
            sec_idx = i
            continue
        if sec_idx is not None and re.match(r"^    [A-Za-z0-9_]+:\s*$", ln):
            sec_end = i
            break

    if sec_idx is not None:
        for i in range(sec_idx + 1, sec_end):
            if re.match(rf"^      {re.escape(field_name)}:\s*$", lines[i]):
                return yaml_text
        return "\n".join(lines[: sec_idx + 1] + block_lines + lines[sec_idx + 1 :]) + "\n"

    insert = ["", f"    {section}:"] + block_lines
    return "\n".join(lines[:view_end] + insert + lines[view_end:]) + "\n"


def open_or_reuse_main_draft(
    client: OmniClient,
    doc_id: str,
    *,
    summary: str = "Open draft for content migration update",
) -> tuple[str, str]:
    """Open the document's main draft (reusing an open one on 409) and return ``(draft_id, workbook_model_id)``.

    Always reads ``workbookModelId`` fresh from the draft; never reuses a cached ID.
    """
    code, txt = client.request("PATCH", f"/api/v2/documents/{doc_id}/draft", body={"summary": summary})
    if code == 200:
        draft_id = str(json_loads(txt)["draftIdentifier"])
    elif code == 409:
        drafts_resp = client.json("GET", f"/api/v1/documents/{doc_id}/drafts")
        dlist = drafts_resp if isinstance(drafts_resp, list) else (drafts_resp.get("drafts") or drafts_resp.get("records") or [])
        if not dlist:
            raise RuntimeError(f"Draft conflict (409) on {doc_id}, but list-drafts returned none.")
        draft_id = str(dlist[0].get("identifier") or dlist[0].get("draftIdentifier"))
    else:
        raise RuntimeError(f"Failed to open draft on {doc_id} (HTTP {code}): {str(txt)[:500]}")

    draft_state = client.json("GET", f"/api/v2/documents/{doc_id}/draft/{draft_id}")
    wb_model_id = str(draft_state["workbookModelId"])
    return draft_id, wb_model_id


def apply_workbook_extensions(
    client: OmniClient,
    workbook_model_id: str,
    shared_model_id: str,
    specs: list[WorkbookFieldSpec],
) -> dict[str, str]:
    """Apply workbook-scoped field extensions using ``mode: "combined"``.

    Refuses to write if ``workbook_model_id == shared_model_id`` so the shared
    semantic model can never be mutated accidentally.
    """
    if workbook_model_id == shared_model_id:
        raise ValueError("Refusing to write workbook extensions to the shared semantic model ID.")

    by_file: dict[str, list[WorkbookFieldSpec]] = {}
    for spec in specs:
        by_file.setdefault(spec.topic_file, []).append(spec)

    written: dict[str, str] = {}
    for topic_file, file_specs in by_file.items():
        q_file = urllib.parse.quote(topic_file)
        resp = client.json("GET", f"/api/v1/models/{workbook_model_id}/yaml?fileName={q_file}&mode=combined")
        current_yaml = (resp.get("files") or {}).get(topic_file) or resp.get("yaml")
        if not current_yaml:
            raise RuntimeError(f"Empty combined YAML for {topic_file} on workbook model {workbook_model_id}")

        updated = str(current_yaml)
        for spec in file_specs:
            updated = inject_field_into_topic_yaml(
                updated,
                view_name=spec.view_name,
                section=spec.section,
                field_name=spec.field_name,
                field_block=spec.yaml_block,
            )

        client.json(
            "POST",
            f"/api/v1/models/{workbook_model_id}/yaml",
            body={"fileName": topic_file, "yaml": updated, "mode": "combined"},
            ok_codes=(200, 201),
        )
        written[topic_file] = updated
    return written


def json_loads(payload: bytes | str) -> Any:
    import json

    return json.loads(payload.decode("utf-8") if isinstance(payload, bytes) else payload)
