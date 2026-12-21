"""Idempotent Omni folder hierarchy provisioning under a configurable root folder."""

from __future__ import annotations

import urllib.parse
from dataclasses import dataclass
from typing import Any

from lib.http_client import OmniClient


@dataclass(frozen=True)
class ProvisionedFolder:
    id: str
    name: str
    path: str
    scope: str
    url: str


def list_all_folders(client: OmniClient) -> list[dict[str, Any]]:
    """List all accessible Omni folders across paginated responses."""
    records: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        qs = f"?pageSize=100&cursor={urllib.parse.quote(cursor, safe='')}" if cursor else "?pageSize=100"
        data = client.json("GET", f"/api/v1/folders{qs}")
        batch = data.get("records") or []
        records.extend(batch)
        page_info = data.get("pageInfo") or {}
        if not page_info.get("hasNextPage") or not page_info.get("nextCursor"):
            break
        cursor = str(page_info["nextCursor"])
    return records


def _index_folders(records: list[dict[str, Any]]) -> dict[tuple[str | None, str], dict[str, Any]]:
    """Index folders by (parent_path_lower_or_none, name_lower)."""
    idx: dict[tuple[str | None, str], dict[str, Any]] = {}
    for rec in records:
        path = (rec.get("path") or "").strip("/")
        name = (rec.get("name") or "").strip()
        if not name:
            continue
        parts = path.split("/") if path else []
        parent_path = "/".join(parts[:-1]).lower() if len(parts) > 1 else None
        idx[(parent_path, name.lower())] = rec
    return idx


def ensure_folder_path(
    client: OmniClient,
    segments: list[str],
    *,
    scope: str = "restricted",
    allow_broader_existing_scope: bool = False,
    existing_folders: list[dict[str, Any]] | None = None,
) -> ProvisionedFolder:
    """Create any missing Omni folders along ``segments`` and return the leaf folder.

    Uses ``scope="restricted"`` by default so migrated UAT content stays private
    until reviewed and promoted. Refuses to silently reuse an existing folder with
    broader visibility (e.g. ``organization``) when ``scope="restricted"`` is
    requested unless ``allow_broader_existing_scope=True``.
    """
    cleaned = [s.strip() for s in segments if s and s.strip()]
    if not cleaned:
        raise ValueError(
            "segments must contain at least one folder name (for items directly in Looker's "
            "root folder, pass a target folder name or --root-folder)."
        )

    folders = list(existing_folders) if existing_folders is not None else list_all_folders(client)
    index = _index_folders(folders)

    parent_id: str | None = None
    parent_path_lower: str | None = None
    current: dict[str, Any] | None = None

    for seg in cleaned:
        key = (parent_path_lower, seg.lower())
        found = index.get(key)
        if found is None:
            body: dict[str, Any] = {"name": seg, "scope": scope}
            if parent_id:
                body["parentFolderId"] = parent_id
            found = client.json("POST", "/api/v1/folders", body=body, ok_codes=(200, 201))
            folders.append(found)
            index = _index_folders(folders)
        else:
            existing_scope = str(found.get("scope") or "").lower()
            if (
                scope.lower() == "restricted"
                and existing_scope
                and existing_scope != "restricted"
                and not allow_broader_existing_scope
            ):
                raise RuntimeError(
                    f"Existing Omni folder {found.get('path') or seg!r} has scope={existing_scope!r}, "
                    "which is broader than requested scope='restricted'. Pass allow_broader_existing_scope=True "
                    "or choose a restricted root folder."
                )
        current = found
        parent_id = str(found["id"])
        parent_path_lower = (found.get("path") or "").strip("/").lower() or None

    assert current is not None
    leaf_path = (current.get("path") or "").strip("/")
    return ProvisionedFolder(
        id=str(current["id"]),
        name=str(current.get("name") or cleaned[-1]),
        path=leaf_path,
        scope=str(current.get("scope") or scope),
        url=f"{client.base_url}/f/{leaf_path}" if leaf_path else client.base_url,
    )
