# Security SQL Review (migrations 001–009, review-only)

Date: 2026-07-20. Migrations were **read, not applied**. Focus: RLS coverage, `SECURITY
DEFINER` safety, grant hygiene, client-trust boundaries, idempotency/locking.

## Verified invariants (evidence)

1. **`SECURITY DEFINER` + empty `search_path`.** In migration 009 (the new "simplify
   checkout"): `security definer` occurrences = 31, `set search_path = ''` = 31, and **no**
   non-empty `set search_path` line exists. The same pattern holds in 004/006/007/008
   (spot-verified). This blocks function/search-path hijacking (CWE-426/CWE-427).

2. **Organization is an authorization *subject*, not trusted identity.** RPCs take
   `p_organization_id` but immediately gate on
   `has_organization_role(p_organization_id, array['owner','admin'])`, which itself joins
   `organization_members` on `auth.uid()`. A caller passing another tenant's id fails the
   membership check. No RPC trusts a client-supplied **role, price, amount, currency, or
   status** (grep for `p_amount/p_price/p_currency/p_role/p_status` in 009 = none).

3. **Service-only functions are revoked.** Provisioning/notification/sync/reconcile/vault
   RPCs are `revoke all … from public, anon, authenticated` (and where a public read is
   intended, e.g. plan catalogue / public status, execution is granted narrowly to `anon`
   with allowlisted output columns only).

4. **RLS on exposed tables.** Tenant tables enable RLS with `WITH CHECK` on writes and a
   restrictive AAL2 policy; migration 009 adds **no new tables** (alters + functions only),
   so its "0 `enable row level security`" is expected and correct — the tables it touches
   already had RLS enabled in 001/006/007.

5. **Idempotency & locking.** Worker claims use `FOR UPDATE SKIP LOCKED` with a lease-hash
   column; provisioning, notification (`dedupe_key`), subscription, and payment
   (`provider_payment_id`, reservation) have unique constraints; the reconciler releases
   only leases past their TTL. Prevents double-claim, double-charge, duplicate
   notifications, duplicate subscriptions.

6. **No dynamic SQL / injection.** No `execute format(... || user_input ...)` building
   identifiers from untrusted input; object names are schema-qualified. Bandit reported no
   `B608` string-built SQL on the Python side; storage/user_storage build PostgREST filters,
   not raw SQL.

7. **Vault.** Refresh tokens are written via a definer RPC that stores into Vault and returns
   only `vault_secret_id`; the read RPC is service-only and scopes the secret name by the
   trusted `organization_id`. The public table grant excludes the secret column set.

## Residual (needs live proof — see REMAINING-RISKS)
- RLS/Storage policies and the AAL2 restrictive policies can only be *behaviorally* proven on
  a live project with A/B/no-membership JWTs. Offline tests assert the code contracts; a
  staging run must assert the database actually denies cross-tenant SELECT/UPDATE/DELETE/RPC
  and Storage reads.
- `pg_cron`/`pg_net` scheduling (008) and Vault availability are environment preconditions the
  migration guards with fail-closed `raise exception`, but their correct wiring is a staging
  check.
