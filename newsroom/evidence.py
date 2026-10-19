"""Import collector state, group related headlines, and preserve paragraph lineage."""
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit

from .store import digest, now


def words(text):
    return set(re.findall(r'\w+', unicodedata.normalize('NFC', text).lower()))


def similarity(left, right):
    a, b = words(left), words(right)
    return len(a & b) / max(1, len(a | b))


def vietnamese_text(text):
    """Conservative language gate for original narration; foreign text needs reviewed translation."""
    tokens = words(text)
    common = {'của', 'và', 'là', 'những', 'được', 'cho', 'trong', 'không', 'với', 'đã', 'này', 'một',
              'tại', 'đến', 'các', 'người', 'vào', 'sẽ', 'từ', 'về', 'có', 'lại', 'năm', 'đang',
              'dù', 'nhưng', 'vẫn', 'đúng', 'đấu', 'đây', 'cũng', 'trước', 'sau'}
    return len(tokens & common) >= 2 and bool(re.search('[ăâđêôơưàáảãạèéẻẽẹìíỉĩịòóỏõọùúủũụỳýỷỹỵ]', text.lower()))


def date_warning(value, maximum_hours, *, current=None):
    if not value:
        return 'Không xác định được ngày đăng có múi giờ'
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            return 'Ngày đăng chưa có múi giờ'
        hours = ((current or datetime.now(timezone.utc)) - stamp).total_seconds() / 3600
        if hours < -1:
            return 'Ngày đăng nằm trong tương lai'
        if hours > maximum_hours:
            return f'Bài cũ hơn {maximum_hours} giờ; cần kiểm tra lại tính thời sự'
    except (ValueError, TypeError):
        return 'Ngày đăng không hợp lệ'
    return None


def article_evidence(source, version, policy, age_hours):
    result = version['result']
    if source['source_status'] != 'html_fetched' or result['status'] != 'article_candidate':
        return [], []
    candidates = result.get('metadata', {}).get('published_candidates', [])
    dates = sorted({c['normalized_utc'] for c in candidates if c.get('normalized_utc')})
    published = dates[0] if len(dates) == 1 else None
    risks = list(result.get('warnings', []))
    warning = date_warning(published, age_hours)
    if warning:
        risks.append(warning)
    if len(dates) > 1:
        risks.append('Các nguồn metadata trong bài mâu thuẫn ngày đăng')
    if date_warning(source.get('latest_successful_fetched_at'), age_hours):
        risks.append('Lần tải nguồn đã cũ; không xem là dữ liệu trực tiếp hiện tại')
    title = (result.get('title') or {}).get('value', '')
    evidence = []
    for paragraph in result.get('paragraphs', []):
        text = paragraph.get('text', '').strip()
        if len(text) < 70 or len(text) > 1800 or len(text.split()) < 12:
            continue
        if re.match(r'^(?:xem thêm|tin liên quan|theo dõi|đọc thêm|ảnh:|video:|nguồn:)\b', text, re.I):
            continue
        evidence.append({'id': paragraph['id'], 'article_id': version['id'], 'text': text,
                         'url': source['url'], 'title': title, 'host': source['host'],
                         'published_at': published, 'fetched_at': source.get('latest_successful_fetched_at'),
                         'payload_sha256': version['payload_sha256'], 'text_sha256': paragraph['text_sha256'],
                         'training_eligible': (policy.get('training_eligible') is True
                                               and bool(policy.get('rights_evidence'))
                                               and policy.get('license', 'unverified') not in ('unverified', '', None)),
                         'license': policy.get('license', 'unverified'),
                         'rights_evidence': policy.get('rights_evidence', '')})
        if len(evidence) >= 3:
            break
    return evidence, risks


