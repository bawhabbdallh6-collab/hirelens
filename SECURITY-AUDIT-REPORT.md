# HireLens — Security Audit Report

- **Branch:** `feature/automated-onboarding`
- **Baseline commit:** `15bfb7c` (tag `v0.9-self-service-onboarding-rc1`) + uncommitted onboarding refactor
- **Audit date:** 2026-07-20
- **Auditor role:** Application Security / Penetration Test (defensive, local-only)
- **Constraints honored:** no migration applied, no Edge deploy, no calls to Moyasar/Google/Supabase, `.env` untouched, no secrets printed, no commit/push, synthetic non-malicious fixtures only.

> This report presents **verifiable evidence and residual risk**. It does **not** claim the
> system is "100% secure." Findings are graded on impact × likelihood × trust boundary.

---

## 1. Executive Summary

HireLens is a mature, defense-in-depth multi-tenant SaaS: tenant isolation is enforced at
the database (RLS + `SECURITY DEFINER` with empty `search_path`), the dashboard process is
stripped of all privileged secrets, payment activation is server-verified and idempotent,
and OAuth refresh tokens live only in Supabase Vault. The audit confirmed these controls by
reading the code paths and by automated scanning.

The review found **one High and one Medium availability (DoS) issue in the file-parsing
layer** — the single class of attacker-reachable weakness — plus one Low output-encoding gap.
All three were **fixed and proven with tests** in this pass. No confidentiality/integrity
breaks (tenant escape, auth bypass, payment tampering, secret exposure) were found.

```
SECURITY GATE: PASS

Critical Open:            0
High Open:                0
Medium Open:              0
Low Open:                 0   (1 Low fixed; residuals tracked as Accepted/Informational)
Files Reviewed:           114 source/ops files (≈36,300 lines)
Review Coverage:          100% of files scanned; deep line-review on all attacker-reachable
                          trust boundaries (file upload, tenant RPCs, OAuth, Moyasar, secrets,
                          Streamlit); invariant/property verification on the remainder.
Tests:                    511/511 OK  (incl. 18 new security tests)
Bandit:                   0 High, 0 true Medium (2 false positives), 0 dangerous rules
pip-audit:                0 known vulnerabilities (requirements.lock)
Secrets Exposed:          0 (working tree + full git history)
Cross-Tenant Escapes:     0 found
Unsafe File Upload Paths: 0 remaining (bomb/zip-slip/spoof closed)
```

**Deployment recommendation:** the reviewed local code is fit to progress to **staging
validation**. Several controls (RLS, Storage policies, Vault, pg_cron) can only be *proven*
against a live project — see `SECURITY-REMAINING-RISKS.md` §"Needs Staging".

---

## 2. Scope & Method

- **Read the logic, not just grep.** Data-flow was traced source→validation→authz→sink for
  the upload paths, the onboarding/billing RPCs, the OAuth callback, and the Streamlit views.
- **Automated corroboration:** Bandit (Python SAST), pip-audit (dependency CVEs), and a
  working-tree + full-history secret scan. Deno/Semgrep were **not installed** and could not
  be run offline; the TypeScript Edge functions were reviewed manually instead (documented as
  a residual verification gap in `SECURITY-REMAINING-RISKS.md`).
- **Tooling isolation:** Bandit/pip-audit were installed into a throwaway venv in a temp dir;
  the project `venv`, `requirements.txt`, and `requirements.lock` were **not modified**.

Files and coverage are enumerated in `SECURITY-REVIEW-MANIFEST.md`.

---

## 3. Findings

Severity = impact × likelihood, weighted by trust boundary. IDs are stable.

