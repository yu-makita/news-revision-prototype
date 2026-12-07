"""評価専用の進行、固定スナップショットと管理者の明示的な学習取り込み。"""
from copy import deepcopy
import json
import uuid
from access_control import require_admin, admin_subject
from experiment_store import ExperimentStore, CHECKPOINTS
from experiment_progress import AutomaticExperimentStore
from experiment_usage import usage_snapshot

PROTOCOL = 'pilot-evaluation-v3'


# 開始済みの時点と確定評価だけで次の作業を決定する関数
def evaluation_state(rows, checkpoints):
    started = {r['checkpoint'] for r in checkpoints}
    for point in CHECKPOINTS:
        done = {(r['evaluation_type'],r['slot']) for r in rows if r['checkpoint']==point and r['completed']}
        news=sum(('news',i) in done for i in range(1,6))
        dialogue=sum(('dialogue',i) in done for i in range(1,4))
        if news<5 or dialogue<3:
            return dict(phase='evaluation' if point in started else 'ready',point=point,
                        news=news,dialogue=dialogue,target=0,corrections=None)
    return dict(phase='complete',point='T3',news=5,dialogue=3,target=0,corrections=None)


# 本人の確定回答だけから取り込み原文を作成する関数
def participant_payload(data):
    actual=data.get('actual') or {}
    text=str(actual.get('opinion_text') or '').strip()
    if not text:
        raise ValueError('本人が確定した回答がありません。')
    if 'selected_reasons' in actual:
        candidates=actual.get('reason_candidates',[])
        selected=[r for r in actual['selected_reasons'] if isinstance(r,str) and r in candidates]
        free=str(actual.get('free_reason') or '').strip()
        other=str(actual.get('other_reason') or '').strip() if actual.get('other_selected') else ''
        reasons=[*selected,*([free] if free else []),*([other] if other else [])]
    else:
        selected=[]; free=str(actual.get('reason') or '').strip(); other=''
        reasons=[free] if free else []
    return dict(opinion_id=actual.get('opinion_id'),opinion_text=text,selected_reasons=selected,
                free_reason=free,other_reason=other,reason='\n'.join(reasons))


