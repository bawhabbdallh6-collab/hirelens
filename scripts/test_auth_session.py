"""Offline unit tests for HireLens Auth session handling.

All Supabase clients and responses are fakes. This script performs no network,
database, Gmail, Gemini, Streamlit-server, or filesystem writes.
"""
from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import auth_client  # noqa: E402


SUPABASE_SETTINGS = auth_client.AuthSettings(
    provider="supabase",
    supabase_url="https://example.supabase.co",
    public_key="public-test-key",
    legacy_username="",
    legacy_password="",
)
LEGACY_SETTINGS = auth_client.AuthSettings(
    provider="legacy",
    supabase_url="https://example.supabase.co",
    public_key="public-test-key",
    legacy_username="legacy-user",
    legacy_password="legacy-password",
)


def auth_response(access="access-new", refresh="refresh-new", expires_at=5000,
                  user_id="user-1", email="User@Example.com"):
    user = SimpleNamespace(id=user_id, email=email)
    session = SimpleNamespace(
        access_token=access,
        refresh_token=refresh,
        expires_at=expires_at,
        expires_in=3600,
        user=user,
    )
    return SimpleNamespace(session=session, user=user)


class FakeAuth:
    def __init__(self, *, sign_in_result=None, sign_in_error=None,
                 refresh_result=None, refresh_error=None, sign_out_error=None,
                 set_session_error=None, events=None):
        self.sign_in_result = sign_in_result or auth_response()
        self.sign_in_error = sign_in_error
        self.refresh_result = refresh_result or auth_response()
        self.refresh_error = refresh_error
        self.sign_out_error = sign_out_error
        self.set_session_error = set_session_error
        self.events = events if events is not None else []
        self.current_result = self.refresh_result
        self.sign_in_calls = []
        self.refresh_calls = []
        self.set_session_calls = []
        self.sign_out_calls = 0

    def sign_in_with_password(self, credentials):
        self.sign_in_calls.append(dict(credentials))
        self.events.append(("sign_in",))
        if self.sign_in_error:
            raise self.sign_in_error
        self.current_result = self.sign_in_result
        return self.sign_in_result

    def refresh_session(self, refresh_token):
        self.refresh_calls.append(refresh_token)
        self.events.append(("refresh", refresh_token))
        if self.refresh_error:
            raise self.refresh_error
        self.current_result = self.refresh_result
        return self.refresh_result

    def set_session(self, access_token, refresh_token):
        self.set_session_calls.append((access_token, refresh_token))
        self.events.append(("set_session", access_token, refresh_token))
        if self.set_session_error:
            raise self.set_session_error
        base = self.current_result
        return auth_response(
            access=access_token,
            refresh=refresh_token,
            expires_at=base.session.expires_at,
            user_id=base.user.id,
            email=base.user.email,
        )

    def sign_out(self):
        self.sign_out_calls += 1
        self.events.append(("sign_out",))
        if self.sign_out_error:
            raise self.sign_out_error


class FakeClient:
    def __init__(self, auth, *, profile_rows=None, profile_error=None,
                 events=None):
        self.auth = auth
        self.profile_rows = [] if profile_rows is None else profile_rows
        self.profile_error = profile_error
        self.events = events if events is not None else auth.events
        self.table_calls = []
        self.last_query = None

    def table(self, name):
        self.table_calls.append(name)
        self.events.append(("table", name))
        self.last_query = FakeProfileQuery(self)
        return self.last_query


class FakeProfileQuery:
    def __init__(self, client):
        self.client = client
        self.selected = None
        self.filter = None
        self.limit_value = None

    def select(self, columns):
        self.selected = columns
        return self

    def eq(self, column, value):
        self.filter = (column, value)
        return self

    def limit(self, value):
        self.limit_value = value
        return self

    def execute(self):
        self.client.events.append(("profile_execute",))
        if not self.client.auth.set_session_calls:
            raise RuntimeError("FAKE_PROFILE_WITHOUT_SESSION")
        if self.client.profile_error:
            raise self.client.profile_error
        return SimpleNamespace(data=self.client.profile_rows)


