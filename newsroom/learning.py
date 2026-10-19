"""Durable automatic feedback learning, bounded by provenance and measurable evaluation."""
import json
import re
import uuid
from pathlib import Path

from .store import digest, encoded, now

REASON_LABELS = {
    'completed_teacher_receipt_missing': 'Chưa có phản hồi giáo viên hoàn tất kèm mã yêu cầu.',
    'provider_training_permission_missing': 'Chưa có điều khoản cho phép dùng đầu ra của nhà cung cấp để huấn luyện.',
    'source_grounding_check_failed': 'Bản sửa chưa vượt kiểm tra đối chiếu nguồn.',
    'source_revision_changed': 'Nguồn đã thay đổi so với lúc giáo viên sửa bài.',
    'source_evidence_missing': 'Thiếu đoạn nguồn.',
    'teacher_correction_missing': 'Thiếu nội dung giáo viên sửa.',
    'source_training_rights_missing': 'Chưa có bằng chứng quyền dùng nguồn để huấn luyện.',
    'superseded_feedback_snapshot': 'Bản phản hồi đã được thay thế bởi phiên bản mới.'}


def _init(store):
    with store.connection() as db:
        db.executescript('''CREATE TABLE IF NOT EXISTS learning_examples(
          id TEXT PRIMARY KEY, briefing_id TEXT NOT NULL, data TEXT NOT NULL,
          eligible INTEGER NOT NULL, reasons TEXT NOT NULL, trained_run TEXT, created_at TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS learning_runs(
          id TEXT PRIMARY KEY, status TEXT NOT NULL, report TEXT NOT NULL, created_at TEXT NOT NULL);''')


def _config(settings, store):
    defaults = dict(enabled=True, minimum_examples=10, maximum_examples=64, epochs=2,
                    context=512, learning_rate=0.0001, max_new_tokens=96,
                    auto_activate=True, minimum_generation_pass_rate=0.8)
    path = settings.root / 'configs/learning.json'
    if path.is_file():
        defaults.update(json.loads(path.read_text(encoding='utf-8')))
    defaults.update(store.config('learning', {}))
    if not 2 <= defaults['minimum_examples'] <= defaults['maximum_examples'] <= 128:
        raise ValueError('Learning dataset bounds must be 2 <= minimum <= maximum <= 128')
    if not 1 <= defaults['epochs'] <= 5 or not 64 <= defaults['context'] <= 1024:
        raise ValueError('Learning epoch/context bounds exceeded')
    if not 1 <= defaults['max_new_tokens'] <= 256 or not 0 < defaults['learning_rate'] <= 0.001:
        raise ValueError('Learning generation/rate bounds exceeded')
    if not 0 <= defaults['minimum_generation_pass_rate'] <= 1:
        raise ValueError('Invalid generation pass rate')
    return defaults


def observe_feedback(settings, store, briefing_id):
    _init(store)
    brief = store.briefing(briefing_id)
    teacher = brief.get('teacher_review') or {}
    terms = teacher.get('training_terms') or {}
    reasons, evidence = [], []
    if teacher.get('status') != 'completed' or not teacher.get('request_id'):
        reasons.append('completed_teacher_receipt_missing')
    if terms.get('permission') != 'explicit_training_permission' or not terms.get('reference') or not terms.get('verified_at') or terms.get('model') != teacher.get('model'):
        reasons.append('provider_training_permission_missing')
    if not brief.get('quality', {}).get('passed') or not teacher.get('proposal_quality', {}).get('passed'):
        reasons.append('source_grounding_check_failed')
    for identifier, revision in brief.get('topic_revisions', {}).items():
        topic = store.topic(identifier)
        if digest(topic['evidence']) != revision:
            reasons.append('source_revision_changed')
        evidence.extend(topic['evidence'])
    if not evidence:
        reasons.append('source_evidence_missing')
    for source in evidence:
        rights = source.get('training_rights') or {}
        structured = (rights.get('permission') in ('first_party_original', 'explicit_training_permission')
                      and rights.get('reference') and rights.get('verified_at'))
        existing = (source.get('training_eligible') is True and source.get('license')
                    and source.get('rights_evidence'))
        if not (structured or existing):
            reasons.append('source_training_rights_missing:' + str(source.get('id', 'unknown')))
    script = teacher.get('proposed_script') or {}
    items = script.get('items') or [{}]
    if not any(item.get('narration', '').strip() for item in items):
        reasons.append('teacher_correction_missing')
    from .student import build_prompt
    snapshots = []
    for index, item in enumerate(items):
        selected = [e for e in evidence if e['id'] in item.get('evidence_ids', [])] or evidence
        row = dict(id=f'{briefing_id}:{index}', group_id='events-' + digest(sorted(brief.get('topic_revisions', {})))[:20],
                   original=build_prompt(selected), revised=item.get('narration', ''), evidence=selected,
                   raw_student_text=(brief.get('student_draft') or {}).get('text', ''),
                   provenance=dict(briefing_id=briefing_id, teacher_request_id=teacher.get('request_id'),
                                   teacher_model=teacher.get('model'), provider_terms=terms,
                                   topic_ids=sorted(brief.get('topic_revisions', {})),
                                   source_versions=brief.get('topic_revisions', {}), origin='news_teacher_feedback'),
                   training_eligible=not reasons, api_terms='explicit_training_permission',
                   source_rights='explicit_training_permission')
        snapshots.append((digest(row), row))
    with store.connection() as db:
        identifiers = {identifier for identifier, row in snapshots}
        for old in db.execute('SELECT id FROM learning_examples WHERE briefing_id=?', (briefing_id,)).fetchall():
            if old['id'] not in identifiers:
                db.execute('UPDATE learning_examples SET eligible=0,reasons=? WHERE id=?',
                           (encoded(['superseded_feedback_snapshot']), old['id']))
        for identifier, row in snapshots:
            db.execute('INSERT OR IGNORE INTO learning_examples VALUES(?,?,?,?,?,?,?)',
                       (identifier, briefing_id, encoded(row), int(not reasons), encoded(sorted(set(reasons))), None, now()))
    return dict(example_id=snapshots[0][0], examples=[s[0] for s in snapshots], eligible=not reasons,
                reasons=sorted(set(reasons)), status='collected')


