"""日次バッチ専用PostgreSQL保存境界。Google Sheetsへ接続しない。"""
import os
import uuid
from datetime import datetime
from pathlib import Path

from postgres_storage import PostgresDatabase, text_value
from migration_tools.schema import COLUMNS


# Actionsの環境変数だけを使い証明書とホスト名を検証して接続する関数
def connect_batch():
    from migration_tools.postgres import connect
    try:
        required = ('PGHOST', 'PGPORT', 'PGDATABASE', 'PGUSER', 'PGPASSWORD', 'PGSSLROOTCERT')
        if any(not os.environ.get(name) for name in required):
            raise ValueError('PostgreSQL接続設定が不足しています。')
        if os.environ.get('PGSSLMODE', 'verify-full') != 'verify-full':
            raise ValueError('証明書検証を無効化できません。')
        certificate = os.environ['PGSSLROOTCERT']
        if not Path(certificate).is_file():
            raise ValueError('CA証明書が見つかりません。')
        settings = {name: os.environ[key] for name, key in (
            ('host', 'PGHOST'), ('port', 'PGPORT'), ('dbname', 'PGDATABASE'),
            ('user', 'PGUSER'), ('password', 'PGPASSWORD'))}
        settings.update(sslmode='verify-full', sslrootcert=certificate, connect_timeout=15,
                        application_name='news_revision_daily_news_batch')
        return connect(settings)
    except Exception:
        raise RuntimeError('日次ニュースのPostgreSQL接続に失敗しました。接続設定とCA証明書を確認してください。') from None


# 同日とニュースIDを一意キーとして原本監査付きで全件を原子的に保存する関数
def save_daily_news(news_list, batch_date=None, *, backend=None):
    today = batch_date or datetime.now().strftime('%Y-%m-%d')
    datetime.strptime(today, '%Y-%m-%d')
    fetched_at = datetime.now().isoformat(timespec='seconds')
    # 不正なIDを黙って落とさず、書込前にバッチを停止する。
    if any(not isinstance(news.get('news_id'), str) or not news['news_id'].strip() for news in news_list):
        raise ValueError('ニュースIDのない記事は保存できません。')
    backend = backend or PostgresDatabase(connect_batch)
    saved, duplicate = 0, 0
    with backend.transaction() as conn:
        conn.execute("SET LOCAL lock_timeout='15s'")
        conn.execute("SET LOCAL statement_timeout='60s'")
        existing = {r[0] for r in conn.execute('SELECT news_id FROM app.daily_news WHERE batch_date=%s', (today,)).fetchall()}
        for news in news_list:
            news_id = news['news_id'].strip()
            if news_id in existing:
                duplicate += 1
                continue
            record = {key: text_value(news.get(key)) for key in COLUMNS['daily_news']}
            record.update(batch_date=today, news_id=news_id, fetched_at=fetched_at,
                          ai_summary=text_value(news.get('ai_summary') or news.get('summary')))
            metadata = backend.provenance(conn, 'daily_news', record, 'daily_news_batch_insert')
            backend.insert(conn, 'app.daily_news', dict(record, **metadata, event_id=uuid.uuid4()))
            existing.add(news_id)
            saved += 1
    return {'saved_count': saved, 'skipped_count': duplicate, 'failed_count': 0, 'batch_date': today}
