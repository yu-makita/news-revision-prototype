"""Admin-only evaluation persistence. Explicit SQL; no normal save/projection APIs."""
import json
import uuid
from contextlib import contextmanager
from psycopg.rows import dict_row
from access_control import require_admin, require_owner
from postgres_storage import PostgresDatabase

CHECKPOINTS = {'T0': 0, 'T1': 3, 'T2': 6, 'T3': 10}


class ExperimentStore:
    # 保存境界と操作対象の本人IDを保持する関数
    def __init__(self, backend=None, user_id=None):
        self.backend = backend or PostgresDatabase()
        self.user_id = user_id

    # 管理者または明示した本人だけの実験操作を許可する関数
    def authorize(self, uid=None):
        if self.user_id is None:
            require_admin()
        else:
            require_owner(self.user_id)
            if uid is not None and uid != self.user_id:
                raise PermissionError('他の参加者の実験にはアクセスできません。')

    @contextmanager
    # connectionの処理を実行する関数
    def connection(self, write=False):
        self.authorize()  # Check BEFORE acquiring any data connection, on every call.
        from evaluation_context import assert_learning_allowed
        if write:
            assert_learning_allowed()  # Evaluation generation cannot write even here.
        with self.backend.connection() as conn:
            clean = conn.info.transaction_status == 0
            with conn.transaction():
                if not write and clean:
                    conn.execute('SET TRANSACTION READ ONLY')
                with conn.cursor(row_factory=dict_row) as cursor:
                    yield cursor

    # readyの処理を実行する関数
    def ready(self):
        with self.connection() as cur:
            cur.execute("SELECT to_regclass('experiment.evaluations') IS NOT NULL AS ready")
            return cur.fetchone()['ready']

    # participantsの処理を実行する関数
    def participants(self):
        require_admin()
        with self.connection() as cur:
            cur.execute('SELECT user_id,display_name FROM app.participants ORDER BY user_id')
            return cur.fetchall()

    # countsの処理を実行する関数
    def counts(self, uid):
        self.authorize(uid)
        # Legacy flags have changed meaning across versions. Do NOT infer a true
        # correction count from opinion count or from AI/user disagreement.
        with self.connection() as cur:
            cur.execute('''SELECT
              (SELECT count(*) FROM app.news_opinion_records WHERE user_id=%s) AS answers,
              (SELECT count(*) FROM app.value_feedback WHERE user_id=%s) AS feedback,
              (SELECT count(*) FROM rag.pgvector_memories WHERE user_id=%s) AS rag_memories''', (uid,uid,uid))
            return dict(cur.fetchone(), correction_count=None, count_source='manual',
                        count_condition='実際に本人が訂正したニュース件数を研究者が手動記録。回答数・不一致数からは推定しない。')

    # createの処理を実行する関数
    def create(self, request_id, name, uid, started_at, baseline, memo):
        self.authorize()
        self.authorize(uid)
        if not name.strip() or baseline < 0:
            raise ValueError('実験名と開始時点の訂正回数を確認してください。')
        with self.connection(True) as cur:
            cur.execute('''INSERT INTO experiment.runs
                (experiment_id,name,user_id,started_at,baseline_corrections,memo,conditions)
                VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb) ON CONFLICT(experiment_id) DO NOTHING''',
                (str(uuid.UUID(str(request_id))),name.strip(),uid,started_at,baseline,memo,
                 json.dumps({'count_source':'manual','learning':False,'protocol':'news-learning-v1'})))
        return str(request_id)

    # runsの処理を実行する関数
    def runs(self, uid=None):
        if self.user_id is not None:
            self.authorize(uid)
            uid = self.user_id
        with self.connection() as cur:
            cur.execute('''SELECT * FROM experiment.runs WHERE (%s::text IS NULL OR user_id=%s)
                           ORDER BY created_at DESC LIMIT 200''', (uid,uid))
            return cur.fetchall()

    # runの処理を実行する関数
    def run(self, experiment_id):
        with self.connection() as cur:
            cur.execute('SELECT * FROM experiment.runs WHERE experiment_id=%s', (experiment_id,))
            row = cur.fetchone()
            if not row:
                raise ValueError('実験が見つかりません。')
            self.authorize(row['user_id'])
            return row

    # checkpointの処理を実行する関数
    def checkpoint(self, experiment_id, point, count, snapshot):
        self.authorize()
        if self.user_id is not None:
            self.run(experiment_id)
        if point not in CHECKPOINTS or type(count) is not int or count < 0:
            raise ValueError('評価時点・訂正回数が不正です。')
        with self.connection(True) as cur:
            cur.execute('SELECT baseline_corrections FROM experiment.runs WHERE experiment_id=%s',(experiment_id,))
            run = cur.fetchone()
            if not run or count-run['baseline_corrections'] != CHECKPOINTS[point]:
                raise ValueError('開始時点からの追加訂正回数と評価時点が一致しません。')
            cur.execute('''INSERT INTO experiment.checkpoints
               (experiment_id,checkpoint,correction_count,count_source,snapshot)
               VALUES(%s,%s,%s,'manual',%s::jsonb)
               ON CONFLICT(experiment_id,checkpoint) DO NOTHING''',
               (experiment_id,point,count,json.dumps(snapshot,ensure_ascii=False,default=str)))
            cur.execute('SELECT * FROM experiment.checkpoints WHERE experiment_id=%s AND checkpoint=%s', (experiment_id,point))
            row = cur.fetchone()
            if row['correction_count'] != count:
                raise ValueError('この時点の訂正回数は登録済みです。保存済みの回数を使用してください。')
            return row

    # checkpointsの処理を実行する関数
    def checkpoints(self, experiment_id):
        if self.user_id is not None:
            self.run(experiment_id)
        with self.connection() as cur:
            cur.execute('SELECT * FROM experiment.checkpoints WHERE experiment_id=%s ORDER BY checkpoint', (experiment_id,))
            return cur.fetchall()

    # itemの処理を実行する関数
    def item(self, experiment_id, point, kind, slot):
        if self.user_id is not None:
            self.run(experiment_id)
        with self.connection() as cur:
            cur.execute('''SELECT * FROM experiment.evaluations WHERE
                experiment_id=%s AND checkpoint=%s AND evaluation_type=%s AND slot=%s''',
                (experiment_id,point,kind,slot))
            return cur.fetchone()

    # saveの処理を実行する関数
    def save(self, experiment_id, point, kind, slot, data, previous=None, completed=False):
        self.authorize()
        if self.user_id is not None:
            self.run(experiment_id)
        from experiment_protocol import validate_item
        validate_item(kind, slot, data, completed)
        # Fixed slot ID survives reruns and browser restarts. Optimistic revision
        # prevents a stale tab from overwriting another tab's answers/generation.
        eid = uuid.uuid5(uuid.UUID(str(experiment_id)), f'{point}:{kind}:{slot}')
        encoded = json.dumps(data,ensure_ascii=False,default=str)
        with self.connection(True) as cur:
            if previous is None:
                # Serialize reservations per participant, including concurrent tabs.
                cur.execute('SELECT user_id FROM experiment.runs WHERE experiment_id=%s FOR UPDATE',(experiment_id,))
                target = cur.fetchone()
                if not target:
                    raise ValueError('実験が見つかりません。')
                uid = target['user_id']
                cur.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('experiment-news:'+uid,))
                news_id = data.get('news',{}).get('news_id')
                if news_id:
                    cur.execute('''SELECT 1 FROM experiment.evaluations e JOIN experiment.runs r USING(experiment_id)
                        WHERE r.user_id=%s AND e.news_id=%s AND
                        (%s OR (e.experiment_id=%s AND e.checkpoint=%s)) LIMIT 1''',
                        (uid,news_id,data.get('theme_kind')=='random_news',experiment_id,point))
                    if cur.fetchone():
                        raise ValueError('このニュースは評価で使用済みです。別の記事を選択してください。')
                cur.execute('''INSERT INTO experiment.evaluations
                    (evaluation_id,experiment_id,checkpoint,evaluation_type,slot,news_id,data,completed)
                    VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s)
                    ON CONFLICT(experiment_id,checkpoint,evaluation_type,slot) DO NOTHING RETURNING *''',
                    (eid,experiment_id,point,kind,slot,data.get('news',{}).get('news_id'),encoded,completed))
            else:
                cur.execute('SELECT data FROM experiment.evaluations WHERE evaluation_id=%s FOR UPDATE',(eid,))
                stored = cur.fetchone()
                if not stored:
                    raise ValueError('評価が見つかりません。')
                old = stored['data']
                for field in ('news','candidates','conditions','actual','prediction','theme','theme_kind',
                              'opponent','persona_snapshot','speech_style_id'):
                    if field in old and old[field]!=data.get(field):
                        raise ValueError('保存済みの生成条件・本人回答・予測は変更できません。')
                if old.get('messages',[]) != data.get('messages',[])[:len(old.get('messages',[]))]:
                    raise ValueError('保存済みの対話発言は変更できません。')
                cur.execute('''UPDATE experiment.evaluations SET data=%s::jsonb,completed=%s,
                    revision=revision+1,updated_at=now() WHERE evaluation_id=%s
                    AND revision=%s AND NOT completed RETURNING *''',
                    (encoded,completed,eid,previous['revision']))
            row = cur.fetchone()
            if not row:
                raise ValueError('別の画面で更新済みです。再読み込みして保存内容を確認してください。')
            return row

    # newsの処理を実行する関数
    def news(self, uid, *, random_unused=False):
        self.authorize(uid)
        with self.connection() as cur:
            exclusion = '''AND NOT EXISTS(SELECT 1 FROM app.news_selection_events s
                           WHERE s.user_id=%s AND s.selected_news_id=n.news_id)
                AND NOT EXISTS(SELECT 1 FROM app.news_opinion_records o WHERE o.user_id=%s AND o.news_id=n.news_id)
                AND NOT EXISTS(SELECT 1 FROM app.correction_evidence c WHERE c.user_id=%s AND c.news_id=n.news_id)
                AND NOT EXISTS(SELECT 1 FROM experiment.evaluations e JOIN experiment.runs r USING(experiment_id)
                           WHERE r.user_id=%s AND e.news_id=n.news_id)''' if random_unused else ''
            order = 'random() LIMIT 1' if random_unused else 'n.batch_date DESC,n.news_id LIMIT 100'
            cur.execute('''SELECT n.* FROM (SELECT DISTINCT ON(news_id) news_id,title,summary,ai_summary,
                category,url,batch_date FROM app.daily_news WHERE news_id<>'' ORDER BY news_id,batch_date DESC) n
                WHERE true ''' + exclusion + ' ORDER BY ' + order, (uid,)*4 if random_unused else ())
            return cur.fetchall()

    # resultsの処理を実行する関数
    def results(self, experiment_id=None, uid=None, point=None, kind=None, page=1):
        if self.user_id is not None:
            self.authorize(uid)
            uid = self.user_id
            if experiment_id:
                self.run(experiment_id)
        if type(page) is not int or page < 1:
            raise ValueError('ページ番号が不正です。')
        where = '''WHERE (%s::uuid IS NULL OR e.experiment_id=%s)
            AND (%s::text IS NULL OR r.user_id=%s) AND (%s::text IS NULL OR e.checkpoint=%s)
            AND (%s::text IS NULL OR e.evaluation_type=%s)'''
        args = (experiment_id,experiment_id,uid,uid,point,point,kind,kind)
        with self.connection() as cur:
            cur.execute('SELECT count(*) AS count FROM experiment.evaluations e JOIN experiment.runs r USING(experiment_id) ' + where,args)
            total = cur.fetchone()['count']
            cur.execute('''SELECT e.*,r.user_id,r.name,c.correction_count,c.count_source,c.snapshot
                FROM experiment.evaluations e JOIN experiment.runs r USING(experiment_id)
                JOIN experiment.checkpoints c USING(experiment_id,checkpoint) ''' + where +
                ' ORDER BY e.updated_at DESC,e.evaluation_id LIMIT 25 OFFSET %s',(*args,(page-1)*25))
            return cur.fetchall(),total

    # aggregatesの処理を実行する関数
    def aggregates(self, experiment_id, uid=None):
        if self.user_id is not None:
            self.run(experiment_id)
            self.authorize(uid)
            uid = self.user_id
        # At most 32 items per run; comparisons never silently mix different runs.
        with self.connection() as cur:
            cur.execute('''SELECT e.* FROM experiment.evaluations e JOIN experiment.runs r USING(experiment_id)
                WHERE e.experiment_id=%s AND (%s::text IS NULL OR r.user_id=%s) AND e.completed''',
                (experiment_id,uid,uid))
            from experiment_protocol import aggregate
            return aggregate(cur.fetchall())
