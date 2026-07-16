"""Offline unit tests for HireLens Supabase TOTP MFA state handling.

All Auth/MFA objects are local fakes.  The suite never contacts Supabase,
starts Streamlit, sends email, invokes Gemini, or prints credentials/tokens.
"""
from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

# Keep the standalone test independent from real environment values.  All
# settings used below are injected explicitly as ``AuthSettings`` as well.
_previous_config = sys.modules.get("config")
_fake_config = ModuleType("config")
_fake_config.AUTH_PROVIDER = "supabase"
_fake_config.SUPABASE_URL = "https://unit.test"
_fake_config.SUPABASE_PUBLISHABLE_KEY = "public-test"
_fake_config.SUPABASE_ANON_KEY = ""
_fake_config.DASHBOARD_USERNAME = ""
_fake_config.DASHBOARD_PASSWORD = ""
_fake_config.APP_ENV = "test"
sys.modules["config"] = _fake_config
try:
    import auth_client  # noqa: E402
finally:
    if _previous_config is None:
        sys.modules.pop("config", None)
    else:
        sys.modules["config"] = _previous_config


USER_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
PRODUCTION = auth_client.AuthSettings(
    provider="supabase",
    supabase_url="https://unit.test",
    public_key="sb_publishable_test",
    legacy_username="",
    legacy_password="",
    app_env="production",
)
DEVELOPMENT = auth_client.AuthSettings(
    provider="supabase",
    supabase_url="https://unit.test",
    public_key="sb_publishable_test",
    legacy_username="",
    legacy_password="",
    app_env="development",
)


def bound_session(access_token: str, refresh_token: str,
                  user_id: str = USER_ID):
    user = SimpleNamespace(id=user_id, email="masked-test@example.invalid")
    session = SimpleNamespace(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=9000,
        expires_in=3600,
        user=user,
    )
    return SimpleNamespace(session=session, user=user)


def auth_state(**updates) -> dict:
    state = {
        "authenticated": True,
        "auth_session_version": auth_client.AUTH_SESSION_VERSION,
        "auth_session_provider": "supabase",
        "auth_user_id": USER_ID,
        "auth_email": "ma***@example.invalid",
        "access_token": "old-access-token",
        "refresh_token": "old-refresh-token",
        "expires_at": 9000,
        "auth_role": "viewer",
        "auth_full_name": "Masked User",
        "auth_is_active": True,
        "auth_profile_status": "loaded",
    }
    state.update(updates)
    return state


class FakeMFA:
    def __init__(self, *, current_level="aal1", next_level="aal1",
                 factors=None, aal_error=None, verify_error=None, list_error=None,
                 verify_user_id=USER_ID):
        self.current_level = current_level
        self.next_level = next_level
        self.factors = list(factors or [])
        self.aal_error = aal_error
        self.verify_error = verify_error
        self.list_error = list_error
        self.verify_user_id = verify_user_id
        self.enroll_calls = []
        self.challenge_calls = []
        self.verify_calls = []
        self.unenroll_calls = []

    def get_authenticator_assurance_level(self):
        if self.aal_error is not None:
            raise self.aal_error
        return SimpleNamespace(
            current_level=self.current_level,
            next_level=self.next_level,
        )

    def list_factors(self):
        if self.list_error is not None:
            raise self.list_error
        return SimpleNamespace(
            all=self.factors,
            totp=[item for item in self.factors
                  if getattr(item, "status", None) == "verified"],
        )

    def enroll(self, payload):
        self.enroll_calls.append(dict(payload))
        return SimpleNamespace(
            id="factor-new",
            totp=SimpleNamespace(
                qr_code="<svg>local-test-qr</svg>",
                secret="RAW_TOTP_SECRET_MUST_NOT_ESCAPE",
                uri="otpauth://totp/test?secret=RAW_TOTP_SECRET_MUST_NOT_ESCAPE",
            ),
        )

    def challenge(self, payload):
        self.challenge_calls.append(dict(payload))
        return SimpleNamespace(id="challenge-new")

    def verify(self, payload):
        self.verify_calls.append(dict(payload))
        if self.verify_error is not None:
            raise self.verify_error
        return SimpleNamespace(
            access_token="new-access-token",
            refresh_token="new-refresh-token",
            expires_at=9000,
            expires_in=3600,
            user=SimpleNamespace(id=self.verify_user_id),
        )

    def unenroll(self, payload):
        self.unenroll_calls.append(dict(payload))
        return SimpleNamespace(id=payload["factor_id"])


