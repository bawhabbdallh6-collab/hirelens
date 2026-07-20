# Remaining Risks & Staging Requirements

Date: 2026-07-20. This audit does **not** claim the system is fully secure. Below are the
honest residuals after the local review and fixes.

## Accepted / low residual (code)
| ID | Risk | Why accepted | Recommended future control |
|----|------|--------------|----------------------------|
| HL-SEC-004 | CR PNG/JPG not pixel-decoded (dimension bomb at AI/download time) | private bucket, not rendered by HireLens, AI byte-cap, magic+MIME+hash checked | header-only IHDR/SOFn dimension sniff in `_shared/document.ts` |
| HL-SEC-005 | Windows reserved device names not filtered | object key is a server hash, not the name; object storage ≠ Windows FS | add reserved-name filter to `_sanitize_filename` (defense-in-depth) |
| — | `requirements.txt` loose pins | install target is the fully-pinned `requirements.lock` | enforce `pip install -r requirements.lock` + `--require-hashes` in CI |

## Needs staging (cannot be proven offline)
These controls exist in code/SQL but their **runtime behavior** must be verified against a
live Supabase project (never production data) before go-live:

1. **RLS behavioral A/B/C tests** — with real JWTs for Tenant A, Tenant B, and a
   no-membership user, assert the database itself denies cross-tenant SELECT/INSERT/UPDATE/
   DELETE/RPC and Storage object reads (including signed-URL generation for a foreign path).
2. **AAL2 restrictive policies** — confirm an AAL1 JWT is denied at the DB for billing/
   profile/tenant tables, not merely in the backend.
3. **Storage** — bucket is private, `file_size_limit`/`allowed_mime_types` set,
   `storage.objects` RLS matches the org-prefixed path; downloads send
   `Content-Disposition: attachment` + `X-Content-Type-Options: nosniff`.
4. **Vault** — service-only read RPC works, decrypted secrets are not exposed via any view,
   and token deletion on integration disconnect actually removes the secret.
5. **Moyasar & OAuth end-to-end** — sandbox callbacks: duplicate/out-of-order/delayed
   callbacks are idempotent; forged state/expired state/email-mismatch are rejected.
6. **Workers/pg_cron/pg_net** — schedules fire, concurrent dispatchers don't double-process,
   stale leases recover; a suspended subscription is never synced.
7. **Deno** — `deno check` + `deno lint` clean; commit a `deno.lock`.

## Operational (deployment layer — not in repo)
No CI/CD, Dockerfile, or reverse-proxy config is tracked, so the following are **ops
responsibilities** to configure and test at the edge/proxy:
- TLS (HSTS), and response security headers: `Content-Security-Policy` (incl.
  `frame-ancestors`), `X-Content-Type-Options: nosniff`, `Referrer-Policy`,
  `Permissions-Policy`, `Cache-Control: no-store` for authenticated pages.
- Streamlit XSRF/CORS must remain enabled (do not disable in `config.toml`); the health/
  readiness endpoints must not leak versions, table names, secrets, or stack traces.
- Rate limits / WAF at the edge for the public onboarding endpoints; body-size and timeout
  limits at the proxy in front of Edge Functions.
- Secret rotation runbook (Moyasar key, OAuth client secret, worker secret, service_role) and
  log/backup access control + retention.

## Not tested this pass
Full line-by-line reading of all ≈36k lines was not performed; review was **prioritized by
trust boundary**. Lower-risk modules received property/invariant verification and automated
scanning rather than deep manual reads. No third-party penetration test or DAST was performed.
