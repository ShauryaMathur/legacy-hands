const bcrypt = require('bcrypt');

const DEMO_PASSWORD = 'password123';

const CUSTOMERS = [
  { full_name: 'Ramesh Iyer', dob: '1978-04-12', address: '12 MG Road, Pune', phone: '9820011122', id_proof_number: 'IDP1001' },
  { full_name: 'Sunita Deshmukh', dob: '1985-11-02', address: '45 FC Road, Pune', phone: '9820011123', id_proof_number: 'IDP1002' },
  { full_name: 'Arjun Nair', dob: '1990-07-19', address: '7 Marine Drive, Mumbai', phone: '9820011124', id_proof_number: 'IDP1003' },
  { full_name: 'Priya Menon', dob: '1993-02-28', address: '22 Linking Road, Mumbai', phone: '9820011125', id_proof_number: 'IDP1004' },
  { full_name: 'Vikram Singh', dob: '1970-09-05', address: '3 Civil Lines, Delhi', phone: '9820011126', id_proof_number: 'IDP1005' },
  { full_name: 'Anita Rao', dob: '1988-12-15', address: '18 Jubilee Hills, Hyderabad', phone: '9820011127', id_proof_number: 'IDP1006' },
  { full_name: 'Karan Malhotra', dob: '1995-05-30', address: '9 Sector 17, Chandigarh', phone: '9820011128', id_proof_number: 'IDP1007' },
  { full_name: 'Deepa Krishnan', dob: '1982-01-21', address: '31 Anna Nagar, Chennai', phone: '9820011129', id_proof_number: 'IDP1008' },
  { full_name: 'Sanjay Gupta', dob: '1975-08-08', address: '5 Salt Lake, Kolkata', phone: '9820011130', id_proof_number: 'IDP1009' },
  { full_name: 'Meera Pillai', dob: '1991-03-17', address: '14 MG Road, Kochi', phone: '9820011131', id_proof_number: 'IDP1010' },
  { full_name: 'Rahul Bhatt', dob: '1987-06-24', address: '27 SG Highway, Ahmedabad', phone: '9820011132', id_proof_number: 'IDP1011' },
  { full_name: 'Neha Kulkarni', dob: '1996-10-11', address: '8 Camp Road, Pune', phone: '9820011133', id_proof_number: 'IDP1012' },
  { full_name: 'Rohit Sharma', dob: '1980-02-02', address: '19 Rajouri Garden, Delhi', phone: '9820011134', id_proof_number: 'IDP1013' },
  { full_name: 'Kavita Joshi', dob: '1992-09-09', address: '2 Koregaon Park, Pune', phone: '9820011135', id_proof_number: 'IDP1014' },
  { full_name: 'Manoj Verma', dob: '1968-12-30', address: '41 Andheri West, Mumbai', phone: '9820011136', id_proof_number: 'IDP1015' },
  { full_name: 'Divya Reddy', dob: '1994-04-04', address: '6 Banjara Hills, Hyderabad', phone: '9820011137', id_proof_number: 'IDP1016' },
];

function accountNumberFor(index) {
  return String(100200300000 + index * 7);
}

