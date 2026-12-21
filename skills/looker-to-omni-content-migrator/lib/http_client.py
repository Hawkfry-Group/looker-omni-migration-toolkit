"""Stdlib HTTP client with automatic HTTP 429 backoff, safe retries, and API auth helpers.

Credentials are read from environment variables and never logged or written to disk.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any


IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "PUT", "DELETE", "OPTIONS"})


@dataclass(frozen=True)
class RetryConfig:
    max_attempts: int = 5
    base_backoff_seconds: float = 15.0
    pace_seconds: float = 0.4
    timeout_seconds: float = 120.0


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Strip Authorization headers if a redirect ever crosses hosts or schemes."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            old_parts = urllib.parse.urlsplit(req.full_url)
            new_parts = urllib.parse.urlsplit(new_req.full_url)
            if (old_parts.scheme, old_parts.netloc) != (new_parts.scheme, new_parts.netloc):
                new_req.remove_header("Authorization")
        return new_req


_OPENER = urllib.request.build_opener(_SafeRedirectHandler())


def request_raw(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: Any | None = None,
    form_data: dict[str, str] | None = None,
    binary: bool = False,
    retry: RetryConfig | None = None,
) -> tuple[int, bytes | str]:
    """Execute an HTTP request with HTTP 429 backoff and safe retries for idempotent calls.

    Non-idempotent POST requests are NEVER retried on 5xx or transport errors after
    submission to avoid creating duplicate documents or folders.
    """
    cfg = retry or RetryConfig()
    verb = method.upper()
    is_idempotent = verb in IDEMPOTENT_METHODS
    hdrs = dict(headers or {})
    data: bytes | None = None
    if body is not None and form_data is not None:
        raise ValueError("Pass only one of body or form_data")
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    elif form_data is not None:
        data = urllib.parse.urlencode(form_data).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")

    last_code = 0
    last_payload: bytes = b""
    for attempt in range(cfg.max_attempts):
        if cfg.pace_seconds > 0 and attempt == 0:
            time.sleep(cfg.pace_seconds)
        req = urllib.request.Request(url, data=data, method=verb, headers=hdrs)
        try:
            with _OPENER.open(req, timeout=cfg.timeout_seconds) as resp:
                raw = resp.read()
                return resp.status, (raw if binary else raw.decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            last_code = exc.code
            last_payload = exc.read()
            if exc.code == 429 and attempt < cfg.max_attempts - 1:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                wait = float(retry_after) if (retry_after and retry_after.isdigit()) else cfg.base_backoff_seconds * (attempt + 1)
                time.sleep(wait)
                continue
            if is_idempotent and exc.code in (502, 503, 504) and attempt < cfg.max_attempts - 1:
                time.sleep(2.0 * (attempt + 1))
                continue
            return last_code, (last_payload if binary else last_payload.decode("utf-8", "replace"))
        except (urllib.error.URLError, TimeoutError, ConnectionResetError):
            if is_idempotent and attempt < cfg.max_attempts - 1:
                time.sleep(2.0 * (attempt + 1))
                continue
            raise
    return last_code, (last_payload if binary else last_payload.decode("utf-8", "replace"))


class OmniClient:
    """Thin client for the Omni v1/v2 REST APIs."""

    def __init__(self, base_url: str, api_token: str, retry: RetryConfig | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = api_token
        self.retry = retry or RetryConfig()

    @classmethod
    def from_env(cls, retry: RetryConfig | None = None) -> "OmniClient":
        base_url = os.environ.get("OMNI_BASE_URL", "").strip()
        token = (os.environ.get("OMNI_API_KEY") or os.environ.get("OMNI_API_TOKEN") or "").strip()
        if not base_url or not token:
            raise RuntimeError("Set OMNI_BASE_URL and OMNI_API_KEY (or OMNI_API_TOKEN) in the environment.")
        return cls(base_url, token, retry=retry)

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    def request(self, method: str, path: str, *, body: Any | None = None, binary: bool = False) -> tuple[int, bytes | str]:
        url = f"{self.base_url}{path}" if path.startswith("/") else f"{self.base_url}/{path}"
        return request_raw(method, url, headers=self._headers, body=body, binary=binary, retry=self.retry)

    def json(self, method: str, path: str, *, body: Any | None = None, ok_codes: tuple[int, ...] = (200,)) -> Any:
        code, payload = self.request(method, path, body=body, binary=False)
        if code not in ok_codes:
            raise RuntimeError(f"Omni {method} {path} failed (HTTP {code}): {str(payload)[:600]}")
        return json.loads(str(payload))


class LookerClient:
    """Thin read-only client for the Looker 4.0 REST API."""

    def __init__(self, base_url: str, access_token: str, retry: RetryConfig | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = access_token
        self.retry = retry or RetryConfig(pace_seconds=0.2, timeout_seconds=180.0)

    @classmethod
    def from_env(cls, retry: RetryConfig | None = None) -> "LookerClient":
        base_url = os.environ.get("LOOKERSDK_BASE_URL", "").strip().rstrip("/")
        client_id = os.environ.get("LOOKERSDK_CLIENT_ID", "").strip()
        client_secret = os.environ.get("LOOKERSDK_CLIENT_SECRET", "").strip()
        if not base_url or not client_id or not client_secret:
            raise RuntimeError("Set LOOKERSDK_BASE_URL, LOOKERSDK_CLIENT_ID, and LOOKERSDK_CLIENT_SECRET.")
        code, txt = request_raw(
            "POST",
            f"{base_url}/api/4.0/login",
            form_data={"client_id": client_id, "client_secret": client_secret},
            retry=RetryConfig(pace_seconds=0.0),
        )
        if code != 200:
            raise RuntimeError(f"Looker login failed (HTTP {code}): {str(txt)[:400]}")
        token = json.loads(str(txt))["access_token"]
        return cls(base_url, token, retry=retry)

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"token {self._token}"}

    def request(self, method: str, path: str, *, body: Any | None = None, binary: bool = False) -> tuple[int, bytes | str]:
        url = f"{self.base_url}/api/4.0{path}" if path.startswith("/") else f"{self.base_url}/api/4.0/{path}"
        return request_raw(method, url, headers=self._headers, body=body, binary=binary, retry=self.retry)

    def json(self, method: str, path: str, *, body: Any | None = None, ok_codes: tuple[int, ...] = (200,)) -> Any:
        code, payload = self.request(method, path, body=body, binary=False)
        if code not in ok_codes:
            raise RuntimeError(f"Looker {method} {path} failed (HTTP {code}): {str(payload)[:600]}")
        return json.loads(str(payload))
