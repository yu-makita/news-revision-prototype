"""通常モードの利用記録。評価データとは別に、同一操作を一度だけ保存する。"""
from access_control import require_owner


# 通常モードの確定回答と最初の対話発言を冪等に記録する関数
def record_normal_usage(user_id, kind, session_id, target_id=''):
    from evaluation_context import assert_learning_allowed
    from database import get_spreadsheet
    from postgres_storage import PostgresDatabase
    require_owner(user_id, write=True)
    assert_learning_allowed()
    if kind not in ('news_answer','dialogue_session') or not session_id:
        raise ValueError('利用記録の識別情報が不正です。')
    backend = get_spreadsheet()
    if not isinstance(backend,PostgresDatabase):
        return False
    with backend.transaction() as conn:
        if not conn.execute("SELECT to_regclass('experiment.normal_usage') IS NOT NULL").fetchone()[0]:
            return False
        conn.execute("""INSERT INTO experiment.normal_usage(user_id,kind,session_id,target_id)
            VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING""",(user_id,kind,session_id,str(target_id)))
    return True


# 最後の保存が成功した通常利用だけを冪等に記録する関数
def record_completed_usage(user_id, kind, session_id, target_id=''):
    from evaluation_context import assert_learning_allowed
    from database import get_spreadsheet
    from postgres_storage import PostgresDatabase
    require_owner(user_id,write=True)
    assert_learning_allowed()
    if kind not in ('news_answer','dialogue_session') or not session_id:
        raise ValueError('利用記録の識別情報が不正です。')
    backend=get_spreadsheet()
    if not isinstance(backend,PostgresDatabase):
        return False
    with backend.transaction() as conn:
        conn.execute("""INSERT INTO experiment.completed_usage(user_id,kind,session_id,target_id)
            VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING""",(user_id,kind,session_id,str(target_id)))
    return True


# 通常モードの利用量と同期状況を同じDBスナップショットで取得する関数
def usage_snapshot(cur, uid):
    # One SQL statement gives all counters the same MVCC snapshot.
    cur.execute("""SELECT statement_timestamp() AS captured_at,
        (SELECT p.ingested_at>=t.completion_started_at FROM app.participants p CROSS JOIN experiment.usage_tracking t WHERE p.user_id=%s) AS complete,
        (SELECT completion_started_at FROM experiment.usage_tracking) AS tracking_started_at,
        (SELECT count(*) FROM (
            SELECT session_id,target_id FROM experiment.completed_usage WHERE user_id=%s AND kind='news_answer'
            UNION SELECT COALESCE(NULLIF(n.session_id,''),n.correction_id),COALESCE(n.news_id,'') FROM app.news_opinion_records n
            WHERE n.user_id=%s AND NOT EXISTS(SELECT 1 FROM experiment.learning_steps s JOIN experiment.runs r USING(experiment_id)
                WHERE r.user_id=n.user_id AND s.correction_id=n.correction_id)
        ) saved_news) AS news,
        (SELECT count(*) FROM (
            SELECT session_id FROM experiment.completed_usage WHERE user_id=%s AND kind='dialogue_session'
            UNION SELECT session_id FROM app.correction_evidence WHERE user_id=%s AND source_type='dialogue' AND NULLIF(session_id,'') IS NOT NULL
        ) saved_dialogue) AS dialogue,
        (SELECT count(*) FROM app.correction_evidence WHERE user_id=%s AND source_type='dialogue' AND lower(has_user_correction) IN ('true','1')) AS dialogue_corrections,
        (SELECT count(*) FROM (
            SELECT user_id,correction_id FROM app.news_opinion_records WHERE user_id=%s
            UNION SELECT user_id,correction_id FROM app.correction_evidence WHERE user_id=%s AND source_type='news'
        ) e WHERE NOT EXISTS(SELECT 1 FROM experiment.learning_steps s JOIN experiment.runs r USING(experiment_id)
                             WHERE s.correction_id=e.correction_id AND r.user_id=e.user_id)
            AND NOT EXISTS(SELECT 1 FROM experiment.evaluation_imports i WHERE i.user_id=e.user_id AND i.correction_id=e.correction_id)) AS news_opinion_records,
        (SELECT count(*) FROM app.correction_evidence e WHERE user_id=%s AND source_type='news' AND lower(has_user_correction) IN ('true','1')
            AND NOT EXISTS(SELECT 1 FROM experiment.learning_steps s JOIN experiment.runs r USING(experiment_id) WHERE s.correction_id=e.correction_id AND r.user_id=e.user_id)
            AND NOT EXISTS(SELECT 1 FROM experiment.evaluation_imports i WHERE i.user_id=e.user_id AND i.correction_id=e.correction_id)) AS news_corrections,
        (SELECT count(*) FROM experiment.evaluation_imports WHERE user_id=%s) AS registered_imports,
        (SELECT count(*) FROM experiment.evaluation_imports i WHERE i.user_id=%s AND (i.synced_at IS NOT NULL OR EXISTS(
            SELECT 1 FROM private.correction_jobs j WHERE j.user_id=i.user_id AND j.job_id=i.job_id AND j.kind='rag_sync' AND j.status='succeeded'))) AS imported,
        (SELECT COALESCE(jsonb_object_agg(status,n),'{}'::jsonb) FROM
            (SELECT status,count(*) AS n FROM private.correction_jobs WHERE user_id=%s GROUP BY status) j) AS jobs""",(uid,)*12)
    r=cur.fetchone()
    return dict(news_usage=r['news'],
        dialogue_usage=r['dialogue'],
        dialogue_corrections=r['dialogue_corrections'],news_corrections=r['news_opinion_records'],
        news_text_corrections=r['news_corrections'],
        imported_evaluations=r['imported'],registered_imports=r['registered_imports'],
        observed_news_usage=r['news'],observed_dialogue_usage=r['dialogue'],
        usage_tracking_started_at=r['tracking_started_at'].isoformat() if r['tracking_started_at'] else None,
        usage_complete=bool(r['complete']),usage_definition='completed_save_v1',rag_sync=r['jobs'],captured_at=r['captured_at'].isoformat())
