"""Minimal async client for the Proxmox VE and Proxmox Backup Server REST APIs.

Only API tokens are supported (no password/ticket auth). Everything is read with
GET; the only POSTs are guest power actions, which the user has to enable.
"""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp

from .const import KIND_PBS, KIND_PVE

REQUEST_TIMEOUT = 20


class ProxmoxApiError(Exception):
    """Generic API failure."""

    def __init__(self, message: str, reason: str = "") -> None:
        super().__init__(message)
        self.reason = reason


class ProxmoxConnectionError(ProxmoxApiError):
    """Host unreachable / timeout / TLS failure."""


class ProxmoxAuthError(ProxmoxApiError):
    """The token was rejected (wrong id/secret, expired, disabled)."""


class ProxmoxPermissionError(ProxmoxApiError):
    """The token is valid but lacks a privilege for this path."""


def build_auth_header(kind: str, token_id: str, token_secret: str) -> str:
    """Return the Authorization header value for an API token.

    PVE:  PVEAPIToken=USER@REALM!TOKENID=SECRET
    PBS:  PBSAPIToken USER@REALM!TOKENID:SECRET   (same form the official client uses)
    """
    if kind == KIND_PVE:
        return f"PVEAPIToken={token_id}={token_secret}"
    if kind == KIND_PBS:
        return f"PBSAPIToken {token_id}:{token_secret}"
    raise ValueError(f"Unknown server kind {kind!r}")


def _format_host(host: str) -> str:
    host = host.strip()
    for prefix in ("https://", "http://"):
        if host.lower().startswith(prefix):
            host = host[len(prefix) :]
    host = host.rstrip("/")
    # bare IPv6 literal
    if host.count(":") > 1 and not host.startswith("["):
        host = f"[{host}]"
    return host


class ProxmoxClient:
    """Read-only API client for PVE or PBS."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        kind: str,
        host: str,
        port: int,
        token_id: str,
        token_secret: str,
    ) -> None:
        self.kind = kind
        self.host = host
        self._session = session
        self._base = f"https://{_format_host(host)}:{port}/api2/json"
        self._headers = {
            "Authorization": build_auth_header(kind, token_id, token_secret),
            "Accept": "application/json",
        }

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """GET a path (e.g. "/cluster/resources") and return the `data` member."""
        return await self._request("GET", path, params)

    async def post(self, path: str, data: dict[str, Any] | None = None) -> Any:
        """POST to a path (power actions only) and return the `data` member.

        API tokens are exempt from Proxmox's CSRF check, so no extra header is
        needed. For guest actions the returned data is the task UPID.
        """
        return await self._request("POST", path, data)

    async def _request(
        self, method: str, path: str, params: dict[str, Any] | None = None
    ) -> Any:
        if params:
            # aiohttp wants str values; booleans as 0/1 like the Proxmox CLI does
            params = {
                k: (int(v) if isinstance(v, bool) else v)
                for k, v in params.items()
                if v is not None
            }
        url = f"{self._base}{path}"
        kwargs: dict[str, Any] = (
            {"params": params} if method == "GET" else {"data": params or {}}
        )
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with self._session.request(
                    method, url, headers=self._headers, **kwargs
                ) as resp:
                    if resp.status == 401:
                        raise ProxmoxAuthError(
                            f"Authentication failed ({resp.status}) for {path}"
                        )
                    if resp.status == 403:
                        raise ProxmoxPermissionError(f"HTTP 403 for {path}")
                    if resp.status >= 400:
                        # Proxmox puts the human-readable error in the reason
                        # phrase, e.g. "500 VM 100 not running"
                        reason = getattr(resp, "reason", "") or ""
                        body = (await resp.text())[:300]
                        raise ProxmoxApiError(
                            f"HTTP {resp.status} {reason} for {path}: {body}",
                            reason=reason,
                        )
                    payload = await resp.json(content_type=None)
        except ProxmoxApiError:
            raise
        except TimeoutError as err:
            raise ProxmoxConnectionError(f"Timeout talking to {self.host}") from err
        except aiohttp.ClientConnectorCertificateError as err:
            raise ProxmoxConnectionError(
                f"TLS certificate verification failed for {self.host}"
            ) from err
        except aiohttp.ClientError as err:
            raise ProxmoxConnectionError(
                f"Error talking to {self.host}: {err}"
            ) from err
        except ValueError as err:  # bad JSON
            raise ProxmoxApiError(f"Invalid JSON from {path}") from err

        if not isinstance(payload, dict):
            raise ProxmoxApiError(f"Unexpected payload from {path}")
        return payload.get("data")
