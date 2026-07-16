"""Offline security tests for HireLens multi-tenant boundaries.

The suite uses in-memory Supabase-shaped fakes only.  It does not start
Streamlit, read/write tenant data, contact Supabase, Gmail, or Gemini, or use
credentials from ``.env`` for any operation.
"""
from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import rbac  # noqa: E402
import tenant_context  # noqa: E402

# Prevent these offline tests from loading the project's real ``.env``.  The
# repositories keep this injected config object, while the global import slot
# is restored immediately for compatibility with a larger discovery run.
_previous_config = sys.modules.get("config")
_fake_config = ModuleType("config")
_fake_config.SUPABASE_URL = "https://unit.test"
_fake_config.SUPABASE_SERVICE_KEY = "service-test"
_fake_config.SUPABASE_PUBLISHABLE_KEY = "public-test"
_fake_config.SUPABASE_ANON_KEY = ""
_fake_config.SUPABASE_STORAGE_BUCKET = "cvs-test"
_fake_config.APP_ENV = "development"
_fake_config.STRONG_MATCH_THRESHOLD = 75
_fake_config.INVITATION_EDGE_FUNCTION = ""
sys.modules["config"] = _fake_config
try:
    import service_storage  # noqa: E402
    import user_storage  # noqa: E402
finally:
    if _previous_config is None:
        sys.modules.pop("config", None)
    else:
        sys.modules["config"] = _previous_config


USER_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
OTHER_USER_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
ORG_A = "11111111-1111-4111-8111-111111111111"
ORG_B = "22222222-2222-4222-8222-222222222222"
CANDIDATE_ID = "33333333-3333-4333-8333-333333333333"
RESUME_ID = "88888888-8888-4888-8888-888888888888"
INTEGRATION_ID = "44444444-4444-4444-8444-444444444444"


def membership(organization_id: str, name: str, role: str = "viewer",
               *, user_id: str = USER_ID, active: bool = True,
               organization_status: str = "active") -> dict:
    return {
        "organization_id": organization_id,
        "user_id": user_id,
        "role": role,
        "is_active": active,
        "organization": {
            "id": organization_id,
            "name": name,
            "status": organization_status,
        },
    }


def authenticated_state(user_id: str = USER_ID) -> dict:
    return {
        "authenticated": True,
        "auth_session_provider": "supabase",
        "auth_user_id": user_id,
        "auth_profile_status": "loaded",
        "auth_is_active": True,
    }


class FakeQuery:
    """Small PostgREST-shaped query that records every tenant constraint."""

    def __init__(self, client, table: str):
        self.client = client
        self.table = table
        self.operation = None
        self.payload = None
        self.filters: list[tuple[str, str, object]] = []
        self.options: list[tuple[str, tuple, dict]] = []

    def _operation(self, name: str, payload=None):
        self.operation = name
        self.payload = payload
        return self

    def select(self, *args, **kwargs):
        return self._operation("select")

    def insert(self, payload, *args, **kwargs):
        return self._operation("insert", payload)

    def update(self, payload, *args, **kwargs):
        return self._operation("update", payload)

    def delete(self, *args, **kwargs):
        return self._operation("delete")

    def upsert(self, payload, *args, **kwargs):
        self.options.append(("upsert", args, kwargs))
        return self._operation("upsert", payload)

    def eq(self, column, value):
        self.filters.append(("eq", column, value))
        return self

    def ilike(self, column, value):
        self.filters.append(("ilike", column, value))
        return self

    def contains(self, column, value):
        self.filters.append(("contains", column, value))
        return self

    def is_(self, column, value):
        self.filters.append(("is", column, value))
        return self

    def lt(self, column, value):
        self.filters.append(("lt", column, value))
        return self

    def in_(self, column, value):
        self.filters.append(("in", column, value))
        return self

    def limit(self, value):
        self.options.append(("limit", (value,), {}))
        return self

    def order(self, *args, **kwargs):
        self.options.append(("order", args, kwargs))
        return self

    def execute(self):
        self.client.executed.append(self)
        if self.client.execute_error is not None:
            raise self.client.execute_error
        rows = list(self.client.rows_by_table.get(self.table, []))
        for operator, column, value in self.filters:
            if operator == "eq":
                rows = [row for row in rows if row.get(column) == value]
        return SimpleNamespace(data=rows)


