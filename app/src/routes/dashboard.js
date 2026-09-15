const express = require('express');
const { requireAuth } = require('../middleware/auth');

module.exports = function dashboardRoutes() {
  const router = express.Router();

  router.get('/dashboard', requireAuth, (req, res) => {
    res.render('dashboard', { operator: req.session.operator });
  });

  return router;
};
