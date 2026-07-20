# Tenant Provisioning — State Machine

Source of truth: `src/provisioning_state_machine.py`. Only the transitions below
are permitted; anything else raises `IllegalTransitionError` (fail closed).

## States (18)
`pending_payment`, `payment_confirmed`, `queued`, `validating_request`,
`creating_project`, `waiting_for_project`, `applying_migrations`,
`configuring_storage`, `configuring_security`, `deploying_functions`,
`creating_admin`, `sending_user_invites`, `waiting_for_email_connection`,
`active`, `failed_retryable`, `manual_review`, `suspended`, `cancelled`.

## Happy path
```
pending_payment ─▶ payment_confirmed ─▶ queued ─▶ validating_request
  ─▶ creating_project ─▶ waiting_for_project ─▶ applying_migrations
  ─▶ configuring_storage ─▶ configuring_security ─▶ deploying_functions
  ─▶ creating_admin ─▶ sending_user_invites ─▶ waiting_for_email_connection
  ─▶ active
```

## Failure & recovery
- **Any operational state** (`validating_request` … `sending_user_invites`,
  `waiting_for_email_connection`) may transition to `failed_retryable`
  (transient) or `manual_review` (fatal).
- `failed_retryable` may resume to **any operational state** (the last safe
  step) — but **never directly to `active`**.
- `manual_review` may be re-queued after a human fix, or `cancelled`.
- After `active`: `active ⇄ suspended`, and either may go to `cancelled`.
- `active` and `cancelled` are terminal (no further automatic transitions).

## Activation gate (conjunctive, fail-closed)
`waiting_for_email_connection → active` requires **all** of:
1. project healthy (database + auth + storage + functions),
2. migrations applied,
3. security (RLS/policies) configured,
4. admin invitation created,
5. **Gmail connected**.
Missing any one keeps the tenant in `waiting_for_email_connection`. Implemented
in `src/tenant_health.py::ActivationGate`.

## Gmail integration lifecycle
`not_started → authorization_pending → connected` (and `token_expired`,
`revoked`, `error`). The provisioner sets `authorization_pending` when it pauses;
`confirm_email_connection` sets `connected` and, only if the gate passes,
activates the tenant.

## Resume rule
`resume_target(completed_states)` returns the next incomplete step in the happy
path (or `waiting_for_email_connection` when all are done). The provisioner
records each completed step and skips it on re-run, giving exactly-once effect
under at-least-once execution.
