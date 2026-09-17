const path = require('path');
const express = require('express');
const session = require('express-session');
const pgSession = require('connect-pg-simple')(session);

const { pool, waitForDatabase } = require('./db/pool');
const { ensureSchemaAndSeed } = require('./db/migrate');

const authRoutes = require('./routes/auth');
const dashboardRoutes = require('./routes/dashboard');
const customerRoutes = require('./routes/customers');
const accountRoutes = require('./routes/accounts');
const newAccountRoutes = require('./routes/new_account');
const fdRoutes = require('./routes/fd');
const approvalRoutes = require('./routes/approvals');
const agentConsoleRoutes = require('./routes/agent_console');

const PORT = process.env.PORT || 3000;
// Short idle expiry so a "session timeout mid-flow" case can be triggered on demand
// (bank-app-plan.md Section 6). Rolling resets on activity, so only a truly idle
// session times out.
const SESSION_IDLE_MS = 4 * 60 * 1000;

async function main() {
  await waitForDatabase();
  await ensureSchemaAndSeed(pool);

  const app = express();
  app.set('view engine', 'ejs');
  app.set('views', path.join(__dirname, 'views'));

  app.use(express.urlencoded({ extended: false }));

  app.use(
    session({
      store: new pgSession({ pool, createTableIfMissing: true }),
      secret: process.env.SESSION_SECRET || 'dev-secret',
      resave: false,
      saveUninitialized: false,
      rolling: true,
      cookie: { maxAge: SESSION_IDLE_MS },
    })
  );

  app.get('/', (req, res) => {
    res.redirect(req.session.operator ? '/dashboard' : '/login');
  });

  app.use(authRoutes(pool));
  app.use(dashboardRoutes());
  app.use(customerRoutes(pool));
  // Registered before accountRoutes: GET/POST /accounts/new must match here, not
  // fall through to accountRoutes' GET /accounts/:id with :id literally = "new".
  app.use(newAccountRoutes(pool));
  app.use(accountRoutes(pool));
  app.use(fdRoutes(pool));
  app.use(approvalRoutes(pool));
  app.use(agentConsoleRoutes());

  app.use((req, res) => {
    res.status(404).render('errors/not_found', { operator: req.session && req.session.operator, what: 'page' });
  });

  // eslint-disable-next-line no-unused-vars
  app.use((err, req, res, next) => {
    console.error(err);
    res.status(500).send('Internal error. Check server logs.');
  });

  app.listen(PORT, () => {
    console.log(`[bank-app] listening on port ${PORT}`);
  });
}

main().catch((err) => {
  console.error('[bank-app] fatal startup error:', err);
  process.exit(1);
});