class FakeBoundAuth:
    def __init__(self, user_id: str, *, access_token: str = "test-access",
                 refresh_token: str = "test-refresh"):
        self.user_id = user_id
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.set_session_calls = []

    def get_session(self):
        return SimpleNamespace(user=SimpleNamespace(id=self.user_id))

    def set_session(self, access_token, refresh_token):
        self.set_session_calls.append((access_token, refresh_token))
        session = SimpleNamespace(
            access_token=access_token,
            refresh_token=refresh_token,
            user=SimpleNamespace(id=self.user_id),
        )
        return SimpleNamespace(session=session, user=session.user)


class FakeClient:
    def __init__(self, user_id: str = USER_ID, *, rows_by_table=None,
                 execute_error=None, rpc_results=None):
        self.auth = FakeBoundAuth(user_id)
        self.rows_by_table = rows_by_table or {}
        self.rpc_results = rpc_results or {}
        self.execute_error = execute_error
        self.created_queries: list[FakeQuery] = []
        self.executed: list[FakeQuery] = []
        self.rpc_calls: list[tuple[str, dict]] = []

    def table(self, name):
        query = FakeQuery(self, name)
        self.created_queries.append(query)
        return query

    def rpc(self, name, payload):
        self.rpc_calls.append((name, payload))
        result = self.rpc_results.get(name)

        class FakeRpc:
            def execute(_self):
                if self.execute_error is not None:
                    raise self.execute_error
                return SimpleNamespace(data=result)

        return FakeRpc()


class FreshClientFactory:
    def __init__(self, token_users: dict[str, str]):
        self.token_users = token_users
        self.clients: list[FakeClient] = []

    def __call__(self, _url, _public_key):
        factory = self

        class TokenBoundAuth(FakeBoundAuth):
            def __init__(self):
                super().__init__(USER_ID)

            def set_session(self, access_token, refresh_token):
                self.user_id = factory.token_users[access_token]
                return super().set_session(access_token, refresh_token)

        client = FakeClient()
        client.auth = TokenBoundAuth()
        self.clients.append(client)
        return client


def context(organization_id: str, role: str = "viewer",
            *, user_id: str = USER_ID) -> tenant_context.TenantContext:
    return tenant_context.TenantContext(
        organization_id=organization_id,
        organization_name=f"Organization {organization_id[:4]}",
        role=role,
        user_id=user_id,
    )


