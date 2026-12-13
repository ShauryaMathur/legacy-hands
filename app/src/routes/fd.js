const express = require('express');
const { requireAuth, requireRole } = require('../middleware/auth');
const { loadAccountWithCustomer } = require('./accounts');
const {
  FD_ALLOWED_ROLES, FD_AUTO_APPROVE_ROLES, FD_TENURE_OPTIONS, FD_INTEREST_RATES, FD_MIN_PRINCIPAL_AMOUNT,
} = require('../config');
const { computeFdMaturity, validateFdInput, createFixedDeposit } = require('../lib/fdOperations');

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
      minPrincipal: FD_MIN_PRINCIPAL_AMOUNT,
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

    const { errors, principal, tenure } = validateFdInput(req.body.principal, req.body.tenure);

    if (errors.length > 0) {
      // Malformed input: re-render the same form with the error, not a crash/500.
      return res.render('fd_new', {
        operator: req.session.operator,
        account,
        tenureOptions: FD_TENURE_OPTIONS,
        rates: FD_INTEREST_RATES,
        minPrincipal: FD_MIN_PRINCIPAL_AMOUNT,
        errors,
        principal: req.body.principal || '',
        tenure: req.body.tenure || '',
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
        minPrincipal: FD_MIN_PRINCIPAL_AMOUNT,
        errors,
        principal: req.body.principal || '',
        tenure: req.body.tenure || '',
      });
    }

    const { rate, maturityAmount, maturityDate } = computeFdMaturity(principal, tenure);
    const operator = req.session.operator;

    if (FD_AUTO_APPROVE_ROLES.includes(operator.role)) {
      const referenceNumber = await createFixedDeposit(pool, {
        accountId: account.id,
        principal,
        tenure,
        rate,
        maturityDate,
        maturityAmount,
        operatorId: operator.id,
      });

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