def generation_check(text, row):
    source = ' '.join(e['text'] for e in row['evidence'])
    numbers = set(re.findall(r'\d+', text))
    unsupported = sorted(numbers - set(re.findall(r'\d+', source)))
    target_words = set(re.findall(r'\w+', row['revised'].lower()))
    words = re.findall(r'\w+', text.lower())
    overlap = len(set(words) & target_words) / max(1, len(set(words)))
    repetition = len(set(words)) / max(1, len(words))
    return dict(passed=bool(len(words) >= 5 and not unsupported and overlap >= 0.8 and repetition >= 0.4),
                nonempty=bool(text.strip()), unsupported_numbers=unsupported,
                target_word_precision=overlap, lexical_diversity=repetition,
                scope='heuristic_generation_regression_not_factual_verification')


def learning_status(settings, store):
    _init(store)
    counts = store.query('SELECT COUNT(*) AS total,SUM(eligible) AS eligible,SUM(trained_run IS NOT NULL) AS trained FROM learning_examples')[0]
    last = store.query('SELECT report FROM learning_runs ORDER BY created_at DESC,rowid DESC LIMIT 1')
    active = store.config('active_student_checkpoint')
    report = json.loads(last[0]['report']) if last else None
    rejected = store.query('SELECT reasons,COUNT(*) AS count FROM learning_examples WHERE eligible=0 GROUP BY reasons')
    return dict(status=report['status'] if report else 'collecting', examples_total=counts['total'],
                eligible_examples=counts['eligible'] or 0, trained_examples=counts['trained'] or 0,
                active_checkpoint=active, last_run=report,
                message='Đã lưu phản hồi chưa có nghĩa là đã huấn luyện. Cần quyền dùng nguồn và điều khoản cho phép học từ phản hồi.',
                ineligible_reasons=[dict(reasons=json.loads(r['reasons']), count=r['count'],
                                         messages=[REASON_LABELS.get(x.split(':')[0], x) for x in json.loads(r['reasons'])]) for r in rejected])


def recover_learning(settings, store):
    """Call once at service startup after establishing project process ownership."""
    _init(store)
    with store.connection() as db:
        rows = db.execute("SELECT id,report FROM learning_runs WHERE status='running'").fetchall()
        for row in rows:
            report = json.loads(row['report'])
            report.update(status='interrupted', error='Dịch vụ đã khởi động lại trước khi hoàn tất vòng học.')
            db.execute('UPDATE learning_runs SET status=?,report=? WHERE id=?',
                       ('interrupted', encoded(report), row['id']))
    return len(rows)