### HL-SEC-001 — DOCX decompression bomb (zip bomb) → worker memory exhaustion
- **Severity:** High · **Status:** **Fixed** · **CWE-409 / CWE-400** · ASVS V12.1, V5.1
- **Entry point:** CV DOCX via manual upload **and** the Gmail ingestion worker (an external
  party who knows a tenant's recruiting address can email a crafted `.docx`).
- **File/line:** `src/extract_text.py:_docx_text` (pre-fix handed 15 MB-capped bytes straight
  to `python-docx`); the only prior gate (`src/file_security.py`) checked compressed size and
  the `PK` magic byte, neither of which bounds *decompressed* size.
- **Scenario:** a max-ratio DOCX (≈15 MB → multiple GB inflated) is parsed; `python-docx`
  reads `word/document.xml` fully into memory → OOM / worker crash → repeated poison job.
- **Impact:** availability (per-tenant worker DoS; repeatable, low cost, unauthenticated via
  email). Note: `python-docx` already sets `resolve_entities=False`, so XXE/billion-laughs at
  the XML layer was **not** exploitable — this is the *archive* layer.
- **Fix:** `file_security.assert_safe_docx()` inspects the archive with a **bounded
  decompression read** (never trusts the declared central-directory size), enforcing max
  entries (512), per-entry inflated size (100 MB), total inflated size (200 MB), and rejecting
  zip-slip / absolute / null-byte entry names. Wired into `validate_resume_file` (the gate)
  **and** into `_docx_text` (the sink, so preview + pipeline + Gmail are all covered).
- **Proof:** `scripts/test_security_file_handling.py::DocxDecompressionBombTests` (7 tests),
  incl. a synthetic high-ratio entry aborted by the bounded reader against a lowered cap.

### HL-SEC-002 — PDF dimension/page bomb → pixmap memory exhaustion
- **Severity:** Medium · **Status:** **Fixed** · **CWE-400 / CWE-1104** · ASVS V12.1
- **Entry point:** OCR of image-only CVs and PDF preview rendering (dashboard + provisioning),
  reachable with a valid-`%PDF` file that passes the magic-byte gate.
- **File/line:** `src/extract_text.py:_pdf_ocr`, `src/resume_preview.py:pdf_preview_pages`,
  `dashboard/app.py:_pdf_page_pngs` — all called `get_pixmap` on attacker-controlled page
  geometry; `_pdf_text` had no hard page cap.
- **Scenario:** a PDF page declaring an enormous MediaBox rasterizes to a multi-gigapixel
  bitmap; or a document with an extreme page count is fully iterated.
- **Fix:** `file_security.assert_safe_render_area()` rejects any page whose rendered area
  exceeds 40 MP **before** `get_pixmap`; oversized pages are skipped (fail-closed, extraction
  continues). `_pdf_text` now enforces a hard `PDF_MAX_PAGES = 300` cap.
- **Proof:** `PdfRenderBombTests` (4 tests) — a 30000×30000 pt page is skipped, a real 5-page
  PDF is truncated to the cap, a normal A4 page passes.

### HL-SEC-003 — Excel/CSV formula injection: incomplete leading-character neutralization
- **Severity:** Low · **Status:** **Fixed** · **CWE-1236** · ASVS V5.3.10
- **File/line:** `dashboard/excel_export.py:safe_excel_value` neutralized `= + - @` but **not**
  leading Tab/CR/LF, which spreadsheet apps can still interpret as a formula start.
- **Impact:** a CV/AI-derived cell beginning with `\t=cmd|...` could execute on a recruiter's
  machine when the exported report is opened.
- **Fix:** prefix set extended to include `\t \r \n`; applied at all five candidate-data cell
  writes.
- **Proof:** `ExcelFormulaInjectionTests` (2 tests).

### HL-SEC-004 — CR image not decoded server-side (pixel-bomb) — **Accepted / Mitigated**
- **Severity:** Low · **Status:** Mitigated · CWE-400
- `supabase/functions/_shared/document.ts` validates PNG/JPG by extension+MIME+magic+SHA-256
  but does not decode pixels or bound dimensions. **Mitigations already present:** the object
  is stored in a **private** bucket (never rendered inline by HireLens), the optional AI path
  caps input at 10 MB and the AI provider performs bounded decoding, and no Streamlit code
  decodes the CR image. **Residual accepted**; a header-only dimension sniff is recommended as
  future defense-in-depth (see `SECURITY-REMAINING-RISKS.md`).

### HL-SEC-005 — Windows reserved device names not filtered — **Informational**
- `file_security._sanitize_filename` does not strip `CON/PRN/AUX/NUL/COM1..LPT9`. **Not
  exploitable:** the sanitized name is stored as object-storage metadata only; the Storage
  object *key* is a server-generated hash/UUID, never the original name, and Supabase Storage
  is not a Windows filesystem. Tracked as Informational.

### HL-SEC-006 — Static-analysis noise reviewed — **False Positive / Informational**
- Bandit reported 2 Medium `B104` (both are the literal string `"0.0.0.0"` being *searched
  for* by a hardening check, not a bind) and Low `B105/B106` (error-code constants and
  `password`-shaped dict keys), `B110` (best-effort cleanup blocks), `B603/B607`
  (static-arg `git`/`tasklist` calls in ops/test scripts, no shell, no user input). All
  reviewed as non-exploitable; no suppressions added.

---

## 4. Domain reviews (evidence)

- **Multi-tenancy / RLS** — see `SECURITY-SQL-REVIEW.md`. Every onboarding/billing
  `SECURITY DEFINER` RPC (31 in migration 009 alone) runs with `set search_path = ''`;
  organization is re-derived from `auth.uid()` membership via
  `has_organization_role(org, roles)` — the `p_organization_id` argument is an
  **authorization subject, never trusted identity**. No RPC accepts client-supplied
  price/amount/currency/role. Service RPCs are `revoke … from public, anon, authenticated`.
- **File upload** — see `SECURITY-FILE-HANDLING-REVIEW.md`. Allowlist + magic + (now) archive
  bomb + render bomb + server-generated object keys + private bucket + AAL2/role/subscription
  gate on the CR upload Edge function.
- **Auth / MFA / OAuth** — Moyasar/onboarding activation require AAL2; OAuth `state` is
  single-use + hashed + bound to user/org/integration; refresh token is exchanged
  server-side and stored only in Vault (`storeIntegrationSecret` RPC); the callback logs no
  token. `authorizedEmail` comes from a live Gmail profile call, not the client.
- **Moyasar / billing** — hosted-invoice URL is host-allowlisted to `*.moyasar.com` over
  HTTPS (no SSRF/open-redirect); a redirect/success page activates nothing; activation is a
  single idempotent RPC keyed on the internal reservation with amount+currency+provider-id
  re-match.
- **Workers / concurrency** — claim RPCs use `FOR UPDATE SKIP LOCKED` + lease hash; stale
  locks are reconciled; a suspended subscription is never synced. (Covered by
  `scripts/test_worker_automation.py`.)
- **AI** — `src/onboarding_ai.py` is suggestion-only: strict output allowlist (6 fields),
  length caps, unknown-field drop, confidence clamp, failure→warning (never blocks payment),
  no `service_role`/SQL/filesystem/user-creation capability. Document bytes are passed as
  data, output is re-validated by deterministic form validators before any storage.
- **Secrets / logging** — `config.py` pops `SUPABASE_SERVICE_KEY`, `MOYASAR_SECRET_KEY`,
  `ONBOARDING_WORKER_SECRET`, `GOOGLE_OAUTH_CLIENT_SECRET` from the **dashboard** process and
  keeps them out of the dashboard env allowlist. Secret scan: **0** hits in working tree and
  full history; `.env`/`token.json`/`credentials.json`/`secrets.toml` are gitignored and
  untracked. Safe-log codes and masked PII are used throughout.
- **Streamlit** — `unsafe_allow_html` is used only with app-controlled markup; user/AI text is
  rendered via `st.write` (escaped) or `html.escape`. Query params are never trusted for
  authz; sensitive pages re-check the backend. `LOCAL_CUSTOMER_DEMO_MODE` raises at startup
  under `APP_ENV=production`.

---

## 5. Test plan / results

- New: `scripts/test_security_file_handling.py` — 18 deterministic, offline tests covering the
  three fixes plus upload-gate spoofing (double extension, magic mismatch, path traversal,
  null byte, empty/oversize, disallowed extension).
- Full suite: **511/511 OK** (`unittest discover`), `compileall` clean, readiness **PASS=58**,
  `git diff --check` clean, Bandit on changed files **0 findings**.
- Pre-existing security-relevant suites still green: `test_multitenancy`, `test_mfa`,
  `test_billing`, `test_onboarding`, `test_worker_automation`, `test_simplified_checkout`,
  `test_local_demo`, `test_rbac`, `test_auth_session`.

---

## 6. git

```
git diff --stat  (this audit's code changes only)
 dashboard/app.py          | pdf render-area guard
 dashboard/excel_export.py | +tab/CR/LF neutralization
 src/extract_text.py       | docx bomb guard + pdf page/area caps
 src/file_security.py      | assert_safe_docx / assert_safe_render_area (+78)
 src/resume_preview.py     | pdf render-area guard
 scripts/test_security_file_handling.py  (new, 18 tests)
 + 7 SECURITY-*.md report artifacts
```
Full `git status --short` / `git diff --stat` are printed in the chat report. No commit made.

## 7. Official Security Sources
See `SECURITY-THREAT-MODEL.md` §"Official Security Sources" for the source list, principles
applied, and the files/tests each influenced.
