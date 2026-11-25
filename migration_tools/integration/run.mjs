// ローカルメモリ内PostgreSQLで検証する。本番接続・HTTP・DSNを受け付けない。
import { PGlite } from '@electric-sql/pglite';
import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';

let db;
let step = 'initialise';
const results = [];

// 個人情報を含むSQLやエラー本文を出さずに条件を検証する関数
function check(name, condition) {
  results.push({ name, passed: Boolean(condition) });
  if (!condition) throw Object.assign(new Error('check failed'), { code: 'ASSERT', checkName: name });
}

// DB値を順不同の比較可能なJSON表現に変換する関数
function canonical(value) {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`;
  if (value && typeof value === 'object') {
    return `{${Object.keys(value).sort().map(k => `${JSON.stringify(k)}:${canonical(value[k])}`).join(',')}}`;
  }
  return JSON.stringify(value);
}

// Pythonの実行器と同じ形式で外側トランザクションだけを除く関数
function transactionBody(text) {
  const match = text.match(/^(?:--[^\n]*\n)*BEGIN;\r?\n/);
  const suffix = text.endsWith('COMMIT;\r\n') ? 'COMMIT;\r\n' : 'COMMIT;\n';
  if (!match || !text.endsWith(suffix)) throw new Error('unexpected transaction format');
  return text.slice(match[0].length, -suffix.length);
}

// 失敗すべきSQLを実行してトランザクションを必ず戻す関数
async function rejects(name, sql, expectedCode) {
  await db.exec('BEGIN');
  let code;
  try { await db.exec(sql); } catch (error) { code = error.code; }
  await db.exec('ROLLBACK');
  check(name, code === expectedCode);
}

// DDL・全量投入・照合と権限を実PostgreSQLエンジンで検証する関数
async function main() {
  const directory = path.resolve(process.argv[2]);
  const root = path.resolve(import.meta.dirname, '../..');
  const relative = path.relative(path.join(root, 'local_backups'), directory);
  if (relative.startsWith('..') || path.isAbsolute(relative)) throw new Error('local backup required');
  const artifacts = JSON.parse(await fs.readFile(path.join(directory, 'artifacts.json'), 'utf8'));
  for (const [name, expectedHash] of Object.entries(artifacts.files)) {
    if (path.basename(name) !== name) throw new Error('invalid artifact');
    const actual = crypto.createHash('sha256').update(await fs.readFile(path.join(directory, name))).digest('hex');
    check('artifact_hash_' + name, actual === expectedHash);
  }
  db = await PGlite.create();
  const engine = (await db.query('SELECT version() AS version')).rows[0].version;
  // Supabase固有のAuthスキーマだけをローカルに模擬する。RLSや制約は実エンジンで動く。
  await db.exec(`CREATE ROLE anon NOLOGIN; CREATE ROLE authenticated NOLOGIN;
    CREATE SCHEMA auth; CREATE TABLE auth.users(id uuid PRIMARY KEY);
    CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS
      $$ SELECT nullif(current_setting('request.jwt.claim.sub',true),'')::uuid $$;
    GRANT USAGE ON SCHEMA auth TO anon,authenticated;
    GRANT EXECUTE ON FUNCTION auth.uid() TO anon,authenticated;`);
  step = 'ddl';
  const ddl = await fs.readFile(path.join(directory, '001_supabase_schema.sql'), 'utf8');
  // DDL後のINSERT失敗で新規スキーマごと戻ることを先に検証する。
  await db.exec('BEGIN');
  await db.exec(transactionBody(ddl));
  check('ddl_executes', true);
  let atomicFailureCode;
  try {
    await db.exec(`INSERT INTO app.correction_identities(user_id,correction_id,raw_row_id)
      VALUES('MISSING','integration-only','00000000-0000-4000-8000-000000000099')`);
  } catch (error) { atomicFailureCode = error.code; }
  await db.exec('ROLLBACK');
  check('insert_failure_is_foreign_key_error', atomicFailureCode === '23503');
  check('failed_import_rolls_back_schemas', (await db.query(`SELECT count(*)::integer AS n
    FROM pg_namespace WHERE nspname IN ('app','private','rag')`)).rows[0].n === 0);
  await db.exec('BEGIN');
  await db.exec(transactionBody(ddl));
  step = 'load';
  const load = await fs.readFile(path.join(directory, 'load.sql'), 'utf8');
  await db.exec(transactionBody(load));
  step = 'reconciliation';
  const checks = JSON.parse(await fs.readFile(path.join(directory, 'checks.json'), 'utf8'));
  for (const item of checks) {
    const rows = (await db.query(item.sql)).rows.map(r => JSON.parse(r.row));
    check('reconcile_' + item.name,
      canonical(rows.map(canonical).sort()) === canonical(item.expected_rows.map(canonical).sort()));
  }
  await db.exec('COMMIT');
  check('ddl_and_full_backup_commit_together', true);
  step = 'constraints_and_retry';
  const before = await db.query('SELECT count(*)::integer AS n FROM private.migration_raw_rows');
  let retryCode;
  try { await db.exec(load); } catch (error) { retryCode = error.code; }
  await db.exec('ROLLBACK');
  check('same_batch_rejected_atomically', retryCode === '23505');
  check('retry_keeps_row_count', (await db.query('SELECT count(*)::integer AS n FROM private.migration_raw_rows')).rows[0].n === before.rows[0].n);
  await rejects('ddl_retry_rejected_without_drop', ddl, '42P06');
  await rejects('foreign_key_rejects_missing_owner', `INSERT INTO app.correction_identities
    (user_id,correction_id,raw_row_id) SELECT 'DOES_NOT_EXIST','integration-only',raw_row_id
     FROM private.migration_raw_rows LIMIT 1`, '23503');
  await rejects('foreign_key_rejects_cross_owner', `INSERT INTO app.individual_value_feedback_links
    (user_id,individual_value_id,resolution_status) SELECT 'P0002',individual_value_id,'no_reference'
      FROM app.individual_values WHERE user_id='P0001' LIMIT 1`, '23503');
  step = 'rls';
  await db.exec(`INSERT INTO auth.users VALUES
    ('00000000-0000-4000-8000-000000000001'),('00000000-0000-4000-8000-000000000002');
    INSERT INTO private.participant_auth_links(user_id,auth_user_id,verified_at)
    SELECT user_id,'00000000-0000-4000-8000-000000000001',now() FROM app.participants
    WHERE user_id='P0001';`);
  await db.exec('SET ROLE authenticated');
  check('rls_no_jwt_zero_rows', (await db.query('SELECT count(*)::integer AS n FROM app.participants')).rows[0].n === 0);
  await db.exec(`SELECT set_config('request.jwt.claim.sub','00000000-0000-4000-8000-000000000002',false)`);
  check('rls_unlinked_user_zero_rows', (await db.query('SELECT count(*)::integer AS n FROM app.participants')).rows[0].n === 0);
  await db.exec(`SELECT set_config('request.jwt.claim.sub','00000000-0000-4000-8000-000000000001',false)`);
  check('rls_linked_user_own_row_only', (await db.query(`SELECT count(*)::integer AS n FROM app.participants WHERE user_id='P0001'`)).rows[0].n === 1);
  check('rls_other_participants_hidden', (await db.query(`SELECT count(*)::integer AS n FROM app.participants WHERE user_id<>'P0001'`)).rows[0].n === 0);
  check('rls_other_values_hidden', (await db.query(`SELECT count(*)::integer AS n FROM app.individual_values WHERE user_id<>'P0001'`)).rows[0].n === 0);
  await rejects('private_raw_rows_denied', 'SELECT * FROM private.migration_raw_rows', '42501');
  await rejects('client_updates_denied', `UPDATE app.participants SET occupation='not-applied' WHERE user_id='P0001'`, '42501');
  await rejects('client_auth_link_edit_denied', 'DELETE FROM private.participant_auth_links', '42501');
  await db.exec('RESET ROLE');
  step = 'complete';
  const report = { engine, scope: 'local WASM PostgreSQL; Supabase Auth bootstrap only is a fixture',
    production_connections: 0, results, passed: results.every(r => r.passed) };
  const reportName = process.argv[3] ?? 'postgres_integration_result.json';
  if (!/^postgres_integration_[a-z_]+\.json$/.test(reportName)) throw new Error('invalid report name');
  await fs.writeFile(path.join(directory, reportName), JSON.stringify(report, null, 2), { flag: 'wx' });
  console.log(JSON.stringify({ engine, passed_checks: results.length, failed_checks: 0, production_connections: 0 }));
}

try { await main(); }
catch (error) {
  // error.message/stack/query/detailには原文やIDが入り得るため出力しない。
  console.error(JSON.stringify({ step, failed: true, sqlstate: error.code ?? 'LOCAL_ERROR',
    check: error.checkName ?? null, completed_checks: results.length }));
  process.exitCode = 1;
} finally {
  if (db) await db.close();
}
