const express = require('express');
const { requireAuth } = require('../middleware/auth');

module.exports = function customerRoutes(pool) {
  const router = express.Router();

  router.get('/search', requireAuth, async (req, res) => {
    const query = (req.query.query || '').trim();

    if (!query) {
      return res.render('search', { operator: req.session.operator, query: '', results: null });
    }

    const like = `%${query}%`;
    const { rows } = await pool.query(
      `SELECT accounts.id AS account_id, accounts.account_number, accounts.account_type,
              accounts.balance, customers.full_name, customers.phone
       FROM accounts
       JOIN customers ON customers.id = accounts.customer_id
       WHERE accounts.account_number ILIKE $1
          OR customers.full_name ILIKE $1
          OR customers.phone ILIKE $1
       ORDER BY customers.full_name
       LIMIT 50`,
      [like]
    );

    res.render('search', { operator: req.session.operator, query, results: rows });
  });

  return router;
};