async function seed(pool) {
  const client = await pool.connect();
  try {
    await client.query('BEGIN');

    const passwordHash = await bcrypt.hash(DEMO_PASSWORD, 10);
    const operatorRows = await client.query(
      `INSERT INTO operators (name, username, password_hash, role)
       VALUES
         ('Casey Cashier', 'cashier1', $1, 'cashier'),
         ('Tara Teller', 'teller1', $1, 'teller'),
         ('Amit Manager', 'manager1', $1, 'assistant_manager')
       RETURNING id, role`,
      [passwordHash]
    );
    const managerId = operatorRows.rows.find((r) => r.role === 'assistant_manager').id;

    const accountIds = [];
    let accountIndex = 0;

    for (let i = 0; i < CUSTOMERS.length; i++) {
      const c = CUSTOMERS[i];
      const custRes = await client.query(
        `INSERT INTO customers (full_name, dob, address, phone, id_proof_number)
         VALUES ($1, $2, $3, $4, $5) RETURNING id`,
        [c.full_name, c.dob, c.address, c.phone, c.id_proof_number]
      );
      const customerId = custRes.rows[0].id;

      // Most customers get one savings account; every 4th also gets a current account.
      const accountType = 'savings';
      const balance = (5000 + i * 1237.5).toFixed(2);
      const acctRes = await client.query(
        `INSERT INTO accounts (customer_id, account_number, account_type, balance, opened_date)
         VALUES ($1, $2, $3, $4, CURRENT_DATE - ($5 || ' days')::interval)
         RETURNING id`,
        [customerId, accountNumberFor(accountIndex), accountType, balance, 30 + i * 11]
      );
      accountIds.push(acctRes.rows[0].id);
      accountIndex++;

      if (i % 4 === 3) {
        const currentBalance = (12000 + i * 900).toFixed(2);
        await client.query(
          `INSERT INTO accounts (customer_id, account_number, account_type, balance, opened_date)
           VALUES ($1, $2, 'current', $3, CURRENT_DATE - ($4 || ' days')::interval)`,
          [customerId, accountNumberFor(accountIndex), currentBalance, 20 + i * 5]
        );
        accountIndex++;
      }
    }

    // A couple of existing fixed deposits, opened by the assistant manager, so
    // "search and find an existing FD" has real data too.
    const fdSeeds = [
      { accountId: accountIds[0], principal: 100000, tenureMonths: 12, rate: 6.5, daysAgo: 60 },
      { accountId: accountIds[3], principal: 250000, tenureMonths: 24, rate: 7.0, daysAgo: 200 },
    ];

    for (const fd of fdSeeds) {
      const maturityAmount = (fd.principal * (1 + (fd.rate / 100) * (fd.tenureMonths / 12))).toFixed(2);
      const refRes = await client.query(
        `INSERT INTO fixed_deposits
           (account_id, reference_number, principal_amount, tenure_months, interest_rate,
            opened_date, maturity_date, maturity_amount, status, opened_by)
         VALUES
           ($1, $2, $3, $4::integer, $5,
            CURRENT_DATE - ($6 || ' days')::interval,
            (CURRENT_DATE - ($6 || ' days')::interval) + ($4::text || ' months')::interval,
            $7, 'active', $8)
         RETURNING id`,
        [fd.accountId, `FDSEED${fd.accountId}`, fd.principal, fd.tenureMonths, fd.rate, fd.daysAgo, maturityAmount, managerId]
      );
      const fdId = refRes.rows[0].id;
      await client.query(
        `UPDATE fixed_deposits SET reference_number = $1 WHERE id = $2`,
        [`FD${String(fdId).padStart(6, '0')}`, fdId]
      );
      await client.query(
        `INSERT INTO transactions (account_id, type, amount, operator_id, "timestamp", balance_after)
         VALUES ($1, 'fd_open', $2, $3, now() - ($4 || ' days')::interval,
                 (SELECT balance FROM accounts WHERE id = $1))`,
        [fd.accountId, fd.principal, managerId, fd.daysAgo]
      );
    }

    // A few plain deposit transactions on the first several accounts so "recent
    // transactions" on the account detail page isn't empty.
    for (let i = 0; i < 6; i++) {
      const accId = accountIds[i];
      await client.query(
        `INSERT INTO transactions (account_id, type, amount, operator_id, "timestamp", balance_after)
         VALUES ($1, 'deposit', $2, $3, now() - ($4 || ' days')::interval,
                 (SELECT balance FROM accounts WHERE id = $1))`,
        [accId, (1000 + i * 250).toFixed(2), managerId, 5 + i]
      );
    }

    await client.query('COMMIT');
  } catch (err) {
    await client.query('ROLLBACK');
    throw err;
  } finally {
    client.release();
  }
}

module.exports = { seed, DEMO_PASSWORD };
