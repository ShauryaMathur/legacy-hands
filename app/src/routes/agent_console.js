const express = require('express');
const { requireAuth } = require('../middleware/auth');

// Visible to any logged-in role, deliberately (agent-console-plan.md): the
// agent runs as its own service account, not impersonating the logged-in
// operator's permission level -- this page demonstrates the agent acting as
// its own actor, which is a simplification noted in REPORT.md's Cuts.
module.exports = function agentConsoleRoutes() {
  const router = express.Router();

  router.get('/agent-console', requireAuth, (req, res) => {
    res.render('agent_console', { operator: req.session.operator });
  });

  return router;
};
