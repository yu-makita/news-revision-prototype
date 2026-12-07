"""Read-only, administrator-only research browsing. No mutation or AI calls."""
import csv
from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone
import io
import json
import re
from zoneinfo import ZoneInfo
from psycopg import sql
from access_control import require_admin
from postgres_storage import PostgresDatabase

# Explicit allowlist: credentials, auth links, leases and raw migration payloads are excluded.
APP_TABLES = '''participants speech_style_profiles news_articles daily_news news_presentations
news_selection_events news_selection_resolutions news_sessions news_session_heads news_opinion_records
value_feedback correction_evidence correction_revisions correction_versions correction_heads correction_identities
current_corrections individual_values current_individual_values individual_value_evidence individual_value_feedback_links
common_values current_common_values common_value_feedback common_value_evidence common_value_heads'''.split()
RAG_TABLES = '''documents embedding_profiles outbox pgvector_backend pgvector_heads pgvector_memories
pgvector_searchable pgvector_versions pinecone_archive sync_receipts'''.split()
TABLES = tuple(['app.' + t for t in APP_TABLES] + ['rag.' + t for t in RAG_TABLES] + ['private.correction_jobs'])
HIDDEN = {'embedding', 'source_vector', 'vector_bytes', 'lease_token', 'lease_until'}
ERROR_FIELDS = {'sync_error', 'last_error', 'error'}
TIME_FIELDS = ('created_at', 'shown_at', 'fetched_at', 'published_at', 'updated_at', 'synced_at', 'activated_at', 'ingested_at')
JST = ZoneInfo('Asia/Tokyo')
SECRET_KEY = re.compile(r'password|secret|api.?key|authorization|credential|dsn|token', re.I)


def keyword_pattern(keyword):
    if not isinstance(keyword,str) or len(keyword)>200:
        raise ValueError('検索語は200文字以内で入力してください。')
    keyword = keyword.strip()
    return '%' + keyword.replace('!','!!').replace('%','!%').replace('_','!_') + '%' if keyword else None


