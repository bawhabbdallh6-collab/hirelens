# Tenant Provisioning — Test Report

Date: 2026-07-20 · Branch `feature/tenant-auto-provisioning`. All tests are
offline, deterministic, Windows-compatible, and use a real on-disk SQLite DB in
a tempdir (not in-memory). Runnable via `python -m unittest discover -s scripts`
(pytest-compatible `unittest.TestCase`).

## New suites (55 tests, all passing)
| Module | Tests | Covers (spec scenarios) |
|--------|------:|-------------------------|
| `test_provisioning_state_machine.py` | 8 | allowed/illegal transitions, resume target, terminals (14) |
| `test_payment_idempotency.py` | 5 | unconfirmed payment rejected; 10× webhook → 1 tenant; 10× idempotency key → 1 job (2,3,4) |
| `test_tenant_provisioning.py` | 6 | full happy path; deterministic project ref; not-active-before-Gmail; active after (1,12,13) |
| `test_seat_limits.py` | 7 | admin counts; case/space dedup; over-limit rejected; no fabricated users; enterprise override (10,11) |
| `test_admin_invitation_security.py` | 5 | no password/token in invitation, audit, step metadata, serialized output (15) |
| `test_provisioning_recovery.py` | 7 | create_project fail→retry; migration #4 fail→resume; worker restart; no duplicate admin/user invites; safe_cleanup; job locking; dead-letter (5,6,7,8,9,18,19,20) |
| `test_gmail_onboarding_state.py` | 4 | pause at waiting_for_email_connection; conjunctive gate; active only after Gmail (12,13) |
| `test_tenant_security_contract.py` | 13 | real client disabled by default & when enabled; no secrets in events/logs; redaction; migrations RLS+policies+FK indexes+unique+definer search_path (16,17) |

**Coverage of the 20 required scenarios:** all covered (mapping above).

## Full-suite regression
- `python -m compileall src dashboard scripts` — clean.
- `python -m unittest discover -s scripts -p "test_*.py"` — **566/566 OK**
  (511 pre-existing + 55 new; zero regressions).
- `python scripts/production_readiness_check.py` — **PASS=70, FAIL=0**, verdict
  `LOCAL SIMULATION PASS / STAGING VALIDATION REQUIRED / PRODUCTION NOT ENABLED`.
- `python scripts/run_tenant_provisioning_demo.py` — full journey to `active`,
  exit 0, no secrets printed.

## Notes
- `pytest` is not installed in this environment; the suites are written as
  `unittest.TestCase` so they run under both `unittest discover` (the project's
  gate) and `pytest` if added later. No test was skipped or weakened.
