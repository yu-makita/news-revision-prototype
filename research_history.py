"""Canonical saved participant events. RAG projections are never counted as operations."""
from datetime import datetime, time, timedelta
from psycopg import sql
from access_control import require_admin
from research_data import JST

KINDS = ('参加者登録', 'ニュース提示', 'ニュース選択', '意見回答・訂正', '対話訂正',
         'その他の訂正', '訂正の変更履歴', '価値観フィードバック', '追加価値観の登録', '価値観推定・評価', '共通価値観フィードバック', '実験評価データ取り込み')


class HistoryQuery:
    def __init__(self, reader):
        self.reader = reader

    def events(self, naive_zone):
        require_admin()
        catalog = self.reader.catalog()
        sources = []

        def title(news_id):
            lookups = []
            if 'app.news_presentations' in catalog:
                lookups.append("(SELECT n.title FROM app.news_presentations n WHERE n.user_id=r.user_id AND n.session_id=to_jsonb(r)->>'session_id' AND n.news_id=" + news_id + " ORDER BY n.shown_at DESC NULLS LAST,n.event_id LIMIT 1)")
            if 'app.daily_news' in catalog:
                lookups.append("(SELECT n.title FROM app.daily_news n WHERE n.news_id=" + news_id + " ORDER BY n.fetched_at DESC NULLS LAST,n.event_id LIMIT 1)")
            return 'COALESCE(' + ','.join([*lookups, "''"]) + ')'

        def add(table, prefix, key, kind, topic="''", before="''", after="''", reason="''", correction="NULL::text", condition='true'):
            if table not in catalog:
                return
            dt = self.reader.timestamp(table, naive_zone)
            date_col = next((c for c in ('created_at', 'shown_at', 'updated_at') if c in catalog[table]), None)
            raw = sql.Identifier(date_col) if date_col else sql.SQL('NULL::text')
            sources.append(sql.SQL('''SELECT concat({prefix},':',r.user_id,':',{key}) AS event_key,
                r.user_id, {dt} AS event_at, {raw}::text AS recorded_at_raw,
                {kind}::text AS kind, {topic}::text AS topic, {before}::text AS before_text,
                {after}::text AS after_text, {reason}::text AS reason,
                {correction} AS correction_id, {table_name}::text AS source_table, to_jsonb(r) AS saved_record
                FROM {table} r WHERE {condition}''').format(
                    prefix=sql.Literal(prefix), key=sql.SQL(key), dt=dt or sql.SQL('NULL::timestamptz'), raw=raw,
                    kind=sql.SQL(kind), topic=sql.SQL(topic), before=sql.SQL(before), after=sql.SQL(after), reason=sql.SQL(reason),
                    correction=sql.SQL(correction), table_name=sql.Literal(table), table=sql.Identifier(*table.split('.')),
                    condition=sql.SQL(condition)))

        add('app.participants', 'registration', 'r.user_id', "'参加者登録'", after="'登録記録（プロフィールは現在の保存状態）'")
        # The event table alone represents selection; heads/resolutions/presentations are not replicas of this event.
        add('app.news_selection_events', 'selection', 'r.event_id::text', "'ニュース選択'",
            title('r.selected_news_id'), after="CASE WHEN lower(r.none_selected) IN ('true','1') THEN '該当するニュースなし' ELSE r.selected_news_id END")
        news_topic = title('r.news_id')
        if 'app.correction_evidence' in catalog:
            news_topic = "COALESCE(NULLIF(" + news_topic + ",''),(SELECT e.context_title FROM app.correction_evidence e WHERE e.user_id=r.user_id AND e.correction_id=r.correction_id),'')"
        add('app.news_opinion_records', 'opinion', 'r.correction_id', "'意見回答・訂正'", news_topic,
            'r.ai_predicted_opinion', "COALESCE(NULLIF(r.user_final_opinion,''),r.user_selected_opinion)",
            "COALESCE(NULLIF(r.user_final_difference_reason,''),r.correction_text)", 'r.correction_id')
        evidence_condition = 'true'
        if 'app.news_opinion_records' in catalog:
            evidence_condition = 'NOT EXISTS (SELECT 1 FROM app.news_opinion_records n WHERE n.user_id=r.user_id AND n.correction_id=r.correction_id)'
        add('app.correction_evidence', 'correction', 'r.correction_id',
            "CASE WHEN r.correction_id LIKE 'experiment-evaluation:%%' THEN '実験評価データ取り込み' WHEN r.source_type='dialogue' THEN '対話訂正' WHEN r.source_type='news' THEN '意見回答・訂正' ELSE 'その他の訂正' END",
            "COALESCE(NULLIF(r.context_title,''),r.context_text)", 'r.original_ai_text', 'r.user_corrected_text',
            'r.user_reason', 'r.correction_id', evidence_condition)
        revision_topic = "''"
        if 'app.correction_evidence' in catalog:
            revision_topic = "(SELECT e.context_title FROM app.correction_evidence e WHERE e.user_id=r.user_id AND e.correction_id=r.correction_id)"
        previous_text = "''"
        if 'app.correction_revisions' in catalog and 'app.correction_evidence' in catalog:
            previous_text = "COALESCE((SELECT p.user_corrected_text FROM app.correction_revisions p WHERE p.user_id=r.user_id AND p.revision_id=r.parent_revision_id),(SELECT e.user_corrected_text FROM app.correction_evidence e WHERE e.user_id=r.user_id AND e.correction_id=r.correction_id))"
        add('app.correction_revisions', 'revision', 'r.revision_id', "'訂正の変更履歴'", revision_topic,
            before=previous_text, after='r.user_corrected_text', reason='r.user_reason', correction='r.correction_id')
        added = "NULLIF(r.ai_hypothesis,'') IS NULL AND r.hypothesis_index='0' AND NULLIF(r.user_correction,'') IS NOT NULL"
        add('app.value_feedback', 'feedback', 'r.feedback_id', "CASE WHEN " + added + " THEN '追加価値観の登録' ELSE '価値観フィードバック' END",
            revision_topic, 'r.ai_hypothesis', 'r.user_correction', "concat('保存された評価：',r.user_rating)", 'r.correction_id')
        # individual_values is a projection when a corresponding original feedback exists.
        value_condition = 'true'
        if 'app.value_feedback' in catalog:
            match = 'f.feedback_id=r.feedback_id'
            if 'app.individual_value_feedback_links' in catalog:
                match += ' OR EXISTS (SELECT 1 FROM app.individual_value_feedback_links l WHERE l.user_id=r.user_id AND l.individual_value_id=r.individual_value_id AND l.matched_feedback_id=f.feedback_id)'
            value_condition = 'NOT EXISTS (SELECT 1 FROM app.value_feedback f WHERE f.user_id=r.user_id AND (' + match + '))'
        add('app.individual_values', 'individual', 'r.individual_value_id',
            "CASE WHEN r.value_origin='user_added' THEN '追加価値観の登録' ELSE '価値観推定・評価' END",
            'r.context_title', 'r.ai_hypothesis', 'r.value_text', 'r.user_correction', 'r.correction_id', value_condition)
        add('app.common_value_feedback', 'common_feedback', 'r.common_feedback_id', "'共通価値観フィードバック'",
            before='r.ai_hypothesis', after='r.value_text', reason='r.user_correction')
        if 'app.news_presentations' in catalog:
            dt = self.reader.timestamp('app.news_presentations', naive_zone)
            sources.append(sql.SQL('''SELECT concat('presentation:',r.user_id,':',md5(concat_ws('|',r.session_id,r.shown_at))) AS event_key,
                r.user_id,{dt} AS event_at,r.shown_at::text AS recorded_at_raw,'ニュース提示'::text AS kind,
                string_agg(DISTINCT r.title,E'\n' ORDER BY r.title) AS topic,''::text AS before_text,
                ''::text AS after_text,''::text AS reason,NULL::text AS correction_id,
                'app.news_presentations'::text AS source_table,jsonb_build_object('提示されたニュース',jsonb_agg(to_jsonb(r) ORDER BY r.event_id)) AS saved_record
                FROM app.news_presentations r GROUP BY r.user_id,r.session_id,r.shown_at''').format(dt=dt))
        if not sources:
            raise ValueError('履歴の保存先がありません。')
        return sql.SQL(' UNION ALL ').join(sources)

    def query(self, user_id=None, kinds=None, start=None, end=None, naive_zone='UTC', keyword=''):
        require_admin()
        if kinds and any(kind not in KINDS for kind in kinds):
            raise ValueError('履歴の種類が不正です。')
        conditions, params = [], []
        from research_data import keyword_pattern
        pattern = keyword_pattern(keyword)
        if pattern:
            conditions.append(sql.SQL("(e.user_id ILIKE %s ESCAPE '!' OR COALESCE(to_jsonb(p)->>'display_name','') ILIKE %s ESCAPE '!' OR e.kind ILIKE %s ESCAPE '!' OR e.topic ILIKE %s ESCAPE '!')"))
            params.extend([pattern]*4)
        if user_id:
            conditions.append(sql.SQL('e.user_id=%s'))
            params.append(user_id)
        if kinds:
            conditions.append(sql.SQL('e.kind=ANY(%s)'))
            params.append(list(kinds))
        if start:
            conditions.append(sql.SQL('e.event_at >= %s'))
            params.append(datetime.combine(start, time.min, JST))
        if end:
            conditions.append(sql.SQL('e.event_at < %s'))
            params.append(datetime.combine(end + timedelta(days=1), time.min, JST))
        condition = sql.SQL(' AND ').join(conditions) if conditions else sql.SQL('true')
        base = sql.SQL('WITH events AS ({events}) SELECT e.*,COALESCE(NULLIF(to_jsonb(p)->>\'display_name\',\'\'),p.user_id) AS display_name FROM events e JOIN app.participants p ON p.user_id=e.user_id WHERE {condition}').format(
            events=self.events(naive_zone), condition=condition)
        return base, params

    def page(self, *, user_id=None, kinds=None, start=None, end=None, naive_zone='UTC', page=1, size=25, keyword=''):
        require_admin()
        if type(page) is not int or page < 1 or type(size) is not int or not 1 <= size <= 100:
            raise ValueError('ページ指定が不正です。')
        base, params = self.query(user_id, kinds, start, end, naive_zone, keyword)
        current = sql.SQL('NULL::jsonb')
        if 'app.current_corrections' in self.reader.catalog():
            current = sql.SQL('(SELECT to_jsonb(c) FROM app.current_corrections c WHERE c.user_id=history.user_id AND c.correction_id=history.correction_id)')
        with self.reader.read() as conn:
            total = conn.execute(sql.SQL('SELECT count(*) FROM ({}) history').format(base), params).fetchone()[0]
            pages = max(1, (total + size - 1) // size)
            page = min(page, pages)
            cursor = conn.execute(sql.SQL('SELECT history.*,{} AS current_record FROM ({}) history ORDER BY event_at DESC NULLS LAST,event_key DESC LIMIT %s OFFSET %s').format(current, base),
                                  [*params, size, (page - 1) * size])
            names = [c.name for c in cursor.description]
            rows = [dict(zip(names, row)) for row in cursor.fetchall()]
        return {'total': total, 'page': page, 'pages': pages, 'rows': rows}

    def counts(self, user_id, naive_zone='UTC'):
        require_admin()
        base, params = self.query(user_id=user_id, naive_zone=naive_zone)
        with self.reader.read() as conn:
            return dict(conn.execute(sql.SQL('SELECT kind,count(*) FROM ({}) history GROUP BY kind ORDER BY kind').format(base), params).fetchall())
