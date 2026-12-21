"""Safe draft-scoped workbook-model extensions for Omni documents.

Dashboard-specific custom measures and dimensions belong in the document's
workbook model, NEVER in the shared semantic model. Omni's ``mode: "combined"``
requires reading the full resolved ``.topic`` file and pushing back the whole
file with the new field(s) added so inherited fields are not marked ignored.
"""

from __future__ import annotations

import json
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


def _key_pattern(indent: int, key: str) -> re.Pattern[str]:
    """Match a YAML mapping key at exact ``indent`` spaces, allowing quotes, empty ``{}``, or trailing comments."""
    spaces = " " * indent
    escaped = re.escape(key)
    return re.compile(rf"^{spaces}(?:{escaped}|'{escaped}'|\"{escaped}\"):\s*(?:\{{\s*\}})?\s*(?:#.*)?$")


def _any_key_at(indent: int) -> re.Pattern[str]:
    spaces = " " * indent
    return re.compile(rf"^{spaces}(?:[A-Za-z0-9_.-]+|'[^']+'|\"[^\"]+\"):\s*")


def inject_field_into_topic_yaml(
    yaml_text: str,
    *,
    view_name: str,
    section: str,
    field_name: str,
    field_block: str,
    replace_existing: bool = True,
) -> str:
    """Inject or update a dimension or measure inside a ``.topic`` file's ``views:`` block.

    Preserves all existing lines, comments, and formatting from ``--mode combined``.
    When ``replace_existing=True`` (default), an existing definition of ``field_name``
    is replaced cleanly instead of silently keeping stale logic.
    """
    if section not in ("dimensions", "measures"):
        raise ValueError(f"section must be 'dimensions' or 'measures', got {section!r}")

    lines = yaml_text.splitlines()
    block_lines = field_block.rstrip("\n").splitlines()
    if not block_lines:
        raise ValueError("field_block must not be empty")

    # Find top-level `views:` block (including `views: {}` or trailing comment)
    views_re = _key_pattern(0, "views")
    views_idx = next((i for i, ln in enumerate(lines) if views_re.match(ln)), None)
    if views_idx is None:
        return (
            yaml_text.rstrip()
            + f"\n\nviews:\n  {view_name}:\n    {section}:\n"
            + "\n".join(block_lines)
            + "\n"
        )
    if re.search(r":\s*\{\s*\}", lines[views_idx]):
        lines[views_idx] = "views:"

    # Locate `<view_name>:` under `views:` (2-space indent) and its span
    view_re = _key_pattern(2, view_name)
    any_view_re = _any_key_at(2)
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
        if view_re.match(ln):
            view_idx = i
            continue
        if view_idx is not None and any_view_re.match(ln):
            view_end = i
            break

    if view_idx is None:
        insert = ["", f"  {view_name}:", f"    {section}:"] + block_lines
        return "\n".join(lines[:views_end] + insert + lines[views_end:]) + "\n"
    if re.search(r":\s*\{\s*\}", lines[view_idx]):
        lines[view_idx] = f"  {view_name}:"

    # Locate `    <section>:` inside view_idx..view_end
    sec_re = _key_pattern(4, section)
    any_sec_re = _any_key_at(4)
    sec_idx: int | None = None
    sec_end = view_end
    for i in range(view_idx + 1, view_end):
        ln = lines[i]
        if sec_re.match(ln):
            sec_idx = i
            continue
        if sec_idx is not None and any_sec_re.match(ln):
            sec_end = i
            break

    if sec_idx is None:
        insert = ["", f"    {section}:"] + block_lines
        return "\n".join(lines[:view_end] + insert + lines[view_end:]) + "\n"
    if re.search(r":\s*\{\s*\}", lines[sec_idx]):
        lines[sec_idx] = f"    {section}:"

    # Locate existing `      <field_name>:` inside sec_idx..sec_end
    field_re = _key_pattern(6, field_name)
    any_field_re = _any_key_at(6)
    existing_start: int | None = None
    existing_end = sec_end
    for i in range(sec_idx + 1, sec_end):
        ln = lines[i]
        if existing_start is None and field_re.match(ln):
            existing_start = i
            continue
        if existing_start is not None and any_field_re.match(ln):
            existing_end = i
            break

    if existing_start is not None:
        if not replace_existing:
            return yaml_text
        # Preserve any trailing blank line immediately before the next sibling field
        while existing_end > existing_start + 1 and lines[existing_end - 1].strip() == "":
            existing_end -= 1
        return "\n".join(lines[:existing_start] + block_lines + lines[existing_end:]) + "\n"

    return "\n".join(lines[: sec_idx + 1] + block_lines + lines[sec_idx + 1 :]) + "\n"


def open_main_draft(
    client: OmniClient,
    doc_id: str,
    *,
    summary: str = "Open draft for content migration update",
    existing_draft_id: str | None = None,
) -> tuple[str, str]:
    """Open a fresh main draft (or inspect an explicitly provided ``existing_draft_id``).

    Refuses to silently hijack an unknown open draft on HTTP 409 because that draft
    could belong to another editor or branch. Pass ``existing_draft_id`` explicitly
    only when intentionally continuing your own draft. Always reads ``workbookModelId``
    fresh from the draft.
    """
    if existing_draft_id:
        draft_id = existing_draft_id
    else:
        code, txt = client.request("PATCH", f"/api/v2/documents/{doc_id}/draft", body={"summary": summary})
        if code == 200:
            draft_id = str(json.loads(txt if isinstance(txt, str) else txt.decode("utf-8"))["draftIdentifier"])
        elif code == 409:
            raise RuntimeError(
                f"Document {doc_id} already has an open draft (HTTP 409): {str(txt)[:400]}. "
                "Refusing to overwrite or publish an unowned draft automatically. Inspect the open "
                "draft first and pass existing_draft_id explicitly only if you own it."
            )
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
    """Apply workbook-scoped field extensions to ``.topic`` files using ``mode: "combined"``.

    Refuses to write if ``workbook_model_id == shared_model_id`` so the shared
    semantic model can never be mutated accidentally.
    """
    if workbook_model_id == shared_model_id:
        raise ValueError("Refusing to write workbook extensions to the shared semantic model ID.")

    by_file: dict[str, list[WorkbookFieldSpec]] = {}
    for spec in specs:
        if not spec.topic_file.endswith(".topic"):
            raise ValueError(f"Workbook topic injection requires a .topic file path, got {spec.topic_file!r}")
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
