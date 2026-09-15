const express = require('express');
const { requireAuth } = require('../middleware/auth');

async function loadAccountWithCustomer(pool, accountId) {
  const { rows } = await pool.query(
    `SELECT accounts.*, customers.full_name, customers.dob, customers.address,
            customers.phone, customers.id_proof_number
     FROM accounts
     JOIN customers ON customers.id = accounts.customer_id
     WHERE accounts.id = $1`,
    [accountId]
  );
  return rows[0] || null;
}

module.exports = function accountRoutes(pool) {
  const router = express.Router();

  router.get('/accounts/:id', requireAuth, async (req, res) => {
    const account = await loadAccountWithCustomer(pool, req.params.id);
    if (!account) {
      return res.status(404).render('errors/not_found', { operator: req.session.operator, what: 'account' });
    }

    const { rows: fds } = await pool.query(
      `SELECT * FROM fixed_deposits WHERE account_id = $1 ORDER BY opened_date DESC`,
      [account.id]
    );

    res.render('account_detail', { operator: req.session.operator, account, fds });
  });

  // Meant to be embedded in an iframe from account_detail.ejs — deliberately its own
  // route with no surrounding page chrome (bank-app-plan.md Section 5.3).
  router.get('/accounts/:id/transactions', requireAuth, async (req, res) => {
    const account = await loadAccountWithCustomer(pool, req.params.id);
    if (!account) {
      return res.status(404).render('errors/not_found', { operator: req.session.operator, what: 'account' });
    }

    const { rows: transactions } = await pool.query(
      `SELECT transactions.*, operators.name AS operator_name
       FROM transactions
       JOIN operators ON operators.id = transactions.operator_id
       WHERE account_id = $1
       ORDER BY "timestamp" DESC
       LIMIT 20`,
      [account.id]
    );

    res.render('transactions_iframe', { account, transactions });
  });

  router.get('/accounts/:id/balance', requireAuth, async (req, res) => {
    const account = await loadAccountWithCustomer(pool, req.params.id);
    if (!account) {
      return res.status(404).render('errors/not_found', { operator: req.session.operator, what: 'account' });
    }

    res.render('balance', { operator: req.session.operator, account });
  });

  return router;
};

module.exports.loadAccountWithCustomer = loadAccountWithCustomer;
