"""Supabase hosted RPC adapter for the existing desktop sync coordinator."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, build_opener
from uuid import UUID

from icu_patient_tracker.sync.contracts import AccountBootstrap, AccountDevice
from icu_patient_tracker.sync.http_gateway import (
    HttpSyncGateway,
    SyncTransportError,
    _NoRedirect,
)


class SupabaseAccountGateway:
    """Authenticated account enrollment and device-management RPCs."""

    def __init__(
        self,
        project_url: str,
        *,
        publishable_key: str,
        access_token_provider: Callable[[], str],
        timeout_seconds: float = 10.0,
    ) -> None:
        _validate_connection(project_url, publishable_key)
        self._base_url = project_url.rstrip("/")
        self._publishable_key = publishable_key
        self._access_token_provider = access_token_provider
        self._timeout_seconds = timeout_seconds

    def bootstrap(self, device_id: UUID, label: str) -> AccountBootstrap:
        normalized_label = " ".join(label.split())[:100]
        if not normalized_label:
            raise ValueError("Device label must not be empty.")
        payload = self._rpc(
            "icu_sync_bootstrap",
            {"p_device_id": str(device_id), "p_label": normalized_label},
        )
        status = payload.get("device_status")
        if status not in {"active", "revoked"}:
            raise SyncTransportError("Supabase returned an invalid account bootstrap response.")
        return AccountBootstrap(
            user_id=_uuid_text(payload, "user_id"),
            workspace_id=_uuid_text(payload, "workspace_id"),
            device_id=_uuid_text(payload, "device_id"),
            device_status=status,
        )

    def devices(self, workspace_id: UUID) -> tuple[AccountDevice, ...]:
        payload = self._rpc("icu_sync_list_devices", {"p_workspace_id": str(workspace_id)})
        raw_devices = payload.get("devices")
        if not isinstance(raw_devices, list):
            raise SyncTransportError("Supabase returned an invalid device list.")
        result: list[AccountDevice] = []
        for value in raw_devices:
            if not isinstance(value, dict):
                raise SyncTransportError("Supabase returned an invalid device list.")
            label = value.get("label")
            if not isinstance(label, str) or not label:
                raise SyncTransportError("Supabase returned an invalid device label.")
            result.append(
                AccountDevice(
                    device_id=_uuid_text(value, "device_id"),
                    label=label,
                    created_at=_required_timestamp(value, "created_at"),
                    last_seen_at=_required_timestamp(value, "last_seen_at"),
                    revoked_at=_timestamp(value, "revoked_at", optional=True),
                )
            )
        return tuple(result)

    def revoke(self, workspace_id: UUID, device_id: UUID) -> None:
        payload = self._rpc(
            "icu_sync_revoke_device",
            {"p_workspace_id": str(workspace_id), "p_device_id": str(device_id)},
        )
        if payload.get("revoked") is not True:
            raise SyncTransportError("Supabase did not confirm device revocation.")

    def _rpc(self, function: str, arguments: dict[str, object]) -> dict[str, object]:
        return _rpc_request(
            self._base_url,
            self._publishable_key,
            self._access_token_provider,
            self._timeout_seconds,
            function,
            arguments,
        )


class SupabaseSyncGateway(HttpSyncGateway):
    """Use a publishable key and a signed-in user's short-lived access token.

    The token provider owns refresh and secure credential storage. Never pass a
    service-role key: server membership and device checks use the user's JWT.
    This adapter does not enable automatic clinical queuing or start UI networking.
    """

    def __init__(
        self,
        project_url: str,
        *,
        publishable_key: str,
        access_token_provider: Callable[[], str],
        workspace_id: UUID,
        device_id: UUID,
        timeout_seconds: float = 10.0,
    ) -> None:
        _validate_connection(project_url, publishable_key)
        super().__init__(project_url, timeout_seconds=timeout_seconds)
        self._publishable_key = publishable_key
        self._access_token_provider = access_token_provider
        self._workspace_id = str(workspace_id)
        self._device_id = str(device_id)

    def _request(
        self, method: str, path: str, payload: dict[str, object] | None = None
    ) -> dict[str, object]:
        if method == "GET" and path == "/health":
            self._rpc("icu_sync_pull", self._pull_arguments(0, 1))
            return {"status": "ok", "api_version": 1, "mode": "supabase"}
        if method == "POST" and path == "/v1/sync/push" and payload is not None:
            if (payload.get("workspace_id"), payload.get("device_id")) != (
                self._workspace_id,
                self._device_id,
            ):
                raise SyncTransportError("Sync request does not match this paired device.")
            return self._rpc("icu_sync_push", {"p_request": payload})
        if method == "GET" and path.startswith("/v1/sync/changes?"):
            query = parse_qs(urlsplit(path).query)
            if query.get("workspace_id") != [self._workspace_id]:
                raise SyncTransportError("Sync request does not match this workspace.")
            return self._rpc(
                "icu_sync_pull",
                self._pull_arguments(int(query["after"][0]), int(query["limit"][0])),
            )
        raise SyncTransportError("Unsupported Supabase sync request.")

    def _pull_arguments(self, after: int, limit: int) -> dict[str, object]:
        if after < 0 or not 1 <= limit <= 100:
            raise ValueError("Invalid sync cursor or page size.")
        return {
            "p_workspace_id": self._workspace_id,
            "p_device_id": self._device_id,
            "p_after": after,
            "p_limit": limit,
        }

    def _rpc(self, function: str, arguments: dict[str, object]) -> dict[str, object]:
        return _rpc_request(
            self._base_url,
            self._publishable_key,
            self._access_token_provider,
            self._timeout_seconds,
            function,
            arguments,
        )


def _validate_connection(project_url: str, publishable_key: str) -> None:
    parsed = urlsplit(project_url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or not parsed.hostname.endswith(".supabase.co")
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in (None, 443)
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Use the HTTPS Supabase project URL without a path or credentials.")
    if not publishable_key.startswith("sb_publishable_") or any(
        character.isspace() for character in publishable_key
    ):
        raise ValueError("Use a Supabase publishable key, not a secret or service-role key.")


def _rpc_request(
    base_url: str,
    publishable_key: str,
    access_token_provider: Callable[[], str],
    timeout_seconds: float,
    function: str,
    arguments: dict[str, object],
) -> dict[str, object]:
    token = access_token_provider()
    if not token or len(token) > 16384 or any(c.isspace() for c in token):
        raise SyncTransportError("Sign in to the tracker before syncing.")
    body = json.dumps(arguments, allow_nan=False, separators=(",", ":")).encode()
    if len(body) > 1_048_576:
        raise SyncTransportError("Sync request exceeds the supported batch size.")
    request = Request(
        f"{base_url}/rest/v1/rpc/{function}",
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "apikey": publishable_key,
            "Authorization": f"Bearer {token}",
        },
    )
    try:
        with build_opener(_NoRedirect()).open(request, timeout=timeout_seconds) as response:
            raw = response.read(16_777_217)
    except HTTPError as error:
        error_code = ""
        try:
            details = json.loads(error.read(8192))
            if isinstance(details, dict):
                candidate = details.get("code", "")
                if isinstance(candidate, str) and re.fullmatch(r"[A-Z0-9]{3,12}", candidate):
                    error_code = candidate
        except (OSError, ValueError, AttributeError):
            pass
        if error.code in (401, 403):
            raise SyncTransportError(
                f"Tracker login or device authorization was rejected (HTTP {error.code}). "
                "Sign in again or review this account's authorized devices."
            ) from error
        if error_code == "PGRST202":
            raise SyncTransportError(
                f"Supabase could not find the sync function (HTTP {error.code}, PGRST202). "
                "The server sync setup needs repair."
            ) from error
        if error_code == "54000":
            raise SyncTransportError(
                "This account already has 10 active devices. Revoke one before adding another."
            ) from error
        if error.code == 429:
            raise SyncTransportError(
                "Supabase is rate-limiting sync (HTTP 429). Try later."
            ) from error
        if error.code >= 500:
            raise SyncTransportError(
                f"Supabase reported a server error (HTTP {error.code}). Try later."
            ) from error
        code_suffix = f", code {error_code}" if error_code else ""
        raise SyncTransportError(
            f"Supabase rejected the sync request (HTTP {error.code}{code_suffix}). "
            "Local changes remain saved."
        ) from error
    except (URLError, TimeoutError, OSError) as error:
        raise SyncTransportError(
            "Supabase sync is unavailable; local changes remain queued."
        ) from error
    if len(raw) > 16_777_216:
        raise SyncTransportError("Supabase sync response is too large.")
    try:
        decoded = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as error:
        raise SyncTransportError("Supabase returned an invalid sync response.") from error
    if not isinstance(decoded, dict):
        raise SyncTransportError("Supabase returned an invalid sync response.")
    return decoded


def _uuid_text(value: dict[str, object], key: str) -> str:
    candidate = value.get(key)
    if not isinstance(candidate, str):
        raise SyncTransportError("Supabase returned an invalid account response.")
    try:
        return str(UUID(candidate))
    except ValueError as error:
        raise SyncTransportError("Supabase returned an invalid account response.") from error


def _timestamp(value: dict[str, object], key: str, *, optional: bool = False) -> datetime | None:
    candidate = value.get(key)
    if candidate is None and optional:
        return None
    if not isinstance(candidate, str):
        raise SyncTransportError("Supabase returned an invalid device timestamp.")
    try:
        return datetime.fromisoformat(candidate.replace("Z", "+00:00"))
    except ValueError as error:
        raise SyncTransportError("Supabase returned an invalid device timestamp.") from error


def _required_timestamp(value: dict[str, object], key: str) -> datetime:
    timestamp = _timestamp(value, key)
    if timestamp is None:  # Defensive for static typing; optional=False rejects null.
        raise SyncTransportError("Supabase returned an invalid device timestamp.")
    return timestamp