class TenantContextTests(unittest.TestCase):
    def test_01_separate_users_load_only_their_organization(self):
        state_a = authenticated_state(USER_ID)
        state_b = authenticated_state(OTHER_USER_ID)
        client_a = FakeClient(USER_ID, rows_by_table={
            "organization_members": [membership(ORG_A, "A")],
        })
        client_b = FakeClient(OTHER_USER_ID, rows_by_table={
            "organization_members": [membership(
                ORG_B, "B", user_id=OTHER_USER_ID)],
        })

        result_a = tenant_context.load_available_organizations(state_a, client_a)
        result_b = tenant_context.load_available_organizations(state_b, client_b)

        self.assertTrue(result_a["ok"])
        self.assertTrue(result_b["ok"])
        self.assertEqual(state_a["active_organization_id"], ORG_A)
        self.assertEqual(state_b["active_organization_id"], ORG_B)
        self.assertNotEqual(
            state_a["active_organization_id"], state_b["active_organization_id"])

    def test_02_unowned_organization_selection_is_denied(self):
        state = authenticated_state()
        client = FakeClient(rows_by_table={
            "organization_members": [membership(ORG_A, "A")],
        })

        result = tenant_context.select_organization(state, client, ORG_B)

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "selection_denied")
        self.assertNotIn("active_organization_id", state)
        self.assertNotIn("organization_role", state)

    def test_03_revoked_membership_clears_authority_and_transients(self):
        state = authenticated_state()
        state.update({
            "active_organization_id": ORG_A,
            "active_organization_name": "A",
            "organization_role": "admin",
            "tenant_context_user_id": USER_ID,
            "tenant_context_status": "loaded",
            "candidate_download": b"private",
        })
        client = FakeClient(rows_by_table={"organization_members": []})

        def clear_transients(session):
            session.pop("candidate_download", None)

        result = tenant_context.restore_tenant_context(
            state, client, transient_clearer=clear_transients)

        self.assertFalse(result["ok"])
        self.assertNotIn("active_organization_id", state)
        self.assertNotIn("organization_role", state)
        self.assertNotIn("candidate_download", state)

    def test_04_switching_organization_clears_transient_artifacts(self):
        state = authenticated_state()
        state.update({
            "active_organization_id": ORG_A,
            "active_organization_name": "A",
            "organization_role": "viewer",
            "tenant_context_user_id": USER_ID,
            "tenant_context_status": "loaded",
            "selected_candidate": CANDIDATE_ID,
            "xlsx_cached": b"tenant-a-export",
        })
        client = FakeClient(rows_by_table={
            "organization_members": [
                membership(ORG_A, "A"),
                membership(ORG_B, "B", "recruiter"),
            ],
        })
        clear_calls = []

        def clear_transients(session):
            clear_calls.append(True)
            session.pop("selected_candidate", None)
            session.pop("xlsx_cached", None)

        result = tenant_context.select_organization(
            state, client, ORG_B, transient_clearer=clear_transients)

        self.assertTrue(result["ok"])
        self.assertEqual(state["active_organization_id"], ORG_B)
        self.assertEqual(state["organization_role"], "recruiter")
        self.assertEqual(clear_calls, [True])
        self.assertNotIn("selected_candidate", state)
        self.assertNotIn("xlsx_cached", state)

    def test_05_membership_query_failure_fails_closed(self):
        state = authenticated_state()
        state.update({
            "active_organization_id": ORG_A,
            "active_organization_name": "A",
            "organization_role": "owner",
            "tenant_context_user_id": USER_ID,
            "tenant_context_status": "loaded",
        })
        client = FakeClient(execute_error=RuntimeError("simulated RLS denial"))

        result = tenant_context.restore_tenant_context(state, client)

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "membership_error")
        self.assertNotIn("active_organization_id", state)
        self.assertNotIn("organization_role", state)

    def test_06_client_bound_to_another_user_is_rejected(self):
        state = authenticated_state(USER_ID)
        client = FakeClient(OTHER_USER_ID, rows_by_table={
            "organization_members": [membership(ORG_A, "A")],
        })

        result = tenant_context.load_available_organizations(state, client)

        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "TENANT_USER_CLIENT_NOT_BOUND")
        self.assertNotIn("active_organization_id", state)