def import_topics(settings, store):
    directory = settings.collector
    report_path = directory / 'article_reports/latest.json'
    if not report_path.is_file():
        return {'imported': 0, 'message': 'Chưa có dữ liệu trích xuất. Hãy lấy dữ liệu mới.'}
    articles = json.loads(report_path.read_text(encoding='utf-8'))
    sources_path = directory / 'source_reports/latest.json'
    source_report = json.loads(sources_path.read_text(encoding='utf-8')) if sources_path.is_file() else {'sources': []}
    source_info = {s['url']: s for s in source_report['sources']}
    versions = {v['id']: v for v in articles['versions']}
    policies_path = settings.root / 'configs/source_policies.json'
    policies = json.loads(policies_path.read_text(encoding='utf-8')) if policies_path.is_file() else {}
    from .trends import latest_trends
    latest_feed = latest_trends(settings, store)
    observed = {t['query']: {n['url'] for n in t['related_news']} for t in latest_feed['trends']}
    groups = {}
    for source in articles['sources']:
        info = source_info.get(source['url'], {})
        discoveries = info.get('discoveries', [])
        queries = {d['context'].get('query') for d in discoveries if d.get('context', {}).get('query')}
        extraction = source.get('extraction') or {}
        version = versions.get(extraction.get('article_id'))
        if not version:
            continue
        evidence, risks = article_evidence(source, version, policies.get(source['host'], {}),
                                         settings.max_article_age_hours)
        if not evidence:
            continue
        title = evidence[0]['title']
        for query in queries or {title}:
            buckets = groups.setdefault(query, [])
            bucket = next((b for b in buckets if any(similarity(title, t) >= .23 for t in b['titles'])), None)
            if bucket is None:
                bucket = {'titles': [], 'evidence': [], 'risks': [], 'sources': []}
                buckets.append(bucket)
            bucket['titles'].append(title)
            bucket['evidence'].extend(evidence)
            bucket['risks'].extend(risks)
            bucket['sources'].append({'url': source['url'], 'host': source['host'], 'title': title,
                                      'status': source['source_status'], 'training_eligible': evidence[0]['training_eligible'],
                                      'license': evidence[0]['license']})
    imported = 0
    imported_ids = []
    for query, buckets in groups.items():
        for bucket in buckets:
            # Identical paragraphs across republishers do not become independent evidence.
            seen, unique = set(), []
            for e in bucket['evidence']:
                key = digest(' '.join(e['text'].casefold().split()))
                if key not in seen:
                    seen.add(key)
                    unique.append(e)
            hosts = {e['host'].removeprefix('www.') for e in unique}
            risks = sorted(set(bucket['risks']))
            if len(hosts) < 2:
                risks.append('Mới có một nguồn nội dung; chưa có đối chứng độc lập')
            if re.search(r'tử vong|ma túy|truy tố|khởi tố|tử tù|sức khỏe|thuốc|dưới 16', ' '.join(bucket['titles']), re.I):
                risks.append('Nội dung nhạy cảm; kết quả chỉ dựa trên các nguồn được dẫn')
            anchor = sorted(e['url'] for e in unique)[0]
            identifier = digest({'query': query, 'anchor': anchor})[:20]
            score = round(min(100, 35 + len(hosts) * 12 + min(15, len(unique) * 2) - len(risks) * 4), 1)
            store.put_topic({'id': identifier, 'query': query, 'headline': bucket['titles'][0],
                             'score': score, 'article_count': len({e['article_id'] for e in unique}),
                             'evidence': unique[:12], 'sources': bucket['sources'], 'risks': risks,
                             'grouping_method': 'headline_token_overlap_v1',
                             'observed_in_latest_feed': bool(set(e['url'] for e in unique) & observed.get(query, set())),
                             'independence_verified': False, 'imported_at': now()})
            imported += 1
            imported_ids.append(identifier)
    return {'imported': imported, 'topic_ids': imported_ids, 'article_status_counts': articles['status_counts']}


def topic_is_fresh(topic, maximum_hours):
    return bool(topic['evidence']) and all(
        date_warning(e.get('published_at'), maximum_hours) is None
        and date_warning(e.get('fetched_at'), maximum_hours) is None
        and vietnamese_text(e['text']) for e in topic['evidence'])


def collect_fresh(settings, store, max_urls=12, progress=None, *, queries=None, refresh=True):
    # Existing stdlib collectors retain their own locking, robots and pinned-IP safeguards.
    import sys
    scripts = str(settings.root / 'scripts')
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from collect_trends import collect, export_daily, load_config as trends_config
    from collect_trend_sources import collect_sources, input_entries, load_config as sources_config
    from extract_trend_article import extract_sources
    from trending_store import run_lock
    progress = progress or (lambda *_: None)
    with run_lock(settings.collector):
        progress('Đọc Google Trends Việt Nam', 10)
        collected = collect(trends_config(settings.root / 'configs/trending_daily.json'), settings.collector) if refresh else {}
        from .trends import latest_trends
        snapshot = latest_trends(settings, store)
        progress('Tải nguồn bài viết theo robots.txt', 30)
        config = sources_config(settings.root / 'configs/trend_sources.json') | {'max_urls': max_urls}
        entries = [{'url': n['url'], 'input_sha256': digest(snapshot),
                    'context': {'kind': 'trends_rss', 'query': t['query'], 'title': n.get('title', ''),
                                'source': n.get('source'), 'geo': 'VN',
                                'report_generated_at': snapshot['updated_at'], 'metadata_verified': False}}
                   for t in snapshot['trends'] if queries is None or t['query'] in queries
                   for n in t['related_news']]
        # Spread the bounded retrieval budget over different trends, rather than exhausting it on one query.
        entries.sort(key=lambda e: (e['context'].get('query', ''), e['url']))
        queues = {}
        for entry in entries:
            queues.setdefault(entry['context'].get('query', ''), []).append(entry)
        spread = []
        while any(queues.values()):
            for queue in queues.values():
                if queue:
                    spread.append(queue.pop(0))
        sources = collect_sources(config, settings.collector, entries=spread[:max_urls])
        progress('Trích xuất nội dung và metadata', 75)
        extracted = extract_sources(settings.collector, max_fetches=1000)
    progress('Gom sự kiện và lập hồ sơ nguồn', 90)
    imported = import_topics(settings, store)
    return {'trends': collected, 'sources': sources, 'extraction': extracted, **imported}
