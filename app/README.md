# Legacy Bank Teller App (target surface)

Deliberately old-school, server-rendered banking back-office app. This is the **target
surface** for the computer-use automation system in this repo — not the graded
deliverable itself. See [`../bank-app-plan.md`](../bank-app-plan.md) for the full design
rationale and what's in/out of scope for the current build phase.

## Run it

From the repo root:

```
docker compose up --build
```

Then open http://localhost:3000 — first request redirects to `/login`. Schema and seed
data are created automatically on first boot (idempotent; safe to restart).

## Demo credentials

All seeded operators use the password `password123`.

| Username   | Role               | Notes |
|---|---|---|
| `cashier1` | cashier            | Cannot open FDs — hitting "Open FD" produces a 403 permission-denied page. |
| `teller1`  | teller             | Can open FDs, but they go to a pending `ApprovalRequest` instead of completing. |
| `manager1` | assistant_manager  | FDs open immediately (auto-approved); also the only role that can resolve pending requests at `/approvals`. |

## What's built (Phase 1 + approvals + new accounts)

Login, Customer Search (search by account number / name / phone), Account Detail (with
transaction history embedded via an `<iframe>`), the full Fixed-Deposit-opening flow
(form → review/confirm with a native `confirm()` dialog → success or pending-approval),
a no-op Balance Check, the Pending Approvals queue (`/approvals`, assistant-manager
only) that resolves the `ApprovalRequest`s a Teller's FD-open creates — Approve commits
the same FD a direct auto-approval would; Reject leaves it uncreated — and Open New
Account (`/accounts/new`, Teller/assistant-manager) for a customer who doesn't exist
yet: the form submits into an `account_applications` row, not `customers`/`accounts`
directly, and the very next screen is a mandatory "ID Verification Required" stop with
a single "Verify ID Proof & Open Account" action — nothing is created until that's
clicked. Unlike `/approvals`, this isn't gated by role or authority; it's gated by
needing an actual human to look at the ID proof, which is why the automation system
treats it as a different category of intervention entirely (`HUMAN_ONLY_ACTIONS`, never
bypassable, vs. `RISKY_ACTIONS`, bypassable with explicit authorization) — see the Agent
Console section of the root [`README.md`](../README.md).

Both features close loops that were originally left open (a Teller's FD request had
nowhere to go; there was no way to onboard a new customer at all), added specifically to
give the automation system more — and more varied — capabilities to exercise: a second
risky action and a two-operator workflow (approvals), and a step the agent is
categorically incapable of performing itself (new accounts).

Deposit/withdrawal and joint accounts are deliberately not built yet — see Section 0 of
`bank-app-plan.md`.

## Notes on legacy-ness

No `id`/`data-testid` attributes, table-based layouts, full page reloads on every form
submit (no client-side JS beyond the one native `confirm()` dialog), 4-minute idle
session timeout. All by design, not oversight.
