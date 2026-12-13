const express = require('express');
const bcrypt = require('bcrypt');

const AGENT_SERVICE_URL = process.env.AGENT_SERVICE_URL || 'http://localhost:8000';

module.exports = function authRoutes(pool) {
  const router = express.Router();

  router.get('/login', (req, res) => {
    res.render('login', {
      error: null,
      expired: req.query.expired === '1',
      username: '',
    });
  });

  router.post('/login', async (req, res) => {
    const { username, password } = req.body;

    if (!username || !password) {
      return res.render('login', { error: 'Username and password are required.', expired: false, username: username || '' });
    }

    const { rows } = await pool.query('SELECT * FROM operators WHERE username = $1', [username]);
    const operator = rows[0];

    if (!operator) {
      return res.render('login', { error: 'Invalid username or password.', expired: false, username });
    }

    const passwordMatches = await bcrypt.compare(password, operator.password_hash);
    if (!passwordMatches) {
      return res.render('login', { error: 'Invalid username or password.', expired: false, username });
    }

    req.session.operator = { id: operator.id, name: operator.name, username: operator.username, role: operator.role };
    res.redirect('/dashboard');
  });

  router.post('/logout', (req, res) => {
    const operatorId = req.session.operator && req.session.operator.id;
    if (operatorId) {
      // Best-effort, not awaited: logout must never fail or hang just because the
      // agent service is down or slow. This is the *primary* way an AgentSession's
      // Playwright browser gets closed promptly -- its own idle sweep is only a
      // backstop for a session nobody explicitly ended (agent-console-plan.md).
      fetch(`${AGENT_SERVICE_URL}/agent/session/${operatorId}/end`, { method: 'POST' }).catch(() => {});
    }
    req.session.destroy(() => {
      res.redirect('/login');
    });
  });

  return router;
};
