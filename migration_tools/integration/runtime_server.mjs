// 実アプリのPython保存コードを、ローカル限定のPostgreSQLプロトコル経由で検証する。
import { PGlite } from '@electric-sql/pglite';
import { PGLiteSocketServer } from '@electric-sql/pglite-socket';
import fs from 'node:fs/promises';
import path from 'node:path';
import { spawn } from 'node:child_process';

let db, server;
let step = 'bootstrap';
const root = path.resolve(import.meta.dirname, '../..');
const directory = path.resolve(process.argv[2] ?? 'local_backups/prepared_20261124_postgres_v1');

// 原文を含むSQLを正規化せず外側のBEGIN/COMMITだけを除く関数
function body(text) {
  const match = text.match(/^(?:--[^\n]*\n)*BEGIN;\r?\n/);
  const end = text.endsWith('COMMIT;\r\n') ? 'COMMIT;\r\n' : 'COMMIT;\n';
  if (!match || !text.endsWith(end)) throw new Error('format');
  return text.slice(match[0].length, -end.length);
}

// 行値を出力せず比較可能なJSONへ変換する関数
function canonical(value) {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`;
  if (value && typeof value === 'object') return `{${Object.keys(value).sort().map(k => `${JSON.stringify(k)}:${canonical(value[k])}`).join(',')}}`;
  return JSON.stringify(value);
}

// 本番接続設定を使わないローカル統合検証を実行する関数
async function main() {
  const relative = path.relative(path.join(root, 'local_backups'), directory);
  if (relative.startsWith('..') || path.isAbsolute(relative)) throw new Error('path');
  const recoveryMode = ['recovery', 'recovery_without_limit'].includes(process.argv[3]);
  const legacyRecoveryLimit = process.argv[3] === 'recovery';
  const evaluationMode = process.argv[3] === 'experiment_evaluation';
  const automaticMode = process.argv[3] === 'experiment_auto';
  const experimentMode = process.argv[3] === 'experiment' || automaticMode || evaluationMode;
  const jobsMode = process.argv[3] === 'jobs' || experimentMode;
  const vectorMode = process.argv[3] === 'vector' || jobsMode;
  if (vectorMode) {
    const { vector } = await import('@electric-sql/pglite-pgvector');
    db = await PGlite.create({ extensions: { vector } });
  } else {
    db = await PGlite.create();
  }
  await db.exec(`CREATE ROLE anon NOLOGIN; CREATE ROLE authenticated NOLOGIN;
    CREATE SCHEMA auth; CREATE TABLE auth.users(id uuid PRIMARY KEY);
    CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS
      $$ SELECT nullif(current_setting('request.jwt.claim.sub',true),'')::uuid $$;
    GRANT USAGE ON SCHEMA auth TO anon,authenticated;
    GRANT EXECUTE ON FUNCTION auth.uid() TO anon,authenticated;
    CREATE TABLE public.runtime_test_guard(marker text);
    INSERT INTO public.runtime_test_guard VALUES('isolated_runtime_postgres_fixture');`);
  step = 'seed';
  await db.exec('BEGIN');
  await db.exec(body(await fs.readFile(path.join(directory, '001_supabase_schema.sql'), 'utf8')));
  await db.exec(body(await fs.readFile(path.join(directory, 'load.sql'), 'utf8')));
  await db.exec('COMMIT');
  if (vectorMode) {
    step = 'vector_additive_ddl';
    await db.exec(await fs.readFile(path.join(root, 'migration_tools/002_pgvector.sql'), 'utf8'));
  }
  if (jobsMode) await db.exec(await fs.readFile(path.join(root, 'migration_tools/003_correction_jobs.sql'), 'utf8'));
  await db.exec(await fs.readFile(path.join(root, 'migration_tools/004_speech_style_profiles.sql'), 'utf8'));
  await db.exec(await fs.readFile(path.join(root, 'migration_tools/005_participant_credentials.sql'), 'utf8'));
  await db.exec(await fs.readFile(path.join(root, 'migration_tools/006_basic_profiles.sql'), 'utf8'));
  if (experimentMode) await db.exec(await fs.readFile(path.join(root, 'migration_tools/007_experiment_evaluations.sql'), 'utf8'));
  if (experimentMode) await db.exec(await fs.readFile(path.join(root, 'migration_tools/009_experiment_automatic_progress.sql'), 'utf8'));
  if (experimentMode) await db.exec(await fs.readFile(path.join(root, 'migration_tools/010_experiment_evaluation_only.sql'), 'utf8'));
  if (experimentMode) await db.exec(await fs.readFile(path.join(root, 'migration_tools/011_completed_mode_usage.sql'), 'utf8'));
  if (legacyRecoveryLimit) await db.exec(await fs.readFile(path.join(root, 'migration_tools/008_participant_id_recovery.sql'), 'utf8'));
  server = new PGLiteSocketServer({ db, host: '127.0.0.1', port: 55437, inspect: false, debug: false, maxConnections: 4 });
  await server.start();
  step = 'python_runtime_tests';
  const testModule = process.argv[3] === 'news_performance' ? 'migration_tools.integration.news_performance_tests'
    : recoveryMode ? 'migration_tools.integration.recovery_tests'
    : evaluationMode ? 'migration_tools.integration.experiment_evaluation_tests'
    : automaticMode ? 'migration_tools.integration.experiment_auto_tests'
    : experimentMode ? 'migration_tools.integration.experiment_tests'
    : process.argv[3] === 'history' ? 'migration_tools.integration.history_tests'
    : process.argv[3] === 'profile' ? 'migration_tools.integration.profile_tests'
    : process.argv[3] === 'access' ? 'migration_tools.integration.access_tests'
    : process.argv[3] === 'speech' ? 'migration_tools.integration.speech_tests'
    : jobsMode ? 'migration_tools.integration.outbox_tests'
    : process.argv[3] === 'pool' ? 'migration_tools.integration.pool_tests'
    : vectorMode ? 'migration_tools.integration.vector_tests' : 'migration_tools.integration.runtime_tests';
  const child = spawn(path.join(root, 'venv/Scripts/python.exe'), ['-X', 'utf8', '-m', testModule],
    { cwd: root, windowsHide: true, env: { ...process.env, RUNTIME_PG_INTEGRATION: 'isolated_fixture' }, stdio: ['ignore', 'pipe', 'pipe'] });
  let stdout = '', stderr = '';
  child.stdout.on('data', chunk => { stdout += chunk.toString('utf8'); });
  child.stderr.on('data', chunk => { stderr += chunk.toString('utf8'); });
  const exitCode = await new Promise((resolve, reject) => { child.on('error', reject); child.on('close', resolve); });
  const stamp = Date.now();
  await fs.writeFile(path.join(root, 'local_backups', `runtime_postgres_${stamp}.log`), stdout + '\n' + stderr, { flag: 'wx' });
  if (exitCode !== 0) {
    console.error(JSON.stringify({ failed: true, step, exit_code: exitCode, private_log: `runtime_postgres_${stamp}.log` }));
    process.exitCode = 1;
    return;
  }
  await server.stop();
  server = null;
  step = 'migrated_data_unchanged';
  const checks = JSON.parse(await fs.readFile(path.join(directory, 'checks.json'), 'utf8'));
  for (const check of checks) {
    if (check.name === 'rls_enabled_all_tables') {
      check.expected_rows.push({ table_name: 'app.speech_style_profiles', enabled: true });
      check.expected_rows.push({ table_name: 'private.participant_credentials', enabled: true });
    }
    if (legacyRecoveryLimit && check.name === 'rls_enabled_all_tables') {
      check.expected_rows.push({ table_name: 'private.participant_id_recovery_limit', enabled: true });
    }
    if (vectorMode && check.name === 'rls_enabled_all_tables') {
      for (const name of ['pinecone_imports','pinecone_archive','pgvector_memories','pgvector_versions','pgvector_heads','pgvector_backend']) {
        check.expected_rows.push({ table_name: 'rag.' + name, enabled: true });
      }
      if (jobsMode) {
        for (const name of ['correction_jobs','correction_job_leases']) {
          check.expected_rows.push({ table_name: 'private.' + name, enabled: true });
        }
      }
    }
    const rows = (await db.query(check.sql)).rows.map(r => JSON.parse(r.row));
    if (canonical(rows.map(canonical).sort()) !== canonical(check.expected_rows.map(canonical).sort())) {
      throw Object.assign(new Error('original data changed'), { code: 'DATA_CHANGED' });
    }
  }
  const summary = JSON.parse(stdout.trim().split('\n').at(-1));
  console.log(JSON.stringify({ ...summary, migrated_data_checks: checks.length,
    migrated_data_unchanged: true, production_writes: 0 }));
}

try { await main(); }
catch (error) {
  console.error(JSON.stringify({ failed: true, step, code: error.code ?? 'LOCAL_ERROR' }));
  process.exitCode = 1;
} finally {
  if (server) await server.stop();
  if (db) await db.close();
}