class FakeAuth:
    def __init__(self, mfa: FakeMFA, user_id: str = USER_ID):
        self.mfa = mfa
        self.user_id = user_id
        self.set_session_calls = []

    def set_session(self, access_token, refresh_token):
        self.set_session_calls.append((access_token, refresh_token))
        return bound_session(access_token, refresh_token, self.user_id)

    def refresh_session(self, refresh_token):
        return bound_session("refreshed-access", refresh_token, self.user_id)


class FakeClient:
    def __init__(self, mfa: FakeMFA, user_id: str = USER_ID):
        self.auth = FakeAuth(mfa, user_id=user_id)


class FakeFactory:
    def __init__(self, client):
        self.client = client
        self.calls = []

    def __call__(self, url, public_key):
        self.calls.append((url, public_key))
        return self.client


def factor(factor_id: str, status: str = "verified", **extra):
    values = {
        "id": factor_id,
        "factor_type": "totp",
        "status": status,
        "friendly_name": "HireLens",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
    }
    values.update(extra)
    return SimpleNamespace(**values)


class MfaStateTests(unittest.TestCase):
    def test_01_aal_normalization_and_state_table(self):
        cases = (
            (" AAL2 ", "AAL2", "production", True, "verified", True),
            (" AAL1 ", " AAL2 ", "development", True,
             "challenge_required", False),
            ("aal1", "aal1", "production", True,
             "enrollment_required", False),
            ("aal1", "aal1", "development", True, "optional", False),
            ("unknown", "aal2", "production", False, "mfa_error", False),
        )
        for current, next_level, environment, ok, status, verified in cases:
            with self.subTest(current=current, next=next_level, env=environment):
                state = {}
                result = auth_client._apply_aal_response(  # noqa: SLF001
                    state,
                    SimpleNamespace(
                        current_level=current, next_level=next_level),
                    app_env=environment,
                )
                self.assertEqual(result["ok"], ok)
                self.assertEqual(state["mfa_status"], status)
                self.assertEqual(state["mfa_verified"], verified)

    def test_02_production_aal1_without_factor_requires_enrollment(self):
        state = auth_state()
        factory = FakeFactory(FakeClient(FakeMFA(
            current_level="aal1", next_level="aal1")))

        result = auth_client.get_authenticator_assurance_level(
            state, settings=PRODUCTION, client_factory=factory, now=1000)

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "enrollment_required")
        self.assertFalse(auth_client.mfa_access_allowed(
            state, settings=PRODUCTION))

    def test_03_production_aal1_with_factor_requires_challenge(self):
        state = auth_state()
        factory = FakeFactory(FakeClient(FakeMFA(
            current_level="aal1", next_level="aal2")))

        result = auth_client.get_authenticator_assurance_level(
            state, settings=PRODUCTION, client_factory=factory, now=1000)

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "challenge_required")
        self.assertFalse(auth_client.mfa_access_allowed(
            state, settings=PRODUCTION))

    def test_04_only_six_ascii_digits_are_accepted(self):
        invalid_codes = (
            "", "12345", "1234567", "12345a", "12 456", "١٢٣٤٥٦", None,
        )
        factory = FakeFactory(FakeClient(FakeMFA()))
        for code in invalid_codes:
            with self.subTest(code=code):
                result = auth_client.verify_totp(
                    auth_state(), code, settings=PRODUCTION,
                    client_factory=factory, now=1000)
                self.assertFalse(result["ok"])
                self.assertEqual(result["error_code"], "MFA_CODE_INVALID")
        self.assertEqual(factory.calls, [])

    def test_05_challenge_rejects_factor_not_owned_by_user(self):
        mfa = FakeMFA(factors=[factor("factor-owned")])
        state = auth_state()

        result = auth_client.challenge_totp(
            state, "factor-foreign", settings=PRODUCTION,
            client_factory=FakeFactory(FakeClient(mfa)), now=1000)

        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "MFA_FACTOR_NOT_OWNED")
        self.assertEqual(mfa.challenge_calls, [])

    def test_06_enrollment_never_returns_or_stores_raw_secret_or_uri(self):
        mfa = FakeMFA()
        state = auth_state()
        stdout = io.StringIO()
        stderr = io.StringIO()

        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = auth_client.enroll_totp(
                state, settings=PRODUCTION,
                client_factory=FakeFactory(FakeClient(mfa)), now=1000)

        exposed = repr(result) + repr({
            key: value for key, value in state.items()
            if key.startswith("pending_")
        }) + stdout.getvalue() + stderr.getvalue()
        self.assertTrue(result["ok"])
        self.assertNotIn("RAW_TOTP_SECRET_MUST_NOT_ESCAPE", exposed)
        self.assertNotIn("otpauth://", exposed)
        self.assertNotIn("secret", result)
        self.assertNotIn("uri", result)
        self.assertNotIn("old-access-token", repr(result))
        self.assertNotIn("old-refresh-token", repr(result))

    def test_07_factor_list_is_allowlisted_and_drops_secret_fields(self):
        mfa = FakeMFA(factors=[factor(
            "factor-owned",
            secret="RAW_TOTP_SECRET_MUST_NOT_ESCAPE",
            uri="otpauth://must-not-escape",
        )])

        result = auth_client.list_mfa_factors(
            auth_state(), settings=PRODUCTION,
            client_factory=FakeFactory(FakeClient(mfa)), now=1000)

        self.assertTrue(result["ok"])
        self.assertEqual(result["factors"][0]["id"], "factor-owned")
        self.assertNotIn("secret", result["factors"][0])
        self.assertNotIn("uri", result["factors"][0])
        self.assertNotIn("RAW_TOTP_SECRET_MUST_NOT_ESCAPE", repr(result))

    def test_08_successful_verify_rotates_tokens_and_reaches_aal2(self):
        mfa = FakeMFA(current_level="aal2", next_level="aal2")
        state = auth_state(
            pending_factor_id="factor-owned",
            pending_challenge_id="challenge-owned",
            pending_totp_qr="<svg>temporary</svg>",
            auth_aal="aal1",
            mfa_required=True,
            mfa_verified=False,
            mfa_status="verification_pending",
        )

        result = auth_client.verify_totp(
            state, "123456", settings=PRODUCTION,
            client_factory=FakeFactory(FakeClient(mfa)), now=1000)

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "verified")
        self.assertEqual(state["auth_aal"], "aal2")
        self.assertTrue(state["mfa_verified"])
        self.assertEqual(state["access_token"], "new-access-token")
        self.assertEqual(state["refresh_token"], "new-refresh-token")
        self.assertNotIn("pending_factor_id", state)
        self.assertNotIn("pending_challenge_id", state)
        self.assertNotIn("pending_totp_qr", state)
        self.assertNotIn("new-access-token", repr(result))
        self.assertNotIn("new-refresh-token", repr(result))

    def test_09_verify_response_for_another_user_fails_closed(self):
        mfa = FakeMFA(
            current_level="aal2", next_level="aal2",
            verify_user_id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        )
        state = auth_state(
            pending_factor_id="factor-owned",
            pending_challenge_id="challenge-owned",
        )

        result = auth_client.verify_totp(
            state, "123456", settings=PRODUCTION,
            client_factory=FakeFactory(FakeClient(mfa)), now=1000)

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "verification_failed")
        self.assertFalse(auth_client.mfa_access_allowed(
            state, settings=PRODUCTION))

    def test_10_aal_lookup_or_rls_like_failure_never_allows_access(self):
        backend_detail = "RLS denied; token=must-not-escape"
        mfa = FakeMFA(aal_error=RuntimeError(backend_detail))
        state = auth_state(
            auth_aal="aal2", mfa_verified=True, mfa_required=False,
            mfa_status="verified")
        stdout = io.StringIO()
        stderr = io.StringIO()

        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = auth_client.get_authenticator_assurance_level(
                state, settings=PRODUCTION,
                client_factory=FakeFactory(FakeClient(mfa)), now=1000)

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "mfa_error")
        self.assertFalse(auth_client.mfa_access_allowed(
            state, settings=PRODUCTION))
        exposed = repr(result) + stdout.getvalue() + stderr.getvalue()
        self.assertNotIn(backend_detail, exposed)
        self.assertNotIn("must-not-escape", exposed)

    def test_11_verify_exception_exposes_only_safe_error_code(self):
        secret_detail = "bad code; access=PRIVATE_ACCESS refresh=PRIVATE_REFRESH"
        mfa = FakeMFA(verify_error=RuntimeError(secret_detail))
        state = auth_state(
            pending_factor_id="factor-owned",
            pending_challenge_id="challenge-owned",
        )
        stdout = io.StringIO()
        stderr = io.StringIO()

        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = auth_client.verify_totp(
                state, "123456", settings=PRODUCTION,
                client_factory=FakeFactory(FakeClient(mfa)), now=1000)

        exposed = repr(result) + stdout.getvalue() + stderr.getvalue()
        self.assertEqual(result["error_code"], "MFA_VERIFY_FAILED")
        self.assertNotIn(secret_detail, exposed)
        self.assertNotIn("PRIVATE_ACCESS", exposed)
        self.assertNotIn("PRIVATE_REFRESH", exposed)

    def test_12_unenroll_rejects_foreign_factor(self):
        mfa = FakeMFA(
            current_level="aal2", next_level="aal2",
            factors=[factor("factor-owned"), factor("factor-second")],
        )
        state = auth_state(
            auth_aal="aal2", mfa_verified=True,
            mfa_required=False, mfa_status="verified")

        result = auth_client.unenroll_totp(
            state, "factor-foreign", settings=PRODUCTION,
            client_factory=FakeFactory(FakeClient(mfa)), now=1000)

        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "MFA_FACTOR_NOT_OWNED")
        self.assertEqual(mfa.unenroll_calls, [])

    def test_13_production_cannot_remove_last_verified_factor(self):
        mfa = FakeMFA(
            current_level="aal2", next_level="aal2",
            factors=[factor("factor-only")],
        )
        state = auth_state(
            auth_aal="aal2", mfa_verified=True,
            mfa_required=False, mfa_status="verified")

        result = auth_client.unenroll_totp(
            state, "factor-only", settings=PRODUCTION,
            client_factory=FakeFactory(FakeClient(mfa)), now=1000)

        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "MFA_LAST_FACTOR_REQUIRED")
        self.assertEqual(mfa.unenroll_calls, [])

    def test_14_development_aal1_does_not_bypass_tenant_aal2_gate(self):
        state = {
            "auth_aal": "aal1",
            "mfa_required": False,
            "mfa_verified": False,
            "mfa_status": "optional",
        }
        self.assertFalse(auth_client.mfa_access_allowed(
            state, settings=DEVELOPMENT))
        self.assertFalse(auth_client.mfa_access_allowed(
            state, settings=PRODUCTION))

    def test_15_aal2_rerun_preserves_pending_second_factor(self):
        state = auth_state(
            pending_factor_id="factor-new",
            pending_totp_qr="data:image/svg+xml;utf8,test",
        )
        result = auth_client._apply_aal_response(  # noqa: SLF001
            state,
            SimpleNamespace(current_level="aal2", next_level="aal2"),
            app_env="production",
        )
        self.assertTrue(result["ok"])
        self.assertEqual(state["pending_factor_id"], "factor-new")
        self.assertIn("pending_totp_qr", state)

    def test_16_cancel_removes_only_owned_unverified_factor(self):
        pending = factor("factor-new", status="unverified")
        mfa = FakeMFA(
            current_level="aal2", next_level="aal2", factors=[pending])
        state = auth_state(
            auth_aal="aal2", mfa_verified=True,
            pending_factor_id="factor-new", pending_totp_qr="temporary",
        )
        result = auth_client.cancel_totp_enrollment(
            state, settings=PRODUCTION,
            client_factory=FakeFactory(FakeClient(mfa)), now=1000)
        self.assertTrue(result["ok"])
        self.assertTrue(result["remote_ok"])
        self.assertEqual(mfa.unenroll_calls, [{"factor_id": "factor-new"}])
        self.assertNotIn("pending_factor_id", state)
        self.assertNotIn("pending_totp_qr", state)

    def test_17_cancel_never_deletes_a_verified_factor(self):
        mfa = FakeMFA(
            current_level="aal2", next_level="aal2",
            factors=[factor("factor-verified")],
        )
        state = auth_state(
            auth_aal="aal2", mfa_verified=True,
            pending_factor_id="factor-verified", pending_totp_qr="temporary",
        )
        result = auth_client.cancel_totp_enrollment(
            state, settings=PRODUCTION,
            client_factory=FakeFactory(FakeClient(mfa)), now=1000)
        self.assertTrue(result["ok"])
        self.assertFalse(result["remote_ok"])
        self.assertEqual(mfa.unenroll_calls, [])
        self.assertNotIn("pending_factor_id", state)

    def test_18_factor_list_error_fails_closed(self):
        mfa = FakeMFA(list_error=RuntimeError("backend detail must stay hidden"))
        result = auth_client.list_mfa_factors(
            auth_state(), settings=PRODUCTION,
            client_factory=FakeFactory(FakeClient(mfa)), now=1000)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "MFA_FACTORS_LOAD_FAILED")
        self.assertNotIn("backend detail", repr(result))


if __name__ == "__main__":
    unittest.main(verbosity=2)
