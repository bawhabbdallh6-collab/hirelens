# HireLens — Threat Model (STRIDE)

Date: 2026-07-20 · Branch: `feature/automated-onboarding`

## Sensitive assets
Résumés & candidate PII · company/CR records · billing & invoices · **Gmail refresh tokens** ·
OAuth client secret · Moyasar secret key · Supabase `service_role` · user sessions/JWTs ·
Storage objects · logs & audit events · backups · AI prompts/responses.

## Trust boundaries
Browser → Streamlit (public site + authenticated dashboard) → Supabase Auth / PostgreSQL(RLS)
→ Storage → Edge Functions → Workers (Edge + trusted host) → Google OAuth/Gmail · Moyasar ·
AI provider · email provider · file parsers · exported Excel.

Key boundary invariants (verified):
- The **dashboard process holds no privileged secret** (`config.py` strips service/Moyasar/
  worker/Google secrets; user client uses the publishable key only).
- **RLS is the last line** for user-scoped reads/writes; service RPCs are `revoke`d from
  `authenticated`/`anon`.
- Refresh tokens cross into **Vault only**; the table stores `vault_secret_id`.

## Attackers → STRIDE (entry · scenario · impact · current control · gap · fix · test)

| # | Attacker | STRIDE | Scenario | Current control | Gap / Fix | Test |
|---|----------|--------|----------|-----------------|-----------|------|
| T1 | Anonymous | DoS | Email a max-ratio DOCX to a tenant inbox; worker OOM | file_security magic+size gate | **Gap→Fixed** HL-SEC-001 bounded-read archive guard | `test_security_file_handling` |
| T2 | Anonymous | DoS | Upload/email PDF with giant MediaBox → pixmap bomb | preview scale bounded | **Gap→Fixed** HL-SEC-002 render-area guard | idem |
| T3 | Malicious CV author | Tampering | CV cell `=cmd`/`\t=cmd` executes in exported Excel | `safe_excel_value` (= + - @) | **Gap→Fixed** HL-SEC-003 add tab/CR/LF | idem |
| T4 | Tenant A user | Info disclosure / BOLA | Read/modify Tenant B candidates/jobs/invoices | RLS + `SECURITY DEFINER(search_path='')` + org re-derivation from `auth.uid()` | No gap found | `test_multitenancy` |
| T5 | Viewer role | EoP | Perform owner/admin action | RBAC in Python **and** DB policies/`has_organization_role` | No gap found | `test_rbac`, `test_multitenancy` |
| T6 | Stolen AAL1 session | Spoofing/EoP | Access dashboard / billing without MFA | AAL2 required in Backend + restrictive RLS policy | Needs staging proof of RLS AAL2 policy | `test_mfa` |
| T7 | Payment forger | Tampering | Fake success redirect / callback to activate | server-side Moyasar fetch; amount+currency+reservation match; idempotent RPC; redirect activates nothing | No gap found | `test_billing`, `test_onboarding` |
| T8 | OAuth attacker | Spoofing/CSRF | Forge/replay `state`, cross-tenant callback | single-use hashed `state` bound to user/org/integration; email match; server code exchange | No gap found | `test_onboarding` |
| T9 | Prompt-injection via CR/CV | Tampering | "ignore instructions" in document steers AI | data-vs-instruction separation; strict output allowlist; re-validated; failure→warning | Impact bounded to suggestions | `test_onboarding` (AI) |
| T10 | Compromised dependency | Supply chain | Malicious pin / CVE | `requirements.lock` pinned `==`; pip-audit **0 CVEs** | Deno remote imports need `deno` verify (staging) | pip-audit run |
| T11 | Log/backup thief | Info disclosure | Read tokens/PII from logs | safe-log codes, masked PII, no raw payload/token stored | No gap found (residual: log storage ACL = ops) | manual review |
| T12 | Worker race | Tampering | Double-provision / double-charge | `FOR UPDATE SKIP LOCKED` + lease hash + idempotency keys | No gap found | `test_worker_automation` |

## Official Security Sources
Primary/official standards consulted and the principle applied (knowledge current to the
audit date; consult live pages for any versioned change):

| Source | Principle applied | Files / tests affected |
|--------|-------------------|------------------------|
| OWASP ASVS (V1/V5/V12) | input validation, file handling, output encoding as verifiable requirements | file_security, extract_text, excel_export + tests |
| OWASP File Upload Cheat Sheet | allowlist + magic + type agreement; server-generated names; private storage; archive-bomb limits | HL-SEC-001/002, `SECURITY-FILE-HANDLING-REVIEW.md` |
| OWASP CSV/Formula Injection guidance | neutralize leading `= + - @` **and** tab/CR/LF | HL-SEC-003 |
| OWASP SSRF Prevention | provider URL host-allowlist over HTTPS | moyasar.ts review |
| OWASP Auth / Session / Authorization Cheat Sheets | AAL2, single-use hashed tokens, server-side authz, no user-supplied org/role | T5–T8 reviews |
| OWASP Logging / Secrets Management | no secrets/PII in logs; secrets in Vault/manager; strip from process | T11, config.py review |
| Supabase RLS / Storage / Vault / Edge / MFA docs | RLS on all exposed tables, `SECURITY DEFINER` `search_path=''`, private buckets, Vault for tokens, AAL2 | `SECURITY-SQL-REVIEW.md` |
| Google OAuth web-server flow & Gmail scopes | server-side code exchange, single-use state, least scope, offline access, no secret in browser | OAuth review |
| Moyasar invoices/callback docs | never trust client amount/status; server fetch + verify; idempotent | T7 |
| PyPA / Bandit / pip-audit docs | pinned deps, SAST, dependency CVE audit run locally | SBOM, tool runs |
