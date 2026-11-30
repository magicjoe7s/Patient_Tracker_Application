"""Session renewal persists only tokens and reports the authenticated identity."""

import json
from io import BytesIO
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import pytest

from icu_patient_tracker.sync.supabase_auth import SignInRequired, SupabaseAuth


def test_rejected_login_explains_reason_without_echoing_server_body():
    store = MagicMock()
    auth = SupabaseAuth("https://example.supabase.co", "public-key", store)
    error = HTTPError(
        "https://example.supabase.co", 400, "Bad request", {},
        BytesIO(b'{"error_code":"email_not_confirmed","message":"private details"}'),
    )
    with patch("icu_patient_tracker.sync.supabase_auth.build_opener") as opener:
        opener.return_value.open.side_effect = error
        with pytest.raises(SignInRequired, match="Confirm your tracker email") as caught:
            auth.sign_in("test@example.test", "test-password")
    assert "private details" not in str(caught.value)
    store.write.assert_not_called()


def test_signin_refresh_and_local_signout():
    store = MagicMock()
    auth = SupabaseAuth("https://example.supabase.co", "public-key", store)
    response = MagicMock()
    response.read.return_value = json.dumps(
        {
            "user": {"id": "owner", "email": "test@example.test"},
            "access_token": "access",
            "refresh_token": "refresh",
            "expires_in": 3600,
        }
    ).encode()
    with patch("icu_patient_tracker.sync.supabase_auth.build_opener") as opener:
        opener.return_value.open.return_value.__enter__.return_value = response
        identity = auth.sign_in("test@example.test", "test-password")
        assert identity.user_id == "owner"
        assert identity.email == "test@example.test"
        store.write.assert_called_once_with("refresh")
        assert auth.access_token() == "access"
        assert opener.return_value.open.call_count == 1
        auth._expires_at = 0
        store.read.return_value = "refresh"
        assert auth.access_token() == "access"
        request = opener.return_value.open.call_args.args[0]
        assert json.loads(request.data) == {"refresh_token": "refresh"}
    auth.sign_out()
    store.delete.assert_called_once()
    assert auth._access == ""


def test_any_invited_account_identity_is_accepted():
    store = MagicMock()
    auth = SupabaseAuth("https://example.supabase.co", "public-key", store)
    response = MagicMock()
    response.read.return_value = (
        b'{"user":{"id":"someone-else","email":"other@example.test"},'
        b'"access_token":"access","refresh_token":"refresh","expires_in":3600}'
    )
    with patch("icu_patient_tracker.sync.supabase_auth.build_opener") as opener:
        opener.return_value.open.return_value.__enter__.return_value = response
        identity = auth.sign_in("other@example.test", "test-password")
    assert identity.user_id == "someone-else"
    store.write.assert_called_once_with("refresh")
