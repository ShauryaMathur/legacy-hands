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

module.exports = {
  FD_ALLOWED_ROLES,
  FD_AUTO_APPROVE_ROLES,
  FD_INTEREST_RATES,
  FD_TENURE_OPTIONS,
};