class EvaluationExperimentStore(AutomaticExperimentStore):
    # 新方式の追加テーブルが利用できるか確認する関数
    def ready(self):
        with self.connection() as cur:
            cur.execute("SELECT to_regclass('experiment.evaluation_runs') IS NOT NULL AND to_regclass('experiment.completed_usage') IS NOT NULL AS ready")
            return cur.fetchone()['ready']

    # 旧実験を変更せず参加者ごとの新方式実験を作成または復元する関数
    def ensure_run(self, uid):
        self.authorize(uid)
        with self.connection(True) as cur:
            cur.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('evaluation-experiment:'+uid,))
            cur.execute('SELECT r.* FROM experiment.runs r JOIN experiment.evaluation_runs m USING(experiment_id) WHERE m.user_id=%s',(uid,))
            row=cur.fetchone()
            if row:
                return row
            eid=str(uuid.uuid4())
            cur.execute("""INSERT INTO experiment.runs(experiment_id,name,user_id,started_at,baseline_corrections,conditions)
                VALUES(%s,%s,%s,now(),0,%s::jsonb) RETURNING *""",
                (eid,'評価実験｜'+uid,uid,json.dumps({'evaluation_protocol':PROTOCOL,'learning':False})))
            row=cur.fetchone()
            cur.execute('INSERT INTO experiment.evaluation_runs(user_id,experiment_id) VALUES(%s,%s)',(uid,eid))
            return row

    # 新方式は学習回数を参照せず旧方式は保存済み結果として取得する関数
    def state(self, eid):
        run=self.run(eid)
        if run['conditions'].get('evaluation_protocol') != PROTOCOL:
            state,rows=super().state(eid)
            return dict(state,legacy=True),rows
        with self.connection() as cur:
            cur.execute("""SELECT e.*,r.user_id,r.name,c.correction_count,c.count_source,c.snapshot
                FROM experiment.evaluations e JOIN experiment.runs r USING(experiment_id)
                JOIN experiment.checkpoints c USING(experiment_id,checkpoint)
                WHERE e.experiment_id=%s ORDER BY e.checkpoint,e.evaluation_type,e.slot""",(eid,))
            rows=cur.fetchall()
        return evaluation_state(rows,self.checkpoints(eid)),rows

    # 通常利用と取り込みと同期の現在値を本人の権限内で取得する関数
    def usage(self, uid):
        self.authorize(uid)
        with self.connection() as cur:
            return usage_snapshot(cur,uid)

    # 先行時点の完了を確認し開始時点の学習状態を一度だけ保存する関数
    def start_checkpoint(self, eid, point):
        run=self.run(eid)
        if run['conditions'].get('evaluation_protocol') != PROTOCOL or point not in CHECKPOINTS:
            raise ValueError('旧方式の実験は閲覧のみです。')
        with self.backend.transaction():
            with self.connection(True) as cur:
                cur.execute('SELECT experiment_id FROM experiment.runs WHERE experiment_id=%s FOR UPDATE',(eid,))
            points=self.checkpoints(eid)
            existing=next((r for r in points if r['checkpoint']==point),None)
            if existing:
                return existing
            state,_=self.state(eid)
            if state['phase']!='ready' or state['point']!=point:
                raise ValueError('直前の評価をすべて完了してから次の時点を開始してください。')
            with self.connection(True) as cur:
                snapshot=usage_snapshot(cur,run['user_id'])
                snapshot.update(evaluation_started_at=snapshot.pop('captured_at'),
                                evaluation_point=point,protocol=PROTOCOL)
                cur.execute("""INSERT INTO experiment.checkpoints(experiment_id,checkpoint,correction_count,count_source,snapshot)
                    VALUES(%s,%s,%s,'evaluation_usage_snapshot',%s::jsonb) RETURNING *""",
                    (eid,point,snapshot['news_corrections'],json.dumps(snapshot,ensure_ascii=False)))
                return cur.fetchone()

    # T0だけを初回開始し以降は利用者の明示的な開始操作を待つ関数
    def ensure_checkpoint(self, run, state):
        if state['phase']=='ready' and state['point']=='T0':
            return self.start_checkpoint(run['experiment_id'],'T0')

    # 開始済みで現在進行中の評価時点だけに回答を保存する関数
    def save(self, experiment_id, point, kind, slot, data, previous=None, completed=False):
        run=self.run(experiment_id)
        if run['conditions'].get('evaluation_protocol') != PROTOCOL:
            raise ValueError('旧方式の評価は閲覧のみです。')
        with self.backend.transaction():
            with self.connection(True) as cur:
                cur.execute('SELECT experiment_id FROM experiment.runs WHERE experiment_id=%s FOR UPDATE',(experiment_id,))
            state,_=self.state(experiment_id)
            if state['phase']!='evaluation' or state['point']!=point:
                raise ValueError('先に現在の評価時点を開始してください。')
            return ExperimentStore.save(self,experiment_id,point,kind,slot,data,previous,completed)

    # 取り込み対象と同期状態を管理者だけに提示する関数
    def import_preview(self, eid, points):
        require_admin()
        self.run(eid)
        if not points or any(p not in CHECKPOINTS for p in points):
            return []
        with self.connection() as cur:
            cur.execute("""SELECT e.evaluation_id,e.checkpoint,e.slot,e.data,e.completed,i.imported_at,i.progress,
                COALESCE(i.synced_at,CASE WHEN j.status='succeeded' THEN j.completed_at END) AS synced_at,
                CASE WHEN i.synced_at IS NOT NULL THEN 'succeeded' ELSE j.status END AS sync_status
                FROM experiment.evaluations e JOIN experiment.runs r USING(experiment_id)
                LEFT JOIN experiment.evaluation_imports i USING(evaluation_id)
                LEFT JOIN private.correction_jobs j ON j.job_id=i.job_id AND j.user_id=r.user_id
                WHERE e.experiment_id=%s AND e.checkpoint=ANY(%s) AND e.evaluation_type='news'
                AND e.data ? 'actual' ORDER BY e.checkpoint,e.slot""",(eid,list(points)))
            rows=cur.fetchall()
        return [dict(r,payload=participant_payload(r['data'])) for r in rows]

    # 評価原本を変更せず本人由来の情報と同期ジョブを一括で原子的に保存する関数
    def import_evaluations(self, eid, points, evaluation_ids):
        require_admin()
        from evaluation_context import assert_learning_allowed
        from correction_jobs import validate_deferred_configuration, CorrectionJobs
        from value_models import correction_record
        from value_store import ValueStore
        assert_learning_allowed()
        validate_deferred_configuration()
        run=self.run(eid)
        selected={str(uuid.UUID(str(value))) for value in evaluation_ids}
        if not selected:
            return 0
        imported=0
        with admin_subject(run['user_id']),self.backend.transaction():
            with self.connection(True) as cur:
                cur.execute('SELECT experiment_id FROM experiment.runs WHERE experiment_id=%s FOR UPDATE',(eid,))
            progress,_=self.state(eid)
            rows=self.import_preview(eid,points)
            if selected - {str(r['evaluation_id']) for r in rows}:
                raise ValueError('選択した評価が対象参加者・実験・時点の確定ニュース回答と一致しません。')
            rows=[r for r in rows if str(r['evaluation_id']) in selected]
            progress=dict(progress,import_batch_id=str(uuid.uuid4()),import_batch_size=sum(not r['imported_at'] for r in rows),selected_checkpoints=list(points))
            store=ValueStore(self.backend)
            for row in rows:
                if row['imported_at']:
                    continue
                payload=row['payload']; news=row['data'].get('news',{})
                cid='experiment-evaluation:'+str(row['evaluation_id'])
                record=correction_record(user_id=run['user_id'],correction_id=cid,source_type='news',
                    session_id='EVAL-IMPORT-'+str(eid),news_id=str(news.get('news_id','')),
                    context_title=news.get('title',''),context_text=news.get('summary') or news.get('ai_summary',''),
                    original_ai_text='',user_corrected_text='',user_reason=payload['reason'],
                    selected_opinion_id=str(payload['opinion_id']),selected_opinion_text=payload['opinion_text'],
                    user_final_opinion=payload['opinion_text'],has_user_correction=False,
                    selected_type='unknown',final_type='news_opinion',input_kind='replacement')
                persisted=store.stage('correction_evidence',record)
                job_id=CorrectionJobs(self.backend).enqueue(run['user_id'],'rag_sync',cid+':'+persisted['revision_id'],cid,persisted['revision_id'])
                with self.connection(True) as cur:
                    cur.execute("""INSERT INTO experiment.evaluation_imports(evaluation_id,experiment_id,user_id,checkpoint,
                        correction_id,job_id,progress,payload) VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb)""",
                        (row['evaluation_id'],eid,run['user_id'],row['checkpoint'],cid,job_id,
                         json.dumps(dict(progress,affected_active_evaluation=progress['phase']=='evaluation'),ensure_ascii=False),
                         json.dumps(payload,ensure_ascii=False)))
                imported+=1
        return imported

    # 評価開始後の通常操作と取り込みを保存日時のまま取得する関数
    def activity_after(self, eid, started_at, page=1):
        run=self.run(eid)
        if type(page) is not int or page<1:
            raise ValueError('ページ番号が不正です。')
        with self.connection() as cur:
            cur.execute("""SELECT created_at AS recorded_at,kind AS operation,session_id AS reference
                FROM experiment.normal_usage WHERE user_id=%s AND created_at>=%s
                UNION ALL SELECT completed_at,'completed_'||kind,session_id FROM experiment.completed_usage
                WHERE user_id=%s AND completed_at>=%s
                UNION ALL SELECT ingested_at,'saved_correction',correction_id FROM app.correction_evidence
                WHERE user_id=%s AND ingested_at>=%s
                AND correction_id NOT LIKE 'experiment-evaluation:%%'
                UNION ALL SELECT ingested_at,'correction_revision',revision_id FROM app.correction_revisions
                WHERE user_id=%s AND ingested_at>=%s
                UNION ALL SELECT completed_at,'rag_sync_completed',job_id::text FROM private.correction_jobs
                WHERE user_id=%s AND completed_at>=%s AND kind='rag_sync' AND status='succeeded'
                UNION ALL SELECT imported_at,'evaluation_import',evaluation_id::text FROM experiment.evaluation_imports
                WHERE user_id=%s AND imported_at>=%s ORDER BY recorded_at DESC,operation,reference LIMIT 25 OFFSET %s""",
                (run['user_id'],started_at)*6+((page-1)*25,))
            return cur.fetchall()

    # 廃止した実験内学習フェーズの開始を拒否する関数
    def learning_step(self, eid):
        raise ValueError('学習は通常モードを利用してください。')

    # 新方式から旧方式の学習下書きを更新させない関数
    def save_learning_draft(self, eid, item, data):
        raise ValueError('旧方式の学習記録は閲覧のみです。')

    # 新方式から旧方式の学習訂正を保存させない関数
    def finish_learning(self, *args, **kwargs):
        raise ValueError('学習は通常モードを利用してください。')

    # 対象実験の失敗した取り込み同期ジョブだけを管理者の明示操作で再試行する関数
    def retry_import_jobs(self, eid, points):
        require_admin()
        self.run(eid)
        if not points or any(p not in CHECKPOINTS for p in points):
            return 0
        with self.connection(True) as cur:
            cur.execute("""UPDATE private.correction_jobs j SET status='pending',attempts=0,available_at=now(),last_error_code=NULL
                WHERE status IN ('retry','dead') AND kind='rag_sync' AND EXISTS(
                SELECT 1 FROM experiment.evaluation_imports i WHERE i.experiment_id=%s AND i.checkpoint=ANY(%s)
                AND i.user_id=j.user_id AND i.correction_id=j.correction_id)""",(eid,list(points)))
            return cur.rowcount
