"""Export reviewed teacher feedback with explicit source and provider training permission."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from newsroom.settings import load_settings
from newsroom.store import Store, digest
from newsroom.training import export_feedback


def feedback_record(store, identifier, api_terms):
    with store.connection() as db:
        db.execute('BEGIN')
        return _feedback_record(db, identifier, api_terms)


def _feedback_record(db, identifier, api_terms):
    row = db.execute('SELECT data FROM briefings WHERE id=?', (identifier,)).fetchone()
    if not row:
        raise KeyError('Unknown briefing')
    brief = json.loads(row['data'])
    review = db.execute("SELECT * FROM reviews WHERE entity_type='briefing' AND entity_id=? AND stage='script' ORDER BY id DESC LIMIT 1", (identifier,)).fetchone()
    if not review or review['decision'] != 'approved' or review['revision'] != digest(brief['script']):
        raise ValueError('Script needs current human approval before feedback export')
    Store._require_sources(db, brief)
    teacher = brief.get('teacher_review', {})
    if teacher.get('status') != 'completed' or not teacher.get('request_id'):
        raise ValueError('No completed teacher response with a durable request receipt')
    if api_terms != 'explicit_training_permission':
        raise ValueError('Provider training terms have not been explicitly recorded')
    evidence = [e for topic_id in brief['topic_revisions']
                for e in json.loads(db.execute('SELECT data FROM topics WHERE id=?', (topic_id,)).fetchone()['data'])['evidence']]
    if not evidence or any(e.get('training_eligible') is not True or not e.get('rights_evidence') for e in evidence):
        raise ValueError('Every source requires training eligibility and rights evidence')
    return {'id': identifier, 'group_id': 'event-' + '-'.join(sorted(brief['topic_revisions'])),
            'original': json.dumps({'task': 'Viết bản tin chỉ theo nguồn',
                                    'evidence': evidence, 'student_draft': brief['student_draft']}, ensure_ascii=False),
            'revised': json.dumps(brief['script'], ensure_ascii=False), 'evidence': evidence,
            'training_eligible': True, 'api_terms': api_terms,
            'source_rights': 'explicit_training_permission',
            'provenance': {'briefing_id': identifier, 'teacher_request_id': teacher['request_id'],
                           'model': teacher.get('model'), 'human_review': [dict(r) for r in db.execute(
                               "SELECT * FROM reviews WHERE entity_type='briefing' AND entity_id=? ORDER BY id", (identifier,))],
                           'topic_ids': sorted(brief['topic_revisions'])}}


def group_related(records):
    """Any shared source event connects examples into the same train/heldout group."""
    parents = list(range(len(records)))
    def find(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i
    seen = {}
    for i, record in enumerate(records):
        for topic in record['provenance']['topic_ids']:
            if topic in seen:
                parents[find(i)] = find(seen[topic])
            seen[topic] = i
    groups = {}
    for i, record in enumerate(records):
        groups.setdefault(find(i), set()).update(record['provenance']['topic_ids'])
    for i, record in enumerate(records):
        record['group_id'] = 'events-' + digest(sorted(groups[find(i)]))[:20]
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--briefing', action='append', required=True)
    parser.add_argument('--terms-file', type=Path, required=True,
                        help='JSON with api_terms=explicit_training_permission and permission_evidence')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    terms = json.loads(args.terms_file.read_text(encoding='utf-8'))
    if not terms.get('permission_evidence'):
        raise ValueError('Record the provider permission reference before export')
    destination = args.output.resolve()
    permitted = ROOT / 'runs/newsroom_training'
    if not destination.is_relative_to(permitted) or destination.exists():
        raise ValueError('Choose a new JSONL path inside runs/newsroom_training')
    store = Store(load_settings().database)
    with store.connection() as db:
        db.execute('BEGIN')
        records = group_related([_feedback_record(db, identifier, terms.get('api_terms')) for identifier in args.briefing])
    for record in records:
        record['provenance']['provider_permission_evidence'] = terms['permission_evidence']
    count = export_feedback(records, destination)
    print(json.dumps({'exported': count, 'output': str(destination)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