def run_learning(settings, store, progress=None):
    _init(store)
    config = _config(settings, store)
    progress = progress or (lambda *_: None)
    identifier = uuid.uuid4().hex
    report = dict(id=identifier, status='running', created_at=now(), dataset_origin='news_teacher_feedback')
    def persist():
        store.execute('INSERT INTO learning_runs VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,report=excluded.report',
                      (identifier, report['status'], encoded(report), report['created_at']))
        return report
    with store.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute("SELECT 1 FROM learning_runs WHERE status='running'").fetchone():
            return dict(status='already_running')
        db.execute('INSERT INTO learning_runs VALUES(?,?,?,?)', (identifier, 'running', encoded(report), report['created_at']))
    try:
        # Recheck current source versions/rights before using historical snapshots.
        candidates = store.query('SELECT DISTINCT briefing_id FROM learning_examples WHERE eligible=1 AND trained_run IS NULL')
        for candidate in candidates:
            snapshots = store.query('SELECT data FROM learning_examples WHERE briefing_id=? LIMIT 1', (candidate['briefing_id'],))
            if json.loads(snapshots[0]['data']).get('provenance', {}).get('origin') == 'news_teacher_feedback':
                observe_feedback(settings, store, candidate['briefing_id'])
        rows = store.query('SELECT id,data FROM learning_examples WHERE eligible=1 AND trained_run IS NULL ORDER BY created_at,id LIMIT ?', (config['maximum_examples'],))
        if not config['enabled'] or len(rows) < config['minimum_examples']:
            report.update(status='disabled' if not config['enabled'] else 'insufficient_eligible_data',
                          eligible_examples=len(rows), required_examples=config['minimum_examples'])
            return persist()
        from scripts.newsroom_feedback import group_related
        from .training import split_records, export_feedback, tune
        from .student import load_student, generate_text, sha256, load_adapter, MODEL_SHA
        records = group_related([json.loads(r['data']) for r in rows])
        origins = sorted({r['provenance'].get('origin', 'unspecified') for r in records})
        report['dataset_origin'] = origins[0] if len(origins) == 1 else origins
        train, heldout = split_records(records)
        output = settings.output / 'learning' / identifier
        output.mkdir(parents=True, exist_ok=False)
        export_feedback(records, output / 'feedback.jsonl')
        import torch
        device = 'cuda' if torch.cuda.is_available() else 'cpu'
        model, tokenizer = load_student(device)
        active = store.config('active_student_checkpoint')
        if active:
            load_adapter(model, active, settings.root)
        progress('Đánh giá học sinh trước khi học', 5)
        before_text = [generate_text(model, tokenizer, r['evidence'], config['max_new_tokens']) for r in heldout]
        before = [generation_check(t, r) for t, r in zip(before_text, heldout)]
        trained = tune(model, tokenizer, train, heldout, epochs=config['epochs'], context=config['context'],
                       lr=config['learning_rate'], output=output, progress=progress)
        candidate = dict(path=str((output / 'best.safetensors').relative_to(settings.root)),
                         sha256=sha256(output / 'best.safetensors'), base_model_sha256=MODEL_SHA)
        load_adapter(model, candidate, settings.root)
        after_text = [generate_text(model, tokenizer, r['evidence'], config['max_new_tokens']) for r in heldout]
        after = [generation_check(t, r) for t, r in zip(after_text, heldout)]
        before_score = sum(c['passed'] for c in before) / len(before)
        after_score = sum(c['passed'] for c in after) / len(after)
        regression = any(a['passed'] and not b['passed'] for a, b in zip(before, after))
        activate = (config['auto_activate'] and after_score >= config['minimum_generation_pass_rate']
                    and after_score > before_score and not regression)
        if activate:
            store.set_config('active_student_checkpoint', candidate)
            registry = settings.output / 'learning/active.json'
            registry.parent.mkdir(parents=True, exist_ok=True)
            pending = registry.with_suffix('.tmp')
            pending.write_text(encoded(candidate), encoding='utf-8')
            pending.replace(registry)
        report.update(status='activated' if activate else 'trained_not_activated', training=trained,
                      checkpoint=candidate, dataset_sha256=sha256(output / 'feedback.jsonl'),
                      generation=dict(before=before, after=after, before_text=before_text, after_text=after_text,
                                      before_pass_rate=before_score, after_pass_rate=after_score, regression=regression),
                      activation_reason='generation_improved_without_regression' if activate else 'generation_gate_not_met',
                      trained_examples=len(train), heldout_examples=len(heldout))
        train_ids = {r['id'] for r in train}
        with store.connection() as db:
            for record in rows:
                if json.loads(record['data'])['id'] in train_ids:
                    db.execute('UPDATE learning_examples SET trained_run=? WHERE id=?', (identifier, record['id']))
        (output / 'learning-report.json').write_text(encoded(report), encoding='utf-8')
        progress('Đã hoàn tất vòng học và kiểm tra sinh văn bản', 100)
        return persist()
    except Exception as exc:
        report.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        persist()
        raise
