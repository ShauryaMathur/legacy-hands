const express = require('express');
const { requireAuth, requireRole } = require('../middleware/auth');
const { FD_AUTO_APPROVE_ROLES } = require('../config');
const { createFixedDeposit } = require('../lib/fdOperations');

// Shared by the detail view and both resolution actions below -- all three need
// the same request-joined-with-account-and-requester row; only the list view
// (a different shape: many rows, fewer columns) doesn't use this.
async function loadApprovalRequest(pool, id) {
  const { rows } = await pool.query(
    `SELECT approval_requests.*, accounts.account_number,
            operators.name AS requested_by_name, operators.username AS requested_by_username
     FROM approval_requests
     JOIN accounts ON accounts.id = approval_requests.account_id
     JOIN operators ON operators.id = approval_requests.requested_by
     WHERE approval_requests.id = $1`,
    [id]
  );
  return rows[0] || null;
}

// The other half of the Teller FD-open flow (fd.js): a Teller's request lands
// in approval_requests as 'pending' but nothing ever resolved it -- this is
// that missing resolution step, restricted to whoever FD_AUTO_APPROVE_ROLES
// says can approve. Deliberately its own route file, not folded into fd.js,
// because the actor here (the approver) is a different person from the one
// who created the request -- this is a two-operator workflow, not a variant
// of FD-open.
module.exports = function approvalRoutes(pool) {
  const router = express.Router();

  router.get('/approvals', requireAuth, requireRole(...FD_AUTO_APPROVE_ROLES), async (req, res) => {
    const { rows } = await pool.query(
      `SELECT approval_requests.id, approval_requests.amount, approval_requests.details,
              approval_requests.created_at, accounts.account_number,
              operators.name AS requested_by_name, operators.username AS requested_by_username
       FROM approval_requests
       JOIN accounts ON accounts.id = approval_requests.account_id
       JOIN operators ON operators.id = approval_requests.requested_by
       WHERE approval_requests.status = 'pending'
       ORDER BY approval_requests.created_at ASC`
    );

    res.render('approvals_list', { operator: req.session.operator, requests: rows });
  });

  router.get('/approvals/:id', requireAuth, requireRole(...FD_AUTO_APPROVE_ROLES), async (req, res) => {
    const request = await loadApprovalRequest(pool, req.params.id);
    if (!request) {
      return res.status(404).render('errors/not_found', { operator: req.session.operator, what: 'approval request' });
    }

    res.render('approval_detail', { operator: req.session.operator, request });
  });

  router.post('/approvals/:id/approve', requireAuth, requireRole(...FD_AUTO_APPROVE_ROLES), async (req, res) => {
    const request = await loadApprovalRequest(pool, req.params.id);
    if (!request) {
      return res.status(404).render('errors/not_found', { operator: req.session.operator, what: 'approval request' });
    }
    if (request.status !== 'pending') {
      return res.status(409).render('errors/not_found', { operator: req.session.operator, what: 'pending approval request (already resolved)' });
    }

    const operator = req.session.operator;
    const principal = Number(request.amount);
    const { tenure_months: tenure, interest_rate: rate, maturity_amount: maturityAmount, maturity_date: maturityDate } = request.details;

    const referenceNumber = await createFixedDeposit(pool, {
      accountId: request.account_id,
      principal,
      tenure,
      rate,
      maturityDate: new Date(maturityDate),
      maturityAmount,
      operatorId: operator.id,
    });

    await pool.query(
      `UPDATE approval_requests SET status = 'approved', approved_by = $1, resolved_at = now() WHERE id = $2`,
      [operator.id, request.id]
    );

    // Same terminal page a directly-auto-approved FD-open reaches -- from the
    // account's point of view it's the identical outcome, just arrived at via
    // a second operator's approval instead of one operator's own authority.
    res.render('fd_success', {
      operator,
      account: { id: request.account_id, account_number: request.account_number },
      referenceNumber,
      principal,
      tenure,
      rate,
      maturityAmount,
      maturityDate: new Date(maturityDate),
    });
  });

  router.post('/approvals/:id/reject', requireAuth, requireRole(...FD_AUTO_APPROVE_ROLES), async (req, res) => {
    const { rows } = await pool.query(`SELECT * FROM approval_requests WHERE id = $1`, [req.params.id]);
    const request = rows[0];
    if (!request) {
      return res.status(404).render('errors/not_found', { operator: req.session.operator, what: 'approval request' });
    }
    if (request.status !== 'pending') {
      return res.status(409).render('errors/not_found', { operator: req.session.operator, what: 'pending approval request (already resolved)' });
    }

    const operator = req.session.operator;
    await pool.query(
      `UPDATE approval_requests SET status = 'rejected', approved_by = $1, resolved_at = now() WHERE id = $2`,
      [operator.id, request.id]
    );

    res.render('approval_rejected', { operator, requestId: request.id });
  });

  return router;
};