class StorageBoundaryTests(unittest.TestCase):
    def test_07_user_repository_rejects_missing_organization(self):
        with self.assertRaises(user_storage.UserStorageError):
            user_storage.UserStorage(FakeClient(), context("", "viewer"))

    def test_08_service_repository_rejects_missing_org_before_factory(self):
        factory_calls = []

        def factory(*args):
            factory_calls.append(args)
            return FakeClient()

        with self.assertRaises(service_storage.ServiceStorageError) as caught:
            service_storage.ServiceStorage(None, client_factory=factory)

        self.assertEqual(caught.exception.error_code, "TENANT_CONTEXT_REQUIRED")
        self.assertEqual(factory_calls, [])

    def test_09_user_insert_rejects_cross_tenant_payload(self):
        repository = user_storage.UserStorage(
            FakeClient(), context(ORG_A, "recruiter"))
        with self.assertRaises(user_storage.UserStorageError) as caught:
            repository.table("candidates").insert({
                "organization_id": ORG_B,
                "full_name": "not-used",
            })
        self.assertEqual(
            caught.exception.error_code, "CROSS_TENANT_PAYLOAD_REJECTED")

    def test_10_user_query_rejects_cross_tenant_filter(self):
        repository = user_storage.UserStorage(FakeClient(), context(ORG_A))
        with self.assertRaises(user_storage.UserStorageError) as caught:
            repository.table("candidates").select("id").eq(
                "organization_id", ORG_B)
        self.assertEqual(
            caught.exception.error_code, "CROSS_TENANT_QUERY_REJECTED")

    def test_11_user_select_automatically_adds_tenant_filter(self):
        client = FakeClient(rows_by_table={"candidates": []})
        repository = user_storage.UserStorage(client, context(ORG_A))

        repository.table("candidates").select("id").execute()

        self.assertIn(("eq", "organization_id", ORG_A),
                      client.executed[-1].filters)

    def test_12_user_insert_injects_tenant_id(self):
        client = FakeClient(rows_by_table={"candidates": []})
        repository = user_storage.UserStorage(
            client, context(ORG_A, "recruiter"))

        repository.table("candidates").insert({"full_name": "safe"}).execute()

        self.assertEqual(client.executed[-1].payload["organization_id"], ORG_A)

    def test_13_two_user_clients_are_fresh_and_not_shared(self):
        factory = FreshClientFactory({"token-a": USER_ID, "token-b": OTHER_USER_ID})
        state_a = {
            "authenticated": True,
            "auth_session_provider": "supabase",
            "auth_user_id": USER_ID,
            "access_token": "token-a",
            "refresh_token": "refresh-a",
        }
        state_b = {
            "authenticated": True,
            "auth_session_provider": "supabase",
            "auth_user_id": OTHER_USER_ID,
            "access_token": "token-b",
            "refresh_token": "refresh-b",
        }
        with patch.object(user_storage.config, "SUPABASE_URL", "https://unit.test"), \
                patch.object(user_storage.config, "SUPABASE_PUBLISHABLE_KEY", "public-test"), \
                patch.object(user_storage.config, "SUPABASE_ANON_KEY", ""), \
                patch.object(user_storage.config, "APP_ENV", "development"):
            client_a = user_storage.create_user_client(
                state_a, client_factory=factory)
            client_b = user_storage.create_user_client(
                state_b, client_factory=factory)

        self.assertIsNot(client_a, client_b)
        self.assertEqual(len(factory.clients), 2)
        self.assertEqual(client_a.auth.set_session_calls, [
            ("token-a", "refresh-a")])
        self.assertEqual(client_b.auth.set_session_calls, [
            ("token-b", "refresh-b")])

    def test_14_foreign_and_traversal_storage_paths_are_rejected(self):
        repository = user_storage.UserStorage(
            FakeClient(), context(ORG_A, "recruiter"))
        foreign = f"{ORG_B}/{CANDIDATE_ID}/resume.pdf"
        traversal = f"{ORG_A}/{CANDIDATE_ID}/../private.pdf"

        for path in (foreign, traversal):
            with self.subTest(path=path):
                with self.assertRaises(user_storage.UserStorageError) as caught:
                    repository.download_file(path)
                self.assertEqual(caught.exception.error_code,
                                 "STORAGE_PATH_REJECTED")

    def test_15_service_reads_updates_and_deletes_are_tenant_scoped(self):
        client = FakeClient(rows_by_table={"jobs": []})
        with patch.object(service_storage.config, "SUPABASE_URL", "https://unit.test"), \
                patch.object(service_storage.config, "SUPABASE_SERVICE_KEY", "service-test"):
            repository = service_storage.ServiceStorage(
                ORG_A, client_factory=lambda *_args: client)

        repository.table("jobs").select("id").execute()
        repository.table("jobs").update({"status": "closed"}).eq(
            "id", CANDIDATE_ID).execute()
        repository.table("jobs").delete().eq("id", CANDIDATE_ID).execute()

        self.assertEqual(len(client.executed), 3)
        for query in client.executed:
            self.assertIn(("eq", "organization_id", ORG_A), query.filters)

    def test_16_service_rejects_cross_tenant_payload_and_query(self):
        client = FakeClient()
        with patch.object(service_storage.config, "SUPABASE_URL", "https://unit.test"), \
                patch.object(service_storage.config, "SUPABASE_SERVICE_KEY", "service-test"):
            repository = service_storage.ServiceStorage(
                ORG_A, client_factory=lambda *_args: client)

        with self.assertRaises(service_storage.ServiceStorageError) as payload_error:
            repository.table("jobs").insert({"organization_id": ORG_B})
        with self.assertRaises(service_storage.ServiceStorageError) as query_error:
            repository.table("jobs").select("id").eq(
                "organization_id", ORG_B)
        self.assertEqual(payload_error.exception.error_code,
                         "CROSS_TENANT_PAYLOAD_REJECTED")
        self.assertEqual(query_error.exception.error_code,
                         "CROSS_TENANT_QUERY_REJECTED")

    def test_17_unscoped_tables_are_rejected(self):
        repository = user_storage.UserStorage(FakeClient(), context(ORG_A))
        with self.assertRaises(user_storage.UserStorageError):
            repository.table("profiles")


