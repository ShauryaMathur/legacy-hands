const crypto = require('crypto');
const { ACCOUNT_OPENING_ID_PROOF_TYPES } = require('../config');

function validateNewAccountInput(body) {
  const errors = [];
  const fullName = (body.full_name || '').trim();
  const idProofType = body.id_proof_type;
  const idProofNumber = (body.id_proof_number || '').trim();
  const accountType = body.account_type;
  const initialDeposit = Number(body.initial_deposit);

  if (!fullName) errors.push('Full name is required.');
  if (!ACCOUNT_OPENING_ID_PROOF_TYPES.includes(idProofType)) errors.push('ID proof type must be Aadhaar or PAN.');
  if (!idProofNumber) errors.push('ID proof number is required.');
  if (!['savings', 'current'].includes(accountType)) errors.push('Account type must be savings or current.');
  if (!body.initial_deposit || Number.isNaN(initialDeposit) || initialDeposit < 0) {
    errors.push('Initial deposit must be a non-negative number.');
  }

  return { errors, fullName, idProofType, idProofNumber, accountType, initialDeposit };
}

function accountNumberFor(accountId) {
  // Distinct prefix from the seeded '1002003...' numbers, deterministic from the
  // real row id rather than a separate counter -- same trick fdOperations.js uses
  // for FD reference numbers.
  return `2${String(accountId).padStart(11, '0')}`;
}

// Turns a verified account_applications row into real customer + account rows
// (plus an opening deposit transaction, if any) -- the one place that actually
// creates a new customer, so /accounts/new/:id/verify stays a thin HTTP handler.
async function createAccountFromApplication(pool, application, operatorId) {
  const client = await pool.connect();
  try {
    await client.query('BEGIN');

    const custRes = await client.query(
      `INSERT INTO customers (full_name, dob, address, phone, id_proof_number)
       VALUES ($1, $2, $3, $4, $5) RETURNING id`,
      [application.full_name, application.dob, application.address, application.phone, application.id_proof_number]
    );
    const customerId = custRes.rows[0].id;

    // account_number is NOT NULL UNIQUE and derived from the row's own id (below), so it
    // isn't known until after the insert -- a random placeholder (not a fixed literal)
    // satisfies the constraint without a collision if two verifications ever race.
    const placeholder = `PENDING-${crypto.randomUUID()}`;
    const acctRes = await client.query(
      `INSERT INTO accounts (customer_id, account_number, account_type, balance)
       VALUES ($1, $2, $3, $4) RETURNING id`,
      [customerId, placeholder, application.account_type, application.initial_deposit]
    );
    const accountId = acctRes.rows[0].id;
    const accountNumber = accountNumberFor(accountId);
    await client.query('UPDATE accounts SET account_number = $1 WHERE id = $2', [accountNumber, accountId]);

    if (Number(application.initial_deposit) > 0) {
      await client.query(
        `INSERT INTO transactions (account_id, type, amount, operator_id, balance_after)
         VALUES ($1, 'deposit', $2, $3, $2)`,
        [accountId, application.initial_deposit, operatorId]
      );
    }

    await client.query(
      `UPDATE account_applications
       SET status = 'verified', verified_by = $1, verified_at = now(), account_id = $2
       WHERE id = $3`,
      [operatorId, accountId, application.id]
    );

    await client.query('COMMIT');
    return accountNumber;
  } catch (err) {
    await client.query('ROLLBACK');
    throw err;
  } finally {
    client.release();
  }
}

module.exports = { validateNewAccountInput, createAccountFromApplication };
