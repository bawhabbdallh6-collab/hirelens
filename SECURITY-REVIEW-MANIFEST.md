# Security Review Manifest

Date: 2026-07-20 · Branch `feature/automated-onboarding`

Legend — **Review type:** `Deep` = line-by-line data-flow read · `Prop` = property/invariant
verification (targeted read + grep + tool) · `Scan` = automated (Bandit/pip-audit/secret).
Excluded: `venv/`, `.git/`, `__pycache__/`, build artifacts. No binary source files are
tracked (verified via `git ls-files`).

## Coverage totals
- Python `src/` — 28 files, ≈9,846 lines
- Python `dashboard/` — 9 files, ≈5,414 lines
- Python `scripts/` — 25 files, ≈8,376 lines
- SQL `migrations/` — 14 files, ≈9,793 lines
- Edge `supabase/functions/**/*.ts` — 28 files, ≈2,817 lines
- Config/ops — `supabase/config.toml`, `.env.example`, `.gitignore`, `requirements.lock`,
  `requirements.txt`, `run_email_watcher.bat`, `scripts/*.ps1`, `*.md` runbooks
- **Total reviewable ≈ 36,300 lines across 114 files.** Every file was at least Bandit/secret
  **Scan**ned or property-checked; the attacker-reachable boundaries received **Deep** review.

## Highest-risk files (Deep review)
| Path | Lines | Type | Trust it carries | Finding |
|------|------:|------|------------------|---------|
| `src/file_security.py` | 148 | Deep | upload gate | HL-SEC-001/002 fix |
| `src/extract_text.py` | 149 | Deep | PDF/DOCX parser sink | HL-SEC-001/002 fix |
| `src/resume_preview.py` | 33 | Deep | pixmap render | HL-SEC-002 fix |
| `dashboard/excel_export.py` | 558 | Deep | export encoding | HL-SEC-003 fix |
| `dashboard/app.py` | 2.5k | Deep (auth/preview/query-params) | dashboard authz + render | HL-SEC-002 fix |
| `supabase/functions/company-profile-cr-upload/index.ts` | 100 | Deep | CR upload authz | HL-SEC-004 (mitigated) |
| `supabase/functions/_shared/document.ts` | 61 | Deep | CR validation | HL-SEC-004 |
| `src/onboarding_ai.py` | 224 | Deep | AI boundary | clean |
| `src/service_storage.py` / `src/user_storage.py` / `src/tenant_context.py` | ~1.5k | Deep | tenant scoping | clean |
| `migrations/007–009_*.sql` | ~7k | Deep/Prop | RLS + RPC authz | clean (see SQL review) |
| `supabase/functions/moyasar-callback`, `onboarding-create-invoice`, `_shared/moyasar.ts` | ~300 | Deep | payment verify | clean |
| `supabase/functions/google-oauth-*`, `_shared/google.ts` | ~350 | Deep | OAuth + Vault | clean |
| `supabase/functions/_shared/{auth,http,security,crypto,db,validation}.ts` | ~500 | Deep | Edge trust primitives | clean |
| `src/config.py` | 200 | Deep | secret stripping | clean |
| `src/onboarding_workers.py` + `provision-customer`/`notification-worker`/`integration-sync-worker` | ~1k | Deep | concurrency/lease | clean |

## Property/invariant-checked (Prop)
`migrations/001–006`, `rbac.py`, `auth_client.py`, `runtime_security.py`, `ingestion_lock.py`,
`safe_log.py`, `matcher.py`, `cv_detect.py`, `pipeline.py`, `manual_upload.py`, remaining
`dashboard/*.py` and `scripts/*.py`, `supabase/config.toml`, `.env.example`, `.gitignore`,
PowerShell/BAT runners — verified for: RLS/definer/search_path, no client-trusted
org/role/price, no `service_role` in dashboard, no secrets, no `eval/exec/pickle/shell=True/
verify=False/string-SQL`, safe logging.

## CI/CD, Docker, reverse proxy
None present in the repo (no `.github/`, `Dockerfile`, or proxy config tracked). Deployment
hardening (TLS, security headers, WAF) is therefore an **operational** control documented in
`SECURITY-REMAINING-RISKS.md`, not code.