class AuthorizationAndSourceTests(unittest.TestCase):
    def test_18_profile_owner_cannot_override_viewer_membership(self):
        profile_role = "owner"  # Identity compatibility data only.
        tenant_role = rbac.effective_tenant_role(
            authenticated=True,
            provider="supabase",
            profile_status="loaded",
            is_active=True,
            auth_aal="aal2",
            mfa_verified=True,
            app_env="production",
            tenant_status="loaded",
            organization_role="viewer",
        )
        self.assertEqual(profile_role, "owner")
        self.assertEqual(tenant_role, "viewer")
        self.assertFalse(rbac.has_permission(tenant_role, rbac.DOWNLOAD_CV))

    def test_19_production_aal1_has_no_effective_tenant_role(self):
        role = rbac.effective_tenant_role(
            authenticated=True,
            provider="supabase",
            profile_status="loaded",
            is_active=True,
            auth_aal="aal1",
            mfa_verified=False,
            app_env="production",
            tenant_status="loaded",
            organization_role="owner",
        )
        self.assertIsNone(role)

    def test_20_dashboard_does_not_import_trusted_worker_modules(self):
        source = (ROOT / "dashboard" / "app.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])

        self.assertTrue({"service_storage", "storage", "pipeline"}.isdisjoint(imported))
        self.assertNotIn("SUPABASE_SERVICE_KEY", source)

    def test_21_candidate_reads_exclude_rows_from_other_tenants(self):
        client = FakeClient(rows_by_table={"candidates": [
            {"id": "candidate-a", "organization_id": ORG_A},
            {"id": "candidate-b", "organization_id": ORG_B},
        ]})
        repository = user_storage.UserStorage(client, context(ORG_A))
        rows = repository.table("candidates").select("id").execute().data
        self.assertEqual([row["id"] for row in rows], ["candidate-a"])

    def test_22_jobs_matches_and_resumes_are_each_tenant_scoped(self):
        for table in ("jobs", "candidate_job_matches", "resumes"):
            with self.subTest(table=table):
                client = FakeClient(rows_by_table={table: [
                    {"id": f"{table}-a", "organization_id": ORG_A},
                    {"id": f"{table}-b", "organization_id": ORG_B},
                ]})
                repository = user_storage.UserStorage(
                    client, context(ORG_A, "recruiter"))
                rows = repository.table(table).select("id").execute().data
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["organization_id"], ORG_A)

    def test_23_viewer_cannot_write_even_before_rls(self):
        repository = user_storage.UserStorage(FakeClient(), context(ORG_A, "viewer"))
        for operation in ("insert", "update", "delete", "upsert"):
            with self.subTest(operation=operation):
                table = repository.table("jobs")
                with self.assertRaises(user_storage.UserStorageError) as caught:
                    if operation in {"insert", "update", "upsert"}:
                        getattr(table, operation)({"job_title": "blocked"})
                    else:
                        table.delete()
                self.assertEqual(caught.exception.error_code,
                                 "TENANT_WRITE_FORBIDDEN")

    def test_24_recruiter_cannot_manage_members(self):
        repository = user_storage.UserStorage(
            FakeClient(), context(ORG_A, "recruiter"))
        result = repository.update_member(
            OTHER_USER_ID, role="viewer", is_active=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "MEMBER_UPDATE_FORBIDDEN")

    def test_25_admin_cannot_target_another_organization(self):
        repository = user_storage.UserStorage(
            FakeClient(), context(ORG_A, "admin"))
        with self.assertRaises(user_storage.UserStorageError) as caught:
            repository.table("jobs").update({"status": "closed"}).eq(
                "organization_id", ORG_B)
        self.assertEqual(caught.exception.error_code,
                         "CROSS_TENANT_QUERY_REJECTED")

    def test_26_foreign_signed_url_is_rejected_before_storage_call(self):
        repository = user_storage.UserStorage(
            FakeClient(), context(ORG_A, "recruiter"))
        with self.assertRaises(user_storage.UserStorageError) as caught:
            repository.signed_url(f"{ORG_B}/{CANDIDATE_ID}/resume.pdf")
        self.assertEqual(caught.exception.error_code, "STORAGE_PATH_REJECTED")

    def test_27_gmail_service_operation_requires_integration_mapping(self):
        with patch.object(service_storage.config, "SUPABASE_URL", "https://unit.test"), \
                patch.object(service_storage.config, "SUPABASE_SERVICE_KEY", "service-test"):
            repository = service_storage.ServiceStorage(
                ORG_A, client_factory=lambda *_args: FakeClient())
        with self.assertRaises(service_storage.ServiceStorageError) as caught:
            repository.gmail_integration()
        self.assertEqual(caught.exception.error_code,
                         "GMAIL_INTEGRATION_MAPPING_REQUIRED")

    def test_28_aal2_uses_tenant_role_for_rbac(self):
        role = rbac.effective_tenant_role(
            authenticated=True, provider="supabase", profile_status="loaded",
            is_active=True, auth_aal="aal2", mfa_verified=True,
            app_env="production", tenant_status="loaded",
            organization_role="admin",
        )
        self.assertEqual(role, "admin")
        self.assertTrue(rbac.has_permission(role, rbac.MANAGE_MEMBERS))

    def test_29_service_repository_scope_is_read_only(self):
        with patch.object(service_storage.config, "SUPABASE_URL", "https://unit.test"), \
                patch.object(service_storage.config, "SUPABASE_SERVICE_KEY", "service-test"):
            repository = service_storage.ServiceStorage(
                ORG_A, integration_id=INTEGRATION_ID,
                client_factory=lambda *_args: FakeClient())
        with self.assertRaises(AttributeError):
            repository.organization_id = ORG_B
        with self.assertRaises(AttributeError):
            repository.integration_id = "55555555-5555-4555-8555-555555555555"

    def test_30_backfill_is_ordered_and_contains_no_row_deletion(self):
        migration = (ROOT / "migrations" / "003_add_organization_columns.sql").read_text(
            encoding="utf-8").lower()
        update_at = migration.index("update public.candidates set organization_id")
        enforce_at = migration.index(
            "alter table public.candidates alter column organization_id set not null")
        self.assertLess(update_at, enforce_at)
        self.assertNotIn("truncate table", migration)
        self.assertNotIn("delete from", migration)
        self.assertNotIn("drop table", migration)

    def test_31_rls_and_storage_migrations_fail_closed(self):
        rls = (ROOT / "migrations" / "004_tenant_rls_policies.sql").read_text(
            encoding="utf-8").lower()
        storage = (ROOT / "migrations" / "005_storage_tenant_policies.sql").read_text(
            encoding="utf-8").lower()
        self.assertIn("unknown_tenant_policy_requires_review", rls)
        self.assertIn("as restrictive for all", rls)
        self.assertIn("public.hirelens_has_aal2()", rls)
        self.assertIn("unknown_storage_policy_requires_review", storage)
        self.assertIn("cvs_bucket_must_be_private", storage)
        self.assertIn("public.is_resume_original_path(name)", storage)
        self.assertIn("public.is_resume_preview_path(name)", storage)
        self.assertNotIn("create policy hirelens_tenant_storage_update", storage)

    def test_32_job_and_requirements_creation_uses_one_tenant_rpc(self):
        job_id = "66666666-6666-4666-8666-666666666666"
        client = FakeClient(rows_by_table={"jobs": [{
            "id": job_id,
            "organization_id": ORG_A,
            "job_title": "Engineer",
        }]}, rpc_results={"create_tenant_job": {
            "id": job_id,
            "organization_id": ORG_A,
            "job_title": "Engineer",
        }})
        repository = user_storage.UserStorage(
            client, context(ORG_A, "recruiter"))

        result = repository.create_job_with_requirements({
            "job_title": "Engineer",
            "required_specialization": "Engineering",
            "minimum_years_experience": 0,
            "status": "open",
        }, [{"type": "required_skill", "value": "Python"}])

        self.assertTrue(result["ok"])
        self.assertEqual(client.rpc_calls[0][0], "create_tenant_job")
        self.assertEqual(client.rpc_calls[0][1]["p_organization_id"], ORG_A)
        self.assertFalse(any(
            query.operation == "insert"
            and query.table in {"jobs", "job_requirements"}
            for query in client.executed
        ))

    def test_33_invitation_delivery_exception_is_safe_and_cleaned_up(self):
        invitation_id = "77777777-7777-4777-8777-777777777777"
        client = FakeClient(rows_by_table={"organization_invitations": [{
            "id": invitation_id,
            "organization_id": ORG_A,
        }]})
        repository = user_storage.UserStorage(client, context(ORG_A, "admin"))

        def failed_delivery(**_delivery):
            raise RuntimeError("external adapter detail")

        result = repository.create_invitation(
            "member@example.test", "viewer",
            delivery_callback=failed_delivery,
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "INVITATION_DELIVERY_FAILED")
        cleanup_queries = [query for query in client.executed
                           if query.table == "organization_invitations"
                           and query.operation == "delete"]
        self.assertTrue(any(
            ("eq", "id", invitation_id) in query.filters
            for query in cleanup_queries
        ))

    def test_34_viewer_resume_reads_use_allowlisted_rpc_only(self):
        preview_path = f"{ORG_A}/{CANDIDATE_ID}/previews/{RESUME_ID}/page_1.png"
        client = FakeClient(rpc_results={"list_tenant_resume_previews": [{
            "id": RESUME_ID,
            "candidate_id": CANDIDATE_ID,
            "file_name": "resume.pdf",
            "file_type": "pdf",
            "preview_paths": [preview_path],
            "received_date": "2026-01-01T00:00:00Z",
            "is_latest": True,
            "raw_text": "must be discarded",
            "extracted_json": {"must": "be discarded"},
            "file_url": f"{ORG_A}/{CANDIDATE_ID}/hash_resume.pdf",
        }]})
        repository = user_storage.UserStorage(client, context(ORG_A, "viewer"))

        with self.assertRaises(user_storage.UserStorageError) as caught:
            repository.table("resumes").select("raw_text")
        self.assertEqual(caught.exception.error_code,
                         "RESUME_PRIVATE_READ_FORBIDDEN")

        rows = repository.list_resume_previews(
            candidate_id=CANDIDATE_ID, latest_only=True)
        self.assertEqual(rows[0]["preview_paths"], [preview_path])
        self.assertTrue({"raw_text", "extracted_json", "file_url"}.isdisjoint(rows[0]))
        self.assertEqual(client.rpc_calls[0], ("list_tenant_resume_previews", {
            "p_organization_id": ORG_A,
            "p_candidate_id": CANDIDATE_ID,
            "p_latest_only": True,
        }))

    def test_35_viewer_preview_authorization_uses_registered_preview_rpc(self):
        preview_path = f"{ORG_A}/{CANDIDATE_ID}/previews/{RESUME_ID}/page_1.png"
        client = FakeClient(rpc_results={"is_registered_resume_preview": True})
        repository = user_storage.UserStorage(client, context(ORG_A, "viewer"))
        safe_path, is_preview = repository._authorized_object(
            preview_path, allow_preview=True)
        self.assertEqual(safe_path, preview_path)
        self.assertTrue(is_preview)
        self.assertEqual(client.rpc_calls[0], (
            "is_registered_resume_preview", {"object_name": preview_path}))

    def test_36_rls_denies_viewer_base_resume_rows(self):
        rls = (ROOT / "migrations" / "004_tenant_rls_policies.sql").read_text(
            encoding="utf-8").lower()
        storage = (ROOT / "migrations" / "005_storage_tenant_policies.sql").read_text(
            encoding="utf-8").lower()
        self.assertIn("create or replace function public.list_tenant_resume_previews", rls)
        self.assertIn("raw_text/extracted_json", rls)
        self.assertIn("drop policy if exists tenant_select on public.resumes", rls)
        self.assertIn("array['owner','admin','recruiter']", rls)
        self.assertIn("guard_authenticated_resume_private_update", rls)
        self.assertIn("resume_previews_worker_only", rls)
        self.assertIn("jsonb_array_elements_text", rls)
        self.assertIn("public.is_registered_resume_preview(name)", storage)

    def test_37_user_repository_rejects_service_key_in_public_slot(self):
        with patch.object(user_storage.config, "SUPABASE_PUBLISHABLE_KEY",
                          "sb_secret_test_only"), \
                patch.object(user_storage.config, "SUPABASE_ANON_KEY", ""):
            with self.assertRaises(user_storage.UserStorageError) as caught:
                user_storage._public_key()
        self.assertEqual(caught.exception.error_code,
                         "SUPABASE_PUBLIC_KEY_PRIVILEGED")

    def test_38_gmail_secret_reference_cannot_cross_tenant(self):
        client = FakeClient(rows_by_table={"organization_integrations": [{
            "id": INTEGRATION_ID,
            "organization_id": ORG_A,
            "provider": "gmail",
            "external_account_id": "masked@example.invalid",
            "secret_reference": f"tenant-secret://{ORG_B}/gmail",
            "configuration": {},
            "is_active": True,
        }]})
        with patch.object(service_storage.config, "SUPABASE_URL", "https://unit.test"), \
                patch.object(service_storage.config, "SUPABASE_SERVICE_KEY", "service-test"):
            repository = service_storage.ServiceStorage(
                ORG_A, integration_id=INTEGRATION_ID,
                client_factory=lambda *_args: client)
        with self.assertRaises(service_storage.ServiceStorageError) as caught:
            repository.gmail_integration()
        self.assertEqual(caught.exception.error_code,
                         "GMAIL_SECRET_REFERENCE_SCOPE_INVALID")

    def test_39_storage_migration_is_copy_only_and_dry_run_by_default(self):
        source = (ROOT / "scripts" / "migrate_storage_to_tenants.py").read_text(
            encoding="utf-8")
        tree = ast.parse(source)
        method_calls = {
            node.func.attr for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        self.assertNotIn("remove", method_calls)
        self.assertNotIn("delete", method_calls)
        self.assertIn('default="dry-run"', source)
        self.assertIn("ROLLBACK_MANIFEST_ALREADY_EXISTS", source)
        self.assertIn("SOURCE_HASH_MISMATCH", source)
        self.assertIn("TARGET_HASH_MISMATCH", source)
        self.assertIn("ROLLBACK_SOURCE_HASH_MISMATCH", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
