const express = require('express');
const { requireAuth, requireRole } = require('../middleware/auth');
const { ACCOUNT_OPEN_ALLOWED_ROLES, ACCOUNT_OPENING_ID_PROOF_TYPES } = require('../config');
const { validateNewAccountInput, createAccountFromApplication } = require('../lib/newAccountOperations');

module.exports = function newAccountRoutes(pool) {
  const router = express.Router();

  router.get('/accounts/new', requireAuth, requireRole(...ACCOUNT_OPEN_ALLOWED_ROLES), (req, res) => {
    res.render('account_new_form', {
      operator: req.session.operator,
      idProofTypes: ACCOUNT_OPENING_ID_PROOF_TYPES,
      errors: [],
      form: {},
    });
  });

  router.post('/accounts/new', requireAuth, requireRole(...ACCOUNT_OPEN_ALLOWED_ROLES), async (req, res) => {
    const { errors, fullName, idProofType, idProofNumber, accountType, initialDeposit } = validateNewAccountInput(req.body);

    if (errors.length > 0) {
      return res.render('account_new_form', {
        operator: req.session.operator,
        idProofTypes: ACCOUNT_OPENING_ID_PROOF_TYPES,
        errors,
        form: req.body,
      });
    }

    const { rows } = await pool.query(
      `INSERT INTO account_applications
         (full_name, dob, address, phone, id_proof_type, id_proof_number, account_type, initial_deposit, requested_by)
       VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
       RETURNING id`,
      [
        fullName,
        req.body.dob || null,
        req.body.address || null,
        req.body.phone || null,
        idProofType,
        idProofNumber,
        accountType,
        initialDeposit,
        req.session.operator.id,
      ]
    );

    res.render('account_new_verify', {
      operator: req.session.operator,
      application: {
        id: rows[0].id,
        full_name: fullName,
        dob: req.body.dob || '',
        address: req.body.address || '',
        phone: req.body.phone || '',
        id_proof_type: idProofType,
        id_proof_number: idProofNumber,
        account_type: accountType,
        initial_deposit: initialDeposit,
      },
    });
  });

  // Deliberately requireAuth only, no narrower requireRole -- this isn't a
  // higher-authority sign-off like /approvals/:id/approve, it's "a human
  // being present" to look at the ID proof. Whoever is already driving this
  // session is exactly who's meant to click it.
  router.post('/accounts/new/:id/verify', requireAuth, async (req, res) => {
    const { rows } = await pool.query(`SELECT * FROM account_applications WHERE id = $1`, [req.params.id]);
    const application = rows[0];
    if (!application) {
      return res.status(404).render('errors/not_found', { operator: req.session.operator, what: 'account application' });
    }
    if (application.status !== 'pending_id_verification') {
      return res.status(409).render('errors/not_found', {
        operator: req.session.operator, what: 'pending account application (already resolved)',
      });
    }

    const operator = req.session.operator;
    const accountNumber = await createAccountFromApplication(pool, application, operator.id);

    res.render('account_new_success', {
      operator,
      fullName: application.full_name,
      accountNumber,
      accountType: application.account_type,
      initialDeposit: application.initial_deposit,
    });
  });

  return router;
};
