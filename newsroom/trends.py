"""Latest successful RSS snapshot, independent of article retrieval."""
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
import sys

from .store import digest


def collector_modules(settings):
    path = str(settings.root / 'scripts')
    if path not in sys.path:
        sys.path.insert(0, path)


def latest_trends(settings, store):
    path = settings.collector / 'trends.sqlite'
    if not path.is_file():
        return {'trends': [], 'updated_at': None, 'stale': True}
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        latest = db.execute("SELECT * FROM fetches WHERE geo='VN' ORDER BY id DESC LIMIT 1").fetchone()
        fetched = db.execute("SELECT * FROM fetches WHERE geo='VN' AND status='ok' ORDER BY id DESC LIMIT 1").fetchone()
        if not fetched:
            return {'trends': [], 'updated_at': None, 'stale': True,
                    'error': 'Chưa lấy được Google Trends; bấm cập nhật để thử lại.'}
        items = [json.loads(r[0]) for r in db.execute(
            'SELECT item_json FROM observations WHERE fetch_id=? ORDER BY rowid', (fetched['id'],))]
    topics = store.list_topics()
    trends = []
    for item in items:
        query = item['query']
        news = item.get('news', [])
        urls = {n['url'] for n in news}
        trends.append({'id': digest({'query': query})[:20], 'query': query,
                       'traffic': item.get('approx_traffic_raw') or 'Chưa có số liệu',
                       'traffic_value': item.get('approx_traffic_value'),
                       'started_at': item.get('feed_published_at'), 'related_news': news,
                       'topic_ids': [t['id'] for t in topics if t['query'] == query
                                     and any(e['url'] in urls for e in t['evidence'])]})
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(fetched['fetched_at'])).total_seconds()
    return {'trends': trends, 'updated_at': fetched['fetched_at'], 'stale': age > 5400,
            'error': 'Lần cập nhật gần nhất lỗi; đang hiển thị lần lấy thành công trước.'
                     if latest and latest['status'] != 'ok' else None}


def refresh_trends(settings, store, progress=None):
    collector_modules(settings)
    from collect_trends import collect, export_daily, load_config
    from trending_store import run_lock
    progress = progress or (lambda *_: None)
    with run_lock(settings.collector):
        progress('Cập nhật Google Trends Việt Nam', 15)
        config = load_config(settings.root / 'configs/trending_daily.json')
        collect(config, settings.collector)
        export_daily(config, settings.collector)
    progress('Đã cập nhật danh sách xu hướng', 95)
    return latest_trends(settings, store)