class FakeFactory:
    def __init__(self, client):
        self.client = client
        self.calls = []

    def __call__(self, url, key):
        self.calls.append((url, key))
        return self.client


def active_profile(_client, _user_id):
    return {"full_name": "Test Recruiter", "role": "recruiter", "is_active": True}


def valid_state(expires_at=5000, checked_at=1000):
    state = {
        "authenticated": True,
        "auth_session_version": auth_client.AUTH_SESSION_VERSION,
        "auth_session_provider": "supabase",
        "auth_user_id": "user-1",
        "auth_email": "us***@example.com",
        "access_token": "access-old",
        "refresh_token": "refresh-old",
        "expires_at": expires_at,
        "auth_role": "recruiter",
        "auth_full_name": "Test Recruiter",
        "auth_is_active": True,
        "auth_profile_status": "loaded",
    }
    if checked_at is not None:
        state["auth_profile_checked_at"] = checked_at
    return state


class AuthSessionTests(unittest.TestCase):
    def test_01_normalizes_email(self):
        self.assertEqual(auth_client.normalize_email("  User@Example.COM  "),
                         "user@example.com")

    def test_02_rejects_empty_email_without_client_call(self):
        factory = FakeFactory(FakeClient(FakeAuth()))
        result = auth_client.sign_in(
            " ", "secret", {}, settings=SUPABASE_SETTINGS,
            client_factory=factory, now=1000)
        self.assertEqual(result["status"], "validation_error")
        self.assertEqual(factory.calls, [])

    def test_03_rejects_empty_password_without_client_call(self):
        factory = FakeFactory(FakeClient(FakeAuth()))
        result = auth_client.sign_in(
            "user@example.com", "", {}, settings=SUPABASE_SETTINGS,
            client_factory=factory, now=1000)
        self.assertEqual(result["status"], "validation_error")
        self.assertEqual(factory.calls, [])

    def test_04_success_stores_only_allowlisted_auth_keys(self):
        state = {}
        fake_auth = FakeAuth(sign_in_result=auth_response())
        result = auth_client.sign_in(
            " User@Example.com ", "secret", state,
            settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(fake_auth)),
            profile_loader=active_profile,
            now=1000,
        )
        self.assertTrue(result["ok"])
        self.assertTrue(state["authenticated"])
        self.assertTrue(set(state).issubset(auth_client.AUTH_SESSION_KEYS))
        self.assertNotIn("password", state)
        self.assertNotIn("client", state)
        self.assertNotIn("service_role", state)

    def test_05_sign_in_uses_normalized_email_and_password_api(self):
        fake_auth = FakeAuth()
        auth_client.sign_in(
            " User@Example.COM ", "secret", {}, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(fake_auth)),
            profile_loader=active_profile, now=1000)
        self.assertEqual(fake_auth.sign_in_calls, [{
            "email": "user@example.com", "password": "secret"}])

    def test_06_failed_sign_in_has_generic_message_and_safe_result(self):
        raw_error = "raw Supabase invalid_credentials detail"
        result = auth_client.sign_in(
            "user@example.com", "secret", {}, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(FakeAuth(
                sign_in_error=RuntimeError(raw_error)))), now=1000)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "invalid_credentials")
        self.assertEqual(auth_client.LOGIN_FAILURE_MESSAGE,
                         "تعذر تسجيل الدخول. تحقق من البريد الإلكتروني وكلمة المرور.")
        self.assertNotIn(raw_error, repr(result))

    def test_07_password_never_appears_in_state_result_or_output(self):
        password = "Never-Log-This-Password"
        state = {}
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = auth_client.sign_in(
                "user@example.com", password, state, settings=SUPABASE_SETTINGS,
                client_factory=FakeFactory(FakeClient(FakeAuth(
                    sign_in_error=RuntimeError(password)))), now=1000)
        self.assertNotIn(password, repr(state))
        self.assertNotIn(password, repr(result))
        self.assertNotIn(password, output.getvalue())

    def test_08_expired_session_triggers_refresh(self):
        state = valid_state(expires_at=900)
        fake_auth = FakeAuth(refresh_result=auth_response(expires_at=5000))
        result = auth_client.restore_session(
            state, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(fake_auth)),
            profile_loader=active_profile, now=1000)
        self.assertTrue(result["ok"])
        self.assertEqual(fake_auth.refresh_calls, ["refresh-old"])

    def test_09_near_expiry_session_triggers_refresh_once(self):
        state = valid_state(expires_at=1050)
        fake_auth = FakeAuth(refresh_result=auth_response(expires_at=5000))
        auth_client.restore_session(
            state, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(fake_auth)),
            profile_loader=active_profile, now=1000)
        self.assertEqual(len(fake_auth.refresh_calls), 1)

    def test_10_successful_refresh_replaces_both_tokens(self):
        state = valid_state(expires_at=900)
        fake_auth = FakeAuth(refresh_result=auth_response(
            access="access-replaced", refresh="refresh-replaced", expires_at=6000))
        result = auth_client.refresh_auth_session(
            state, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(fake_auth)),
            profile_loader=active_profile, now=1000)
        self.assertTrue(result["ok"])
        self.assertEqual(state["access_token"], "access-replaced")
        self.assertEqual(state["refresh_token"], "refresh-replaced")
        self.assertEqual(state["expires_at"], 6000)
        self.assertEqual(fake_auth.set_session_calls, [
            ("access-replaced", "refresh-replaced")])

    def test_11_failed_refresh_clears_entire_auth_session(self):
        state = valid_state(expires_at=900)
        result = auth_client.refresh_auth_session(
            state, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(FakeAuth(
                refresh_error=RuntimeError("raw refresh failure")))), now=1000)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "session_expired")
        self.assertFalse(any(key in state for key in auth_client.AUTH_SESSION_KEYS))

    def test_12_sign_out_clears_auth_even_when_api_fails(self):
        state = {**valid_state(), "page": "الوظائف"}
        fake_auth = FakeAuth(sign_out_error=RuntimeError("network failure"))
        result = auth_client.sign_out(
            state, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(fake_auth)))
        self.assertTrue(result["ok"])
        self.assertFalse(result["remote_ok"])
        self.assertFalse(any(key in state for key in auth_client.AUTH_SESSION_KEYS))
        self.assertEqual(state["page"], "الوظائف")

    def test_13_inactive_user_is_denied_and_tokens_are_removed(self):
        state = {}
        result = auth_client.sign_in(
            "user@example.com", "secret", state, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(FakeAuth())),
            profile_loader=lambda _client, _uid: {
                "role": "viewer", "is_active": False}, now=1000)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "inactive")
        self.assertFalse(state.get("authenticated"))
        self.assertNotIn("access_token", state)

    def test_14_missing_profile_fails_closed_without_viewer_fallback(self):
        state = {}
        result = auth_client.sign_in(
            "user@example.com", "secret", state, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(FakeAuth())),
            profile_loader=lambda _client, _uid: None, now=1000)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "profile_missing")
        self.assertTrue(state["authenticated"])
        self.assertEqual(state["auth_profile_status"], "profile_missing")
        self.assertIsNone(state["auth_role"])
        self.assertNotEqual(state["auth_role"], "viewer")
        self.assertFalse(auth_client.is_authenticated(
            state, settings=SUPABASE_SETTINGS, now=1000))

    def test_15_invalid_role_is_profile_error_without_viewer_fallback(self):
        state = {}
        result = auth_client.sign_in(
            "user@example.com", "secret", state, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(FakeAuth())),
            profile_loader=lambda _client, _uid: {
                "role": "owner-from-metadata", "is_active": True}, now=1000)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "profile_error")
        self.assertEqual(state["auth_profile_status"], "profile_error")
        self.assertIsNone(state["auth_role"])

    def test_16_legacy_provider_never_builds_supabase_client(self):
        state = {}

        def forbidden_factory(_url, _key):
            self.fail("legacy provider must not create Supabase Auth client")

        result = auth_client.sign_in(
            "legacy-user", "legacy-password", state,
            settings=LEGACY_SETTINGS, client_factory=forbidden_factory, now=1000)
        self.assertTrue(result["ok"])
        self.assertEqual(state["auth_session_provider"], "legacy")
        self.assertEqual(state["auth_role"], "owner")
        self.assertEqual(state["auth_profile_status"], "legacy")
        self.assertEqual(
            state["auth_session_version"], auth_client.AUTH_SESSION_VERSION)
        self.assertNotIn("access_token", state)

    def test_17_tokens_are_not_returned_by_current_user_or_results(self):
        state = valid_state()
        current = auth_client.get_current_user(state)
        self.assertNotIn("access_token", current)
        self.assertNotIn("refresh_token", current)
        self.assertNotIn("access-old", repr(current))
        gate = auth_client.restore_session(
            state, settings=SUPABASE_SETTINGS, now=1000)
        self.assertNotIn("access_token", gate)
        self.assertNotIn("refresh_token", gate)

    def test_18_missing_public_key_returns_safe_config_error(self):
        settings = auth_client.AuthSettings(
            provider="supabase", supabase_url="https://example.supabase.co",
            public_key="", legacy_username="", legacy_password="")
        result = auth_client.sign_in(
            "user@example.com", "secret", {}, settings=settings, now=1000)
        self.assertEqual(result["status"], "config_error")
        self.assertEqual(result["error_code"], "SUPABASE_AUTH_CONFIG_MISSING")
        self.assertNotIn("public-test-key", repr(result))

    def test_19_auth_gate_prevents_protected_loader_when_logged_out(self):
        state = {}
        loaded = []
        gate = auth_client.restore_session(
            state, settings=SUPABASE_SETTINGS, now=1000)
        if gate.get("ok") and auth_client.is_authenticated(
                state, settings=SUPABASE_SETTINGS, now=1000):
            loaded.append("internal-data")
        self.assertFalse(gate["ok"])
        self.assertEqual(loaded, [])

    def test_20_raw_refresh_exception_is_not_exposed(self):
        raw_error = "raw token server response"
        state = valid_state(expires_at=900)
        result = auth_client.restore_session(
            state, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(FakeAuth(
                refresh_error=RuntimeError(raw_error)))), now=1000)
        self.assertNotIn(raw_error, repr(result))
        self.assertEqual(result.get("error_code"), "AUTH_SESSION_EXPIRED")

    def test_21_provider_switch_invalidates_old_session(self):
        state = {
            "authenticated": True,
            "auth_session_provider": "legacy",
            "auth_email": "le***",
        }
        result = auth_client.restore_session(
            state, settings=SUPABASE_SETTINGS, now=1000)
        self.assertFalse(result["ok"])
        self.assertFalse(state.get("authenticated"))

    def test_22_repeated_failed_login_is_throttled_without_sleep(self):
        state = {}
        fake_auth = FakeAuth(sign_in_error=RuntimeError("failure"))
        factory = FakeFactory(FakeClient(fake_auth))
        first = auth_client.sign_in(
            "user@example.com", "secret", state, settings=SUPABASE_SETTINGS,
            client_factory=factory, now=1000)
        second = auth_client.sign_in(
            "user@example.com", "secret", state, settings=SUPABASE_SETTINGS,
            client_factory=factory, now=1000.5)
        self.assertEqual(first["status"], "invalid_credentials")
        self.assertEqual(second["status"], "rate_limited")
        self.assertEqual(len(fake_auth.sign_in_calls), 1)

    def test_23_owner_profile_is_stored_as_owner(self):
        state = {}
        result = auth_client.sign_in(
            "user@example.com", "secret", state, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(FakeAuth())),
            profile_loader=lambda _client, _uid: {
                "full_name": "Abdullah", "role": "owner", "is_active": True},
            now=1000,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "loaded")
        self.assertEqual(state["auth_role"], "owner")
        self.assertEqual(state["auth_full_name"], "Abdullah")
        self.assertIs(state["auth_is_active"], True)
        self.assertEqual(state["auth_profile_status"], "loaded")

    def test_24_uppercase_owner_is_normalized(self):
        state = {}
        result = auth_client.sign_in(
            "user@example.com", "secret", state, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(FakeAuth())),
            profile_loader=lambda _client, _uid: {
                "full_name": "Abdullah", "role": "  OWNER  ",
                "is_active": True},
            now=1000,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(state["auth_role"], "owner")
        self.assertEqual(state["auth_profile_status"], "loaded")

    def test_25_rls_failure_is_profile_error_without_viewer(self):
        raw_error = "raw RLS policy response"
        fake_auth = FakeAuth()
        client = FakeClient(
            fake_auth, profile_error=RuntimeError(raw_error))
        state = {}
        result = auth_client.sign_in(
            "user@example.com", "secret", state, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(client), now=1000)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "profile_error")
        self.assertEqual(state["auth_profile_status"], "profile_error")
        self.assertIsNone(state["auth_role"])
        self.assertNotIn(raw_error, repr(result))

    def test_32_old_unversioned_session_is_rejected_without_promotion(self):
        state = valid_state()
        state.pop("auth_session_version")
        result = auth_client.restore_session(
            state, settings=SUPABASE_SETTINGS, now=1000)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "unauthenticated")
        self.assertFalse(state.get("authenticated"))

    def test_33_valid_legacy_login_is_authenticated_as_owner(self):
        state = {}
        result = auth_client.sign_in(
            "legacy-user", "legacy-password", state,
            settings=LEGACY_SETTINGS, now=1000)
        self.assertTrue(result["ok"])
        self.assertTrue(auth_client.is_authenticated(
            state, settings=LEGACY_SETTINGS, now=1000))
        self.assertEqual(auth_client.get_current_user(state)["role"], "owner")

    def test_34_forged_legacy_state_without_version_is_rejected(self):
        state = {
            "authenticated": True,
            "auth_session_provider": "legacy",
            "auth_role": "owner",
            "auth_profile_status": "legacy",
            "auth_is_active": True,
        }
        self.assertFalse(auth_client.is_authenticated(
            state, settings=LEGACY_SETTINGS, now=1000))
        result = auth_client.restore_session(
            state, settings=LEGACY_SETTINGS, now=1000)
        self.assertFalse(result["ok"])
        self.assertIsNone(auth_client.get_current_user(state))

    def test_35_profile_error_current_user_is_not_exposed(self):
        state = valid_state()
        state.update({
            "auth_role": None,
            "auth_profile_status": "profile_error",
            "auth_is_active": None,
        })
        self.assertIsNone(auth_client.get_current_user(state))

    def test_26_new_login_clears_stale_role_before_profile_load(self):
        state = valid_state()
        state["auth_role"] = "viewer"
        result = auth_client.sign_in(
            "user@example.com", "secret", state, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(FakeAuth())),
            profile_loader=lambda _client, _uid: {
                "full_name": "Abdullah", "role": "owner", "is_active": True},
            now=2000,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(state["auth_role"], "owner")
        self.assertEqual(state["auth_profile_status"], "loaded")

    def test_27_restore_binds_tokens_before_reloading_profile(self):
        events = []
        fake_auth = FakeAuth(events=events)
        client = FakeClient(fake_auth, events=events)
        state = valid_state(checked_at=None)
        state["auth_role"] = "viewer"

        def load_owner(_client, user_id):
            events.append(("profile_loader", user_id))
            return {"full_name": "Abdullah", "role": "owner", "is_active": True}

        result = auth_client.restore_session(
            state, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(client),
            profile_loader=load_owner, now=1000)
        self.assertTrue(result["ok"])
        self.assertEqual(fake_auth.set_session_calls, [
            ("access-old", "refresh-old")])
        event_names = [event[0] for event in events]
        self.assertLess(
            event_names.index("set_session"), event_names.index("profile_loader"))
        self.assertEqual(state["auth_role"], "owner")

    def test_28_sign_in_binds_session_then_queries_profile_by_user_id(self):
        events = []
        fake_auth = FakeAuth(events=events)
        client = FakeClient(fake_auth, profile_rows=[{
            "id": "user-1",
            "full_name": "Abdullah",
            "role": "owner",
            "is_active": True,
        }], events=events)
        state = {}
        result = auth_client.sign_in(
            "user@example.com", "secret", state,
            settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(client), now=1000)
        self.assertTrue(result["ok"])
        event_names = [event[0] for event in events]
        self.assertLess(event_names.index("sign_in"), event_names.index("set_session"))
        self.assertLess(
            event_names.index("set_session"), event_names.index("profile_execute"))
        self.assertEqual(client.table_calls, ["profiles"])
        self.assertEqual(
            client.last_query.selected, "id,full_name,role,is_active")
        self.assertEqual(client.last_query.filter, ("id", "user-1"))
        self.assertEqual(client.last_query.limit_value, 1)
        self.assertEqual(state["auth_role"], "owner")

    def test_29_sidebar_role_mapping_uses_arabic_owner_label(self):
        self.assertEqual(auth_client.profile_role_label("owner"), "المالك")
        self.assertEqual(auth_client.profile_role_label(" OWNER "), "المالك")
        self.assertEqual(auth_client.profile_role_label("admin"), "مدير")
        self.assertEqual(
            auth_client.profile_role_label("recruiter"), "مسؤول توظيف")
        self.assertEqual(auth_client.profile_role_label("viewer"), "مشاهد")
        self.assertIsNone(auth_client.profile_role_label("unknown"))

    def test_30_set_session_failure_clears_local_auth(self):
        raw_error = "raw set-session response"
        state = {}
        profile_calls = []

        def forbidden_profile_loader(_client, _user_id):
            profile_calls.append("called")
            return active_profile(_client, _user_id)

        result = auth_client.sign_in(
            "user@example.com", "secret", state, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(FakeAuth(
                set_session_error=RuntimeError(raw_error)))),
            profile_loader=forbidden_profile_loader, now=1000)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "session_expired")
        self.assertFalse(state.get("authenticated"))
        self.assertFalse(any(
            key in state for key in auth_client.AUTH_SESSION_KEYS))
        self.assertNotIn(raw_error, repr(result))
        self.assertEqual(profile_calls, [])

    def test_31_restore_profile_error_clears_stale_viewer_role(self):
        state = valid_state(checked_at=None)
        state["auth_role"] = "viewer"
        raw_error = "raw profile reload failure"

        def failing_profile_loader(_client, _user_id):
            raise RuntimeError(raw_error)

        result = auth_client.restore_session(
            state, settings=SUPABASE_SETTINGS,
            client_factory=FakeFactory(FakeClient(FakeAuth())),
            profile_loader=failing_profile_loader, now=1000)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "profile_error")
        self.assertEqual(state["auth_profile_status"], "profile_error")
        self.assertIsNone(state["auth_role"])
        self.assertNotIn(raw_error, repr(result))


if __name__ == "__main__":
    unittest.main(verbosity=2)