def clean(value, key=''):
    if SECRET_KEY.search(key) or key in ERROR_FIELDS:
        return '[非表示]' if value else value
    if isinstance(value, dict):
        return {k: clean(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, str):
        # Legacy JSON is stored as text; redact nested keys before display/export.
        if value.lstrip().startswith(('{', '[')):
            try:
                return clean(json.loads(value))
            except (ValueError, TypeError):
                pass
        value = re.sub(r'(?:postgres(?:ql)?://)[^\s"<>]+', '[接続情報非表示]', value, flags=re.I)
        value = re.sub(r'(AIza[\w-]{20,}|gsk_[\w-]{16,})', '[APIキー非表示]', value)
        value = re.sub(r'(?i)((?:api[_-]?key|password|authorization|secret|token)\s*[=:]\s*)[^\s&,;]+', r'\1[非表示]', value)
    return value


def instant(value, naive_zone='UTC'):
    if not value:
        return None
    try:
        result = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return result.replace(tzinfo=ZoneInfo(naive_zone)) if result.tzinfo is None else result
    except (ValueError, TypeError):
        return None


def display_rows(rows, naive_zone='UTC', utc=False):
    result = []
    for row in rows:
        item = {}
        for key, value in row.items():
            safe = clean(value, key)
            if key.endswith('_at') and (dt := instant(value, naive_zone)):
                item[key + ' (JST)'] = dt.astimezone(JST).isoformat(sep=' ', timespec='seconds')
                if utc:
                    item[key + ' (UTC)'] = dt.astimezone(timezone.utc).isoformat(sep=' ', timespec='seconds')
                item[key + ' (保存値)'] = str(value)
            else:
                item[key] = json.dumps(safe, ensure_ascii=False, default=str) if isinstance(safe, (dict, list)) else safe
        result.append(item)
    return result


def csv_bytes(rows):
    safe_rows = [{k: clean(v, k) for k, v in row.items()} for row in rows]
    fields = list(dict.fromkeys(k for row in safe_rows for k in row))
    stream = io.StringIO(newline='')
    writer = csv.DictWriter(stream, fieldnames=fields)
    writer.writeheader()
    for row in safe_rows:
        encoded = {}
        for k, v in row.items():
            text = json.dumps(v, ensure_ascii=False, default=str) if isinstance(v, (dict, list)) else str(v) if v is not None else ''
            # Prevent spreadsheet formulas without changing stored data.
            encoded[k] = "'" + text if text.lstrip().startswith(('=', '+', '-', '@')) else text
        writer.writerow(encoded)
    return stream.getvalue().encode('utf-8-sig')


class ResearchReader:
    def history(self, **filters):
        require_admin()
        from research_history import HistoryQuery
        return HistoryQuery(self).page(**filters)

    def history_counts(self, user_id, naive_zone='UTC'):
        require_admin()
        from research_history import HistoryQuery
        return HistoryQuery(self).counts(user_id, naive_zone)

    # 管理者の参加者別画面に通常利用の正確な記録範囲を返す関数
    def experiment_usage(self, user_id):
        require_admin()
        from psycopg.rows import dict_row
        from experiment_usage import usage_snapshot
        with self.read() as conn:
            if not conn.execute("SELECT to_regclass('experiment.completed_usage') IS NOT NULL").fetchone()[0]:
                return None
            with conn.cursor(row_factory=dict_row) as cur:
                return usage_snapshot(cur,user_id)

    def __init__(self, database=None):
        self.database = database or PostgresDatabase()
        self._catalog = None

    @contextmanager
    def read(self):
        require_admin()
        with self.database.connection() as conn, conn.transaction():
            conn.execute('SET TRANSACTION READ ONLY')
            conn.execute("SET LOCAL TIME ZONE 'UTC'")
            conn.execute("SET LOCAL statement_timeout='8s'")
            yield conn

    def catalog(self):
        require_admin()
        if self._catalog is None:
            with self.read() as conn:
                rows = conn.execute('''SELECT table_schema,table_name,column_name,data_type
                    FROM information_schema.columns WHERE table_schema IN ('app','rag','private')
                    ORDER BY table_schema,table_name,ordinal_position''').fetchall()
            self._catalog = {}
            for schema, table, col, typ in rows:
                name = schema + '.' + table
                if name in TABLES and col not in HIDDEN and not SECRET_KEY.search(col) and typ != 'bytea':
                    self._catalog.setdefault(name, {})[col] = typ
        return self._catalog

    def columns(self, table):
        require_admin()
        if table not in TABLES or table not in self.catalog():
            raise ValueError('閲覧対象のテーブルではありません。')
        return self.catalog()[table]

    def timestamp(self, table, naive_zone='UTC', field=None):
        if naive_zone not in ('UTC', 'Asia/Tokyo'):
            raise ValueError('日時の解釈が不正です。')
        columns = self.columns(table)
        col = field if field in TIME_FIELDS and field in columns else next((c for c in TIME_FIELDS if c in columns), None)
        if col is None:
            return None
        identifier = sql.Identifier(col)
        if columns[col] == 'timestamp with time zone':
            return identifier
        # PostgreSQL 17 on the existing Supabase; invalid legacy timestamps remain browsable.
        return sql.SQL("""CASE WHEN pg_input_is_valid({c}::text,'timestamp with time zone') THEN
            CASE WHEN {c}::text ~ '(Z|[+-][0-9]{{2}}:?[0-9]{{2}})$' THEN {c}::timestamptz
                 ELSE {c}::timestamp AT TIME ZONE {zone} END END""").format(c=identifier, zone=sql.Literal(naive_zone))

    def where(self, table, user_id=None, start=None, end=None, extra=None, naive_zone='UTC', keyword=''):
        columns = self.columns(table)
        clauses, params = [], []
        pattern = keyword_pattern(keyword)
        if pattern:
            searchable = [c for c in ('user_id','display_name','title','context_title','context_text','source_type','memory_type','status','value_text','text_content','ai_hypothesis','user_corrected_text','user_selected_opinion') if c in columns]
            matches = [sql.SQL("{}::text ILIKE %s ESCAPE '!'").format(sql.Identifier(c)) for c in searchable]
            params.extend([pattern]*len(searchable))
            if 'user_id' in columns and 'app.participants' in self.catalog():
                matches.append(sql.SQL("EXISTS (SELECT 1 FROM app.participants p WHERE p.user_id={table}.user_id AND COALESCE(to_jsonb(p)->>'display_name','') ILIKE %s ESCAPE '!')").format(table=sql.Identifier(*table.split('.'))))
                params.append(pattern)
            if columns.get('metadata') == 'jsonb':
                for field in ('title','topic','text'):
                    matches.append(sql.SQL("metadata->>{} ILIKE %s ESCAPE '!'").format(sql.Literal(field)))
                    params.append(pattern)
            clauses.append(sql.SQL('(')+sql.SQL(' OR ').join(matches)+sql.SQL(')') if matches else sql.SQL('false'))
        if user_id:
            if 'user_id' not in columns:
                # Global catalog tables do not become silently unfiltered.
                clauses.append(sql.SQL('false'))
            else:
                clauses.append(sql.SQL('user_id=%s'))
                params.append(user_id)
        for key, value in (extra or {}).items():
            if table == 'app.correction_revisions' and key == 'source_type':
                clauses.append(sql.SQL('EXISTS (SELECT 1 FROM app.correction_evidence e WHERE e.user_id={t}.user_id AND e.correction_id={t}.correction_id AND e.source_type=%s)').format(t=sql.Identifier(*table.split('.'))))
                params.append(value)
                continue
            if key == 'final_type' and 'metadata' in columns:
                clauses.append(sql.SQL("metadata->>'final_type'=%s"))
                params.append(value)
                continue
            if key not in columns:
                raise ValueError('存在しない絞り込み項目です。')
            clauses.append(sql.SQL('{}=%s').format(sql.Identifier(key)))
            params.append(value)
        dt = self.timestamp(table, naive_zone)
        if (start or end) and dt is None:
            raise ValueError('このテーブルには日時による絞り込み項目がありません。')
        if start:
            clauses.append(sql.SQL('({}) >= %s').format(dt))
            params.append(datetime.combine(start, time.min, JST))
        if end:
            clauses.append(sql.SQL('({}) < %s').format(dt))
            params.append(datetime.combine(end + timedelta(days=1), time.min, JST))
        return sql.SQL(' AND ').join(clauses) if clauses else sql.SQL('true'), params

    def page(self, table, *, user_id=None, start=None, end=None, extra=None, page=1, size=25, naive_zone='UTC', keyword=''):
        require_admin()
        if type(page) is not int or page < 1 or type(size) is not int or not 1 <= size <= 100:
            raise ValueError('ページ指定が不正です。')
        columns = self.columns(table)
        condition, params = self.where(table, user_id, start, end, extra, naive_zone, keyword)
        target = sql.Identifier(*table.split('.'))
        # Raw record/RAG browsing also uses latest-first timestamps, with stable scalar tie breakers.
        dt = self.timestamp(table, naive_zone)
        order = [sql.SQL('({}) DESC NULLS LAST').format(dt)] if dt is not None else []
        order += [sql.Identifier(c) for c, typ in columns.items() if typ not in ('jsonb', 'json', 'USER-DEFINED')]
        with self.read() as conn:
            total = conn.execute(sql.SQL('SELECT count(*) FROM {} WHERE {}').format(target, condition), params).fetchone()[0]
            last_page = max(1, (total + size - 1) // size)
            page = min(page, last_page)
            rows = conn.execute(sql.SQL('SELECT {} FROM {} WHERE {} ORDER BY {} LIMIT %s OFFSET %s').format(
                sql.SQL(',').join(map(sql.Identifier, columns)), target, condition, sql.SQL(',').join(order)),
                [*params, size, (page - 1) * size]).fetchall()
        return {'total': total, 'page': page, 'pages': last_page,
                'rows': [dict(zip(columns, row)) for row in rows]}

    def participants(self, search='', page=1):
        require_admin()
        if type(page) is not int or page < 1:
            raise ValueError('ページ指定が不正です。')
        cols = self.columns('app.participants')
        names = [c for c in ('user_id', 'display_name', 'age', 'affiliation', 'position') if c in cols]
        with self.read() as conn:
            rows = conn.execute(sql.SQL('SELECT {} FROM app.participants WHERE user_id ILIKE %s {} ORDER BY user_id LIMIT 50 OFFSET %s').format(
                sql.SQL(',').join(map(sql.Identifier, names)),
                sql.SQL('OR display_name ILIKE %s') if 'display_name' in cols else sql.SQL('')),
                [f'%{search}%', *([f'%{search}%'] if 'display_name' in cols else []), (page - 1) * 50]).fetchall()
        return [dict(zip(names, row)) for row in rows]

    def dashboard(self, naive_zone='UTC'):
        require_admin()
        targets = {'登録参加者数': 'app.participants', 'ニュース選択件数': 'app.news_selection_events',
                   '意見訂正件数': 'app.news_opinion_records', '対話訂正件数': 'app.correction_evidence',
                   '価値観フィードバック件数': 'app.value_feedback', '共通価値観フィードバック件数': 'app.common_value_feedback'}
        result, latest = {}, None
        for label, table in targets.items():
            if table not in self.catalog():
                result[label] = None
                continue
            condition = sql.SQL("source_type='dialogue'") if label == '対話訂正件数' else sql.SQL('true')
            with self.read() as conn:
                result[label] = conn.execute(sql.SQL('SELECT count(*) FROM {} WHERE {}').format(sql.Identifier(*table.split('.')), condition)).fetchone()[0]
        for table in self.catalog():
            if table.startswith('app.') or table in ('private.correction_jobs', 'rag.pgvector_versions'):
                columns = self.columns(table)
                fields = [c for c in TIME_FIELDS if c != 'ingested_at' and c in columns]
                if not fields and 'ingested_at' in columns:
                    fields = ['ingested_at']
                if fields:
                    expressions = [self.timestamp(table, naive_zone, field) for field in fields]
                    dt = sql.SQL('greatest({})').format(sql.SQL(',').join(expressions))
                    with self.read() as conn:
                        value = conn.execute(sql.SQL('SELECT max({}) FROM {}').format(dt, sql.Identifier(*table.split('.')))).fetchone()[0]
                    if value and (latest is None or value > latest):
                        latest = value
        return result, latest

    def job_counts(self):
        require_admin()
        result = {}
        for table in ('private.correction_jobs', 'rag.outbox'):
            if table in self.catalog():
                with self.read() as conn:
                    result[table] = dict(conn.execute(sql.SQL('SELECT status,count(*) FROM {} GROUP BY status').format(sql.Identifier(*table.split('.')))).fetchall())
        return result
