"""参加者単位の自動進行と学習訂正の原子的な保存。"""
import json
import uuid
from experiment_store import ExperimentStore, CHECKPOINTS

AUTOMATIC_PROTOCOL = 'pilot-v2'


# 保存済みの確定評価と実験内訂正回数から次の作業を決める関数
def progress_state(rows, correction_count):
    for point, target in CHECKPOINTS.items():
        if correction_count < target:
            return dict(phase='learning', point=point, target=target,
                        news=0, dialogue=0, corrections=correction_count)
        completed = {(r['evaluation_type'], r['slot']) for r in rows
                     if r['checkpoint'] == point and r['completed']}
        news = sum(('news', i) in completed for i in range(1, 6))
        dialogue = sum(('dialogue', i) in completed for i in range(1, 4))
        if news < 5 or dialogue < 3:
            return dict(phase='evaluation', point=point, target=target, news=news,
                        dialogue=dialogue, corrections=correction_count)
    return dict(phase='complete', point='T3', target=10, news=5, dialogue=3, corrections=correction_count)


class AutomaticExperimentStore(ExperimentStore):
    # 自動進行用保存先の有無を読み取り専用で確認する関数
    def ready(self):
        with self.connection() as cur:
            cur.execute("SELECT to_regclass('experiment.learning_steps') IS NOT NULL AS ready")
            return cur.fetchone()['ready']

    # 参加者ごとに一つの自動実験を作成または再取得する関数
    def ensure_run(self, uid):
        self.authorize(uid)
        with self.connection(True) as cur:
            cur.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('automatic-experiment:'+uid,))
            cur.execute("""SELECT r.* FROM experiment.runs r JOIN experiment.automatic_runs a USING(experiment_id)
                WHERE a.user_id=%s""", (uid,))
            row = cur.fetchone()
            if row:
                return row
            # T0までの旧実験は既存の回答を保持したまま自動進行へ引き継ぐ。
            # 手動でT1以降を登録済みの場合は訂正回数の出典が異なるため混同しない。
            cur.execute("""SELECT r.* FROM experiment.runs r WHERE user_id=%s AND baseline_corrections=0 AND NOT (conditions ? 'evaluation_protocol')
                AND NOT EXISTS(SELECT 1 FROM experiment.checkpoints c
                               WHERE c.experiment_id=r.experiment_id AND c.checkpoint<>'T0')
                ORDER BY created_at DESC LIMIT 1 FOR UPDATE""", (uid,))
            row = cur.fetchone()
            if not row:
                eid = str(uuid.uuid4())
                cur.execute("""INSERT INTO experiment.runs(experiment_id,name,user_id,started_at,baseline_corrections,memo,conditions)
                    VALUES(%s,%s,%s,now(),0,'',%s::jsonb) RETURNING *""",
                    (eid,'予備実験｜'+uid,uid,json.dumps({'automatic_protocol':AUTOMATIC_PROTOCOL,'learning':False})))
                row = cur.fetchone()
            cur.execute('INSERT INTO experiment.automatic_runs(user_id,experiment_id) VALUES(%s,%s)',(uid,row['experiment_id']))
            return row

    # 実験に紐づく最大32件の評価と10件の訂正進捗を取得する関数
    def state(self, eid):
        self.run(eid)
        with self.connection() as cur:
            cur.execute('''SELECT e.*,r.user_id,r.name,c.correction_count,c.count_source,c.snapshot
                FROM experiment.evaluations e JOIN experiment.runs r USING(experiment_id)
                JOIN experiment.checkpoints c USING(experiment_id,checkpoint)
                WHERE e.experiment_id=%s ORDER BY e.checkpoint,e.evaluation_type,e.slot''', (eid,))
            rows = cur.fetchall()
            cur.execute('SELECT count(*) AS count FROM experiment.learning_steps WHERE experiment_id=%s AND correction_id IS NOT NULL', (eid,))
            count = cur.fetchone()['count']
        return progress_state(rows, count), rows

    # 学習訂正に対応する同期ジョブの未完了件数を確認する関数
    def pending_learning(self, eid):
        self.run(eid)
        with self.connection() as cur:
            cur.execute("""SELECT count(*) AS count FROM private.correction_jobs j
                JOIN experiment.learning_steps s ON j.correction_id=s.correction_id
                JOIN experiment.runs r ON r.experiment_id=s.experiment_id AND j.user_id=r.user_id
                WHERE s.experiment_id=%s AND j.status<>'succeeded'""", (eid,))
            return cur.fetchone()['count']

    # 到達した評価時点を重複させず自動登録する関数
    def ensure_checkpoint(self, run, state):
        self.run(run['experiment_id'])
        if state['phase'] != 'evaluation':
            return
        if state['target'] and self.pending_learning(run['experiment_id']):
            return
        with self.connection(True) as cur:
            cur.execute("""INSERT INTO experiment.checkpoints(experiment_id,checkpoint,correction_count,count_source,snapshot)
                VALUES(%s,%s,%s,'experiment_learning',%s::jsonb)
                ON CONFLICT(experiment_id,checkpoint) DO NOTHING""",
                (run['experiment_id'],state['point'],state['target'],json.dumps({'learning_corrections':state['corrections']})))

    # 現在の評価時点だけに評価を保存する関数
    def save(self, experiment_id, point, kind, slot, data, previous=None, completed=False):
        self.run(experiment_id)
        with self.backend.transaction():
            with self.connection(True) as cur:
                cur.execute('SELECT experiment_id FROM experiment.runs WHERE experiment_id=%s FOR UPDATE',(experiment_id,))
            state,_ = self.state(experiment_id)
            if state['phase'] != 'evaluation' or point != state['point']:
                raise ValueError('現在の評価時点が変わりました。進捗を確認してください。')
            if state['target'] and self.pending_learning(experiment_id):
                raise ValueError('学習の同期処理が完了してから評価を開始してください。')
            return super().save(experiment_id,point,kind,slot,data,previous,completed)

    # 次の学習枠を固定セッションIDで作成または復元する関数
    def learning_step(self, eid):
        state,_ = self.state(eid)
        if state['phase'] != 'learning':
            raise ValueError('現在は学習フェーズではありません。')
        step = state['corrections']+1
        session = 'EXP-'+str(uuid.uuid5(uuid.UUID(str(eid)), f'learning:{step}'))
        with self.connection(True) as cur:
            cur.execute("""INSERT INTO experiment.learning_steps(experiment_id,step,session_id)
                VALUES(%s,%s,%s) ON CONFLICT(experiment_id,step) DO NOTHING""", (eid,step,session))
            cur.execute('SELECT * FROM experiment.learning_steps WHERE experiment_id=%s AND step=%s',(eid,step))
            return cur.fetchone()

    # 学習用の選択記事と生成済み文章や確定回答を失わず保存する関数
    def save_learning_draft(self, eid, item, data):
        self.run(eid)
        old = item['data']
        for field in ('news','candidates','prediction','response','review'):
            if field in old and old[field] != data.get(field):
                raise ValueError('保存済みの記事・生成内容・確定回答は変更できません。')
        with self.connection(True) as cur:
            cur.execute("""UPDATE experiment.learning_steps SET data=%s::jsonb,revision=revision+1,updated_at=now()
                WHERE experiment_id=%s AND step=%s AND revision=%s AND correction_id IS NULL RETURNING *""",
                (json.dumps(data,ensure_ascii=False,default=str),eid,item['step'],item['revision']))
            row = cur.fetchone()
            if not row:
                raise ValueError('別の画面で更新済みです。再読み込みしてください。')
            return row

    # 学習訂正と実験内の識別情報を同一トランザクションで確定する関数
    def finish_learning(self, run, item, final_opinion, final_reason, feedback, user_added='', reason_category=None):
        self.authorize(run['user_id'])
        final_opinion = final_opinion.strip()
        eid = run['experiment_id']
        self.run(eid)
        from correction_persistence import save_news_records
        from correction_jobs import deferred_enabled, validate_deferred_configuration
        if not deferred_enabled():
            raise ValueError('実験の学習保存には既存の永続同期設定 CORRECTION_DEFERRED_SYNC_ENABLED=1 が必要です。設定を管理者に確認してください。')
        validate_deferred_configuration()
        from database import save_session, save_news_history
        with self.backend.transaction():
            with self.connection(True) as cur:
                cur.execute('SELECT experiment_id FROM experiment.runs WHERE experiment_id=%s FOR UPDATE',(eid,))
                cur.execute('SELECT * FROM experiment.learning_steps WHERE experiment_id=%s AND step=%s FOR UPDATE',(eid,item['step']))
                saved = cur.fetchone()
            if saved['correction_id']:
                submitted = {'final_opinion':final_opinion,'final_reason':final_reason,'feedback':feedback,
                             'user_added':user_added,'reason_category':reason_category}
                if any(saved['data'].get(k) != value for k,value in submitted.items()):
                    raise ValueError('保存済みの訂正内容は変更できません。')
                return saved['correction_id']
            state,_ = self.state(eid)
            if (state['phase'] != 'learning' or item['step'] != state['corrections']+1
                    or item['revision'] != saved['revision']):
                raise ValueError('学習の進捗が変わりました。再読み込みしてください。')
            d = saved['data']
            if not final_opinion.strip():
                raise ValueError('あなたの意見を入力してください。')
            changed = (d['response']['selected_opinion_id'] != str(d['prediction']['predicted_opinion_id'])
                       or bool(d['response']['correction_text'].strip())
                       or final_opinion != d['review']['user_opinion'])
            if not changed:
                raise ValueError('意見の訂正がありません。あなたの意見や補足を入力してください。')
            save_news_history(user_id=run['user_id'],news_list=[d['news']],session_id=saved['session_id'])
            save_session(saved['session_id'],run['user_id'],d['news']['news_id'],d['news']['news_id'],False)
            candidates = dict(d['candidates'], participant_feedback={'category':reason_category,'text':final_reason})
            cid = save_news_records(user_id=run['user_id'],session_id=saved['session_id'],news=d['news'],
                opinion_candidates=candidates,prediction=d['prediction'],response=d['response'],review=d['review'],
                final_opinion=final_opinion,final_reason=final_reason,feedback_items=feedback,user_added=user_added)
            with self.connection(True) as cur:
                cur.execute("""UPDATE experiment.learning_steps SET correction_id=%s,revision=revision+1,updated_at=now(),
                    data=data || %s::jsonb WHERE experiment_id=%s AND step=%s""",
                    (cid,json.dumps({'final_opinion':final_opinion,'final_reason':final_reason,'feedback':feedback,'user_added':user_added,'reason_category':reason_category},ensure_ascii=False),eid,item['step']))
            return cid

    # 学習で使用済みの記事だけを取得して繰り返し提示を避ける関数
    def learning_news_ids(self, eid):
        self.run(eid)
        with self.connection() as cur:
            cur.execute("SELECT data->'news'->>'news_id' AS news_id FROM experiment.learning_steps WHERE experiment_id=%s AND correction_id IS NOT NULL", (eid,))
            return {r['news_id'] for r in cur.fetchall() if r['news_id']}
