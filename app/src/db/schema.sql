-- Legacy Bank Teller App — schema
-- Phase 1: no JointAccountHolder yet (see bank-app-plan.md Section 0).

CREATE TABLE IF NOT EXISTS operators (
  id SERIAL PRIMARY KEY,
  name TEXT NOT NULL,
  username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('cashier', 'teller', 'assistant_manager'))
);

CREATE TABLE IF NOT EXISTS customers (
  id SERIAL PRIMARY KEY,
  full_name TEXT NOT NULL,
  dob DATE,
  address TEXT,
  phone TEXT,
  id_proof_number TEXT
);

CREATE TABLE IF NOT EXISTS accounts (
  id SERIAL PRIMARY KEY,
  customer_id INTEGER NOT NULL REFERENCES customers(id),
  account_number TEXT UNIQUE NOT NULL,
  account_type TEXT NOT NULL CHECK (account_type IN ('savings', 'current', 'joint')),
  balance NUMERIC(14, 2) NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'frozen')),
  opened_date DATE NOT NULL DEFAULT CURRENT_DATE
);

CREATE TABLE IF NOT EXISTS fixed_deposits (
  id SERIAL PRIMARY KEY,
  account_id INTEGER NOT NULL REFERENCES accounts(id),
  reference_number TEXT UNIQUE, -- NULL until assigned right after insert (see fd.js)
  principal_amount NUMERIC(14, 2) NOT NULL,
  tenure_months INTEGER NOT NULL,
  interest_rate NUMERIC(5, 2) NOT NULL,
  opened_date DATE NOT NULL DEFAULT CURRENT_DATE,
  maturity_date DATE NOT NULL,
  maturity_amount NUMERIC(14, 2) NOT NULL,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'matured', 'closed')),
  opened_by INTEGER REFERENCES operators(id)
);

CREATE TABLE IF NOT EXISTS transactions (
  id SERIAL PRIMARY KEY,
  account_id INTEGER NOT NULL REFERENCES accounts(id),
  type TEXT NOT NULL CHECK (type IN ('deposit', 'withdrawal', 'fd_open', 'fd_close')),
  amount NUMERIC(14, 2) NOT NULL,
  operator_id INTEGER NOT NULL REFERENCES operators(id),
  "timestamp" TIMESTAMPTZ NOT NULL DEFAULT now(),
  balance_after NUMERIC(14, 2) NOT NULL
);

-- `details` holds extra untyped fields (e.g. FD tenure/rate) for a pending request,
-- since the request may describe something that doesn't exist yet (no fixed_deposit row
-- until approved).
CREATE TABLE IF NOT EXISTS approval_requests (
  id SERIAL PRIMARY KEY,
  transaction_type TEXT NOT NULL,
  requested_by INTEGER NOT NULL REFERENCES operators(id),
  account_id INTEGER NOT NULL REFERENCES accounts(id),
  amount NUMERIC(14, 2) NOT NULL,
  details JSONB,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
  approved_by INTEGER REFERENCES operators(id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  resolved_at TIMESTAMPTZ
);

-- Opening a brand-new account (new customer, not yet in `customers`) always stops here
-- first, not in `customers`/`accounts` directly -- nothing real exists until a human has
-- actually looked at the ID proof and verified it. This is a different kind of gate from
-- approval_requests: it isn't waiting on a higher authority to authorize an amount, it's
-- waiting on a human to do something the system has no way to do itself (compare a photo
-- ID against the person in front of them).
CREATE TABLE IF NOT EXISTS account_applications (
  id SERIAL PRIMARY KEY,
  full_name TEXT NOT NULL,
  dob DATE,
  address TEXT,
  phone TEXT,
  id_proof_type TEXT NOT NULL,
  id_proof_number TEXT NOT NULL,
  account_type TEXT NOT NULL CHECK (account_type IN ('savings', 'current')),
  initial_deposit NUMERIC(14, 2) NOT NULL,
  requested_by INTEGER NOT NULL REFERENCES operators(id),
  status TEXT NOT NULL DEFAULT 'pending_id_verification' CHECK (status IN ('pending_id_verification', 'verified')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  verified_by INTEGER REFERENCES operators(id),
  verified_at TIMESTAMPTZ,
  account_id INTEGER REFERENCES accounts(id) -- set once the real account exists, at verification time
);
