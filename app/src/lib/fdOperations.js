const { FD_INTEREST_RATES, FD_TENURE_OPTIONS, FD_MIN_PRINCIPAL_AMOUNT } = require('../config');

function computeFdMaturity(principal, tenureMonths) {
  const rate = FD_INTEREST_RATES[tenureMonths];
  const maturityAmount = principal * (1 + (rate / 100) * (tenureMonths / 12));
  const maturityDate = new Date();
  maturityDate.setMonth(maturityDate.getMonth() + tenureMonths);
  return { rate, maturityAmount, maturityDate };
}

function validateFdInput(principalRaw, tenureRaw) {
  const errors = [];
  const principal = Number(principalRaw);
  const tenure = Number(tenureRaw);

  if (!principalRaw || Number.isNaN(principal) || principal <= 0) {
    errors.push('Principal amount must be a positive number.');
  } else if (principal < FD_MIN_PRINCIPAL_AMOUNT) {
    // Message text (not the configured number) is what discovery_agent's taxonomy
    // matches on -- see agent/artifacts/_taxonomy.json's "invalid_fd_principal" entry --
    // so this stays discoverable even if FD_MIN_PRINCIPAL_AMOUNT changes later.
    errors.push(`Principal amount must be at least ₹${FD_MIN_PRINCIPAL_AMOUNT.toLocaleString('en-IN')}.`);
  }
  if (!FD_TENURE_OPTIONS.includes(tenure)) {
    errors.push('Tenure must be one of the offered options.');
  }

  return { errors, principal, tenure };
}

// Shared by fd.js's auto-approve path and approvals.js's "Approve" action --
// both end up committing the exact same two rows (the FD itself, and the
// ledger transaction), just reached via a different flow. Factored out so
// that isn't duplicated (and so a future change to what "opening an FD"
// writes only has to happen once).
async function createFixedDeposit(pool, { accountId, principal, tenure, rate, maturityDate, maturityAmount, operatorId }) {
  const client = await pool.connect();
  try {
    await client.query('BEGIN');

    const fdRes = await client.query(
      `INSERT INTO fixed_deposits
         (account_id, principal_amount, tenure_months, interest_rate,
          maturity_date, maturity_amount, status, opened_by)
       VALUES ($1, $2, $3, $4, $5, $6, 'active', $7)
       RETURNING id`,
      [accountId, principal, tenure, rate, maturityDate, maturityAmount, operatorId]
    );
    const fdId = fdRes.rows[0].id;
    const referenceNumber = `FD${String(fdId).padStart(6, '0')}`;
    await client.query('UPDATE fixed_deposits SET reference_number = $1 WHERE id = $2', [referenceNumber, fdId]);

    await client.query(
      `INSERT INTO transactions (account_id, type, amount, operator_id, balance_after)
       VALUES ($1, 'fd_open', $2, $3, (SELECT balance FROM accounts WHERE id = $1))`,
      [accountId, principal, operatorId]
    );

    await client.query('COMMIT');
    return referenceNumber;
  } catch (err) {
    await client.query('ROLLBACK');
    throw err;
  } finally {
    client.release();
  }
}

module.exports = { computeFdMaturity, validateFdInput, createFixedDeposit };
