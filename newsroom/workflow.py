"""One-click local production: sources, student, teacher, media, feedback learning."""
from .evidence import collect_fresh, topic_is_fresh
from .pipeline import make_briefing, render_briefing
from .trends import latest_trends, refresh_trends


def selected_trends(settings, store, identifiers):
    snapshot = latest_trends(settings, store)
    index = {t['id']: t for t in snapshot['trends']}
    if len(set(identifiers)) != len(identifiers) or any(i not in index for i in identifiers):
        raise ValueError('Lựa chọn xu hướng không còn hợp lệ; cập nhật danh sách rồi chọn lại')
    return snapshot, [index[i] for i in identifiers]


def process(settings, store, provider, request, progress):
    snapshot, selected = selected_trends(settings, store, request.get('trend_ids', []))
    if not snapshot['trends'] or snapshot.get('stale'):
        snapshot = refresh_trends(settings, store, lambda s, p: progress(s, int(p * .05)))
        _, selected = selected_trends(settings, store, request.get('trend_ids', []))
    candidates = selected or snapshot['trends'][:max(5, request.get('max_topics', 3))]
    if not candidates:
        raise ValueError('Google Trends chưa có xu hướng; hãy cập nhật lại')
    queries = [t['query'] for t in candidates]
    collection = collect_fresh(settings, store, max_urls=min(30, len(queries) * 3),
                               progress=lambda s, p: progress(s, 5 + int(p * .20)),
                               queries=queries, refresh=False)
    topics = [t for t in store.list_topics() if t['query'] in queries
              and t.get('observed_in_latest_feed') and topic_is_fresh(t, settings.max_article_age_hours)]
    chosen = []
    for query in queries:
        matches = sorted([t for t in topics if t['query'] == query], key=lambda t: -t['score'])
        if matches:
            chosen.append(matches[0])
        if len(chosen) == request.get('max_topics', 3):
            break
    if not chosen:
        raise ValueError('Chưa tải được nguồn tiếng Việt mới cho xu hướng đã chọn. Chọn xu hướng khác rồi chạy lại.')
    briefing = make_briefing(settings, store, provider, [t['id'] for t in chosen],
                             title='Điểm tin: ' + ', '.join(t['query'] for t in chosen)[:155],
                             progress=lambda s, p: progress(s, 25 + int(p * .30)))
    identifier = briefing['briefing_id']
    result = {**briefing, 'collection': collection,
              'skipped_trends': [q for q in queries if q not in {t['query'] for t in chosen}]}
    if request.get('render_video', True):
        try:
            progress('Xuất kết quả: giọng đọc và video', 58)
            result.update(render_briefing(settings, store, identifier,
                          lambda s, p: progress(s, 58 + int(p * .30))))
        except (OSError, RuntimeError, ValueError) as exc:
            result['media_error'] = str(exc)[:500]
    if request.get('learn', True):
        from .learning import observe_feedback, run_learning
        progress('Học từ phản hồi: kiểm tra và lưu bài học', 90)
        try:
            result['feedback'] = observe_feedback(settings, store, identifier)
            result['learning'] = run_learning(settings, store,
                                progress=lambda s, p: progress(s, 90 + int(p * .09)))
        except Exception as exc:
            error = str(exc)
            if settings.api_key:
                error = error.replace(settings.api_key, '[REDACTED]')
            result['learning'] = {'status': 'failed', 'error': error[:500]}
            progress('Văn bản đã lưu; bước học gặp lỗi', 99)
    brief = store.briefing(identifier)
    brief['workflow_result'] = result
    brief['learning'] = result.get('learning', {})
    status = 'completed' if brief.get('video_url') else 'text_ready'
    if brief['status'] == 'sources_changed':
        status = 'sources_changed'
    store.save_briefing(brief, status)
    return result
