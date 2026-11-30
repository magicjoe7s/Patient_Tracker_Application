"""Supabase user sessions with private refresh-token persistence."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from icu_patient_tracker.sync.http_gateway import SyncTransportError, _NoRedirect


class TokenStore(Protocol):
    def read(self) -> str | None: ...
    def write(self, token: str) -> None: ...
    def delete(self) -> None: ...


class SignInRequired(RuntimeError):
    """The user must enter their tracker login again."""


@dataclass(frozen=True, slots=True)
class AuthIdentity:
    user_id: str
    email: str


class SupabaseAuth:
    def __init__(self, project_url: str, key: str, store: TokenStore) -> None:
        self.project_url = project_url
        self.key = key
        self.store = store
        self._access = ""
        self._expires_at = 0.0
        self._identity: AuthIdentity | None = None

    def sign_in(self, email: str, password: str) -> AuthIdentity:
        return self._exchange("password", {"email": email.strip(), "password": password})

    @property
    def identity(self) -> AuthIdentity | None:
        return self._identity

    def has_saved_session(self) -> bool:
        """Return whether this OS profile has a remembered refresh token."""
        return bool(self.store.read())

    def access_token(self) -> str:
        if self._access and time.time() < self._expires_at - 60:
            return self._access
        refresh = self.store.read()
        if not refresh:
            raise SignInRequired("Sign in to connect this computer.")
        self._exchange("refresh_token", {"refresh_token": refresh})
        return self._access

    def sign_out(self) -> None:
        self.store.delete()
        self._access = ""
        self._expires_at = 0
        self._identity = None

    def _exchange(self, grant: str, payload: dict[str, str]) -> AuthIdentity:
        request = Request(
            f"{self.project_url}/auth/v1/token?grant_type={grant}",
            data=json.dumps(payload).encode(),
            method="POST",
            headers={"apikey": self.key, "Content-Type": "application/json"},
        )
        try:
            with build_opener(_NoRedirect()).open(request, timeout=10) as response:
                raw = response.read(65537)
        except HTTPError as error:
            if error.code in (400, 401, 403):
                try:
                    details = json.loads(error.read(65536))
                    code = details.get("error_code", details.get("code", ""))
                except (ValueError, OSError, AttributeError):
                    code = ""
                messages = {
                    "invalid_credentials": "Email or password was not accepted.",
                    "email_not_confirmed": "Confirm your tracker email before signing in.",
                    "refresh_token_not_found": "Saved login expired. Enter your password again.",
                    "refresh_token_already_used": "Saved login invalid. Enter your password again.",
                    "session_not_found": "Session ended. Enter your password again.",
                }
                raise SignInRequired(
                    messages.get(code, "Tracker login was not accepted. Please sign in again.")
                ) from None
            raise SyncTransportError(
                f"Supabase sign-in is unavailable (HTTP {error.code}). Try again later."
            ) from None
        except (URLError, TimeoutError, OSError):
            raise SyncTransportError(
                "Cannot reach Supabase for sign-in. Check this computer's connection; "
                "your local work remains saved."
            ) from None
        if len(raw) > 65536:
            raise SyncTransportError("Supabase returned an oversized sign-in response.")
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as error:
            raise SyncTransportError("Supabase returned an invalid sign-in response.") from error
        if not isinstance(data, dict):
            raise SyncTransportError("Supabase returned an invalid sign-in response.")
        user = data.get("user")
        if not isinstance(user, dict):
            raise SyncTransportError("Supabase returned an incomplete sign-in response.")
        user_id = user.get("id")
        email = user.get("email", "")
        if not isinstance(user_id, str) or not user_id:
            raise SyncTransportError("Supabase returned an incomplete sign-in response.")
        if not isinstance(email, str):
            email = ""
        access, refresh = data.get("access_token"), data.get("refresh_token")
        if not isinstance(access, str) or not isinstance(refresh, str) or not access or not refresh:
            raise SyncTransportError("Supabase returned an incomplete sign-in response.")
        self.store.write(refresh)
        self._access = access
        self._expires_at = time.time() + int(data.get("expires_in", 3600))
        self._identity = AuthIdentity(user_id=user_id, email=email)
        return self._identity
