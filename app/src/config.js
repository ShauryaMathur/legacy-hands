// Roles allowed to open a Fixed Deposit at all. Cashier is deliberately excluded so
// a cashier hitting this action produces the "permission denied" business outcome
// from bank-app-plan.md Section 7.
const FD_ALLOWED_ROLES = ['teller', 'assistant_manager'];

// Roles whose FD-open completes immediately vs. goes to a pending ApprovalRequest.
const FD_AUTO_APPROVE_ROLES = ['assistant_manager'];

const FD_INTEREST_RATES = {
  6: 5.5,
  12: 6.5,
  24: 7.0,
  36: 7.5,
};

const FD_TENURE_OPTIONS = [6, 12, 24, 36];

// Business-logic minimum, enforced server-side in fdOperations.js's validateFdInput --
// not just a UI hint. Configurable here, not hardcoded in the check itself, so changing
// the policy doesn't mean hunting through route code for a magic number.
const FD_MIN_PRINCIPAL_AMOUNT = 10000;

// Roles allowed to open a brand-new account. Same actors as FD_ALLOWED_ROLES today, but
// kept as its own knob (not reused) since the two features may diverge later and there's
// no reason to couple them just because they happen to match right now.
const ACCOUNT_OPEN_ALLOWED_ROLES = ['teller', 'assistant_manager'];

const ACCOUNT_OPENING_ID_PROOF_TYPES = ['aadhaar', 'pan'];

module.exports = {
  FD_ALLOWED_ROLES,
  FD_AUTO_APPROVE_ROLES,
  FD_INTEREST_RATES,
  FD_TENURE_OPTIONS,
  FD_MIN_PRINCIPAL_AMOUNT,
  ACCOUNT_OPEN_ALLOWED_ROLES,
  ACCOUNT_OPENING_ID_PROOF_TYPES,
};
