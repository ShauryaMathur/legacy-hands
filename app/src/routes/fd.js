const express = require('express');
const { requireAuth, requireRole } = require('../middleware/auth');
const { loadAccountWithCustomer } = require('./accounts');
const { FD_ALLOWED_ROLES, FD_AUTO_APPROVE_ROLES, FD_INTEREST_RATES, FD_TENURE_OPTIONS } = require('../config');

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
  }
  if (!FD_TENURE_OPTIONS.includes(tenure)) {
    errors.push('Tenure must be one of the offered options.');
  }

  return { errors, principal, tenure };
}

module.exports = function fdRoutes(pool) {
  const router = express.Router();

  router.get('/accounts/:id/fd/new', requireAuth, requireRole(...FD_ALLOWED_ROLES), async (req, res) => {
    const account = await loadAccountWithCustomer(pool, req.params.id);
    if (!account) {
      return res.status(404).render('errors/not_found', { operator: req.session.operator, what: 'account' });
    }

    res.render('fd_new', {
      operator: req.session.operator,
      account,
      tenureOptions: FD_TENURE_OPTIONS,
      rates: FD_INTEREST_RATES,
      errors: [],
      principal: '',
      tenure: '',
    });
  });

  router.post('/accounts/:id/fd/new', requireAuth, requireRole(...FD_ALLOWED_ROLES), async (req, res) => {
    const account = await loadAccountWithCustomer(pool, req.params.id);
    if (!account) {
      return res.status(404).render('errors/not_found', { operator: req.session.operator, what: 'account' });
    }

    const { principalRaw, tenureRaw } = { principalRaw: req.body.principal, tenureRaw: req.body.tenure };
    const { errors, principal, tenure } = validateFdInput(principalRaw, tenureRaw);

    if (errors.length > 0) {
      // Malformed input: re-render the same form with the error, not a crash/500.
      return res.render('fd_new', {
        operator: req.session.operator,
        account,
        tenureOptions: FD_TENURE_OPTIONS,
        rates: FD_INTEREST_RATES,
        errors,
        principal: principalRaw || '',
        tenure: tenureRaw || '',
      });
    }

    const { rate, maturityAmount, maturityDate } = computeFdMaturity(principal, tenure);

    res.render('fd_review', {
      operator: req.session.operator,
      account,
      principal,
      tenure,
      rate,
      maturityAmount,
      maturityDate,
    });
  });

  router.post('/accounts/:id/fd/confirm', requireAuth, requireRole(...FD_ALLOWED_ROLES), async (req, res) => {
    const account = await loadAccountWithCustomer(pool, req.params.id);
    if (!account) {
      return res.status(404).render('errors/not_found', { operator: req.session.operator, what: 'account' });
    }

    const { errors, principal, tenure } = validateFdInput(req.body.principal, req.body.tenure);
    if (errors.length > 0) {
      return res.render('fd_new', {
        operator: req.session.operator,
        account,
        tenureOptions: FD_TENURE_OPTIONS,
        rates: FD_INTEREST_RATES,
        errors,
        principal: req.body.principal || '',
        tenure: req.body.tenure || '',
      });
    }

    const { rate, maturityAmount, maturityDate } = computeFdMaturity(principal, tenure);
    const operator = req.session.operator;

    if (FD_AUTO_APPROVE_ROLES.includes(operator.role)) {
      const client = await pool.connect();
      try {
        await client.query('BEGIN');

        const fdRes = await client.query(
          `INSERT INTO fixed_deposits
             (account_id, principal_amount, tenure_months, interest_rate,
              maturity_date, maturity_amount, status, opened_by)
           VALUES ($1, $2, $3, $4, $5, $6, 'active', $7)
           RETURNING id`,
          [account.id, principal, tenure, rate, maturityDate, maturityAmount, operator.id]
        );
        const fdId = fdRes.rows[0].id;
        const referenceNumber = `FD${String(fdId).padStart(6, '0')}`;
        await client.query('UPDATE fixed_deposits SET reference_number = $1 WHERE id = $2', [referenceNumber, fdId]);

        await client.query(
          `INSERT INTO transactions (account_id, type, amount, operator_id, balance_after)
           VALUES ($1, 'fd_open', $2, $3, (SELECT balance FROM accounts WHERE id = $1))`,
          [account.id, principal, operator.id]
        );

        await client.query('COMMIT');

        return res.render('fd_success', {
          operator,
          account,
          referenceNumber,
          principal,
          tenure,
          rate,
          maturityAmount,
          maturityDate,
        });
      } catch (err) {
        await client.query('ROLLBACK');
        throw err;
      } finally {
        client.release();
      }
    }

    // Teller: goes to a pending approval request instead of completing immediately.
    const approvalRes = await pool.query(
      `INSERT INTO approval_requests (transaction_type, requested_by, account_id, amount, details)
       VALUES ('fd_open', $1, $2, $3, $4)
       RETURNING id`,
      [operator.id, account.id, principal, JSON.stringify({ tenure_months: tenure, interest_rate: rate, maturity_amount: maturityAmount, maturity_date: maturityDate })]
    );

    res.render('fd_pending', {
      operator,
      account,
      approvalRequestId: approvalRes.rows[0].id,
      principal,
      tenure,
      rate,
      maturityAmount,
      maturityDate,
    });
  });

  return router;
};
