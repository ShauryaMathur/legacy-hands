const fs = require('fs');
const path = require('path');
const { seed } = require('./seed');

async function ensureSchemaAndSeed(pool) {
  const schemaSql = fs.readFileSync(path.join(__dirname, 'schema.sql'), 'utf8');
  await pool.query(schemaSql);
  console.log('[db] schema ensured');

  const { rows } = await pool.query('SELECT COUNT(*)::int AS count FROM operators');
  if (rows[0].count === 0) {
    console.log('[db] no operators found, seeding dummy data...');
    await seed(pool);
    console.log('[db] seed complete');
  } else {
    console.log('[db] data already present, skipping seed');
  }
}

module.exports = { ensureSchemaAndSeed };
