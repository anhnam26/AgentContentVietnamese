"""Extract versioned article candidates from stored source HTML, without network access."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from collect_trends import markdown_text
from trend_article_extract import MAX_BYTES, extract_article
from trend_article_store import article_report, eligible_fetches, migrate_articles, save_extraction
from trend_source_store import open_source_store
from trending_store import atomic_write, json_text, run_lock

ROOT = Path(__file__).resolve().parents[1]


def read_raw(output, digest):
    if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
        raise ValueError('Invalid raw payload SHA-256')
    directory = (Path(output) / 'raw_sources').resolve()
    path = (directory / (digest + '.html')).resolve()
    if not path.is_relative_to(directory):
        raise ValueError('Raw HTML path escapes raw_sources')
    with path.open('rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError('Raw HTML exceeds limit or SHA-256 mismatch')
    return raw


def write_report(output, report):
    directory = Path(output) / 'article_reports'
    atomic_write(directory / 'latest.json', json_text(report) + '\n')
    lines = ['# Article extraction candidates', '', '**Not verified or approved.**', '',
             '```json', json_text(report['status_counts']), '```', '']
    for warning in report['warnings']:
        lines.append('- ' + warning)
    versions = {v['id']: v for v in report['versions']}
    for source in report['sources']:
        lines.extend(['', f'## Source {source["id"]}: {markdown_text(source["host"] or "unknown")}',
                      f'- URL: {markdown_text(source["url"])}',
                      f'- Fetch: {source["latest_successful_fetch_id"]}; extraction: {source["extraction_status"]}',
                      f'- Current retrieval status: {source["source_status"]}'])
        record = source['extraction']
        if record and record['error']:
            lines.append('- Error: ' + markdown_text(record['error']))
        if not record or not record['article_id']:
            continue
        result = versions[record['article_id']]['result']
        lines.extend(['- Article ID: ' + record['article_id'],
                      '- Title: ' + markdown_text((result['title'] or {}).get('value', 'unknown')),
                      '- Warnings: ' + ', '.join(result['warnings']),
                      '- Publication candidates: ' + markdown_text(json_text(result['metadata']['published_candidates'])), ''])
        for part in result['paragraphs']:
            lines.extend([f'**{part["id"]}**', '', markdown_text(part['text']), ''])
    atomic_write(directory / 'latest.md', '\n'.join(lines) + '\n')


def extract_sources(output, max_fetches=50, retry_errors=False):
    output = Path(output)
    path = output / 'sources.sqlite'
    if not path.is_file():
        raise ValueError('No source database; collect sources first')
    with closing(open_source_store(path)) as db:
        backup = migrate_articles(db, path)
        rows = eligible_fetches(db, retry_errors)
        processed = 0
        for fetch in rows[:max_fetches]:
            # Invalid headers/DB corruption is a storage error, not an extraction error.
            headers = json.loads(fetch['headers_json'])
            content_type = headers.get('content-type', 'text/html')
            try:
                raw = read_raw(output, fetch['payload_sha256'])
                result = extract_article(raw, content_type, source_url=fetch['final_url'])
            except (OSError, ValueError, RecursionError) as exc:
                save_extraction(db, fetch, content_type, error=f'{type(exc).__name__}: {exc}')
            else:
                save_extraction(db, fetch, content_type, result=result)
            processed += 1
        report = article_report(db)
        report.update(processed_this_run=processed, eligible_remaining=max(0, len(rows) - processed),
                      migration_backup=backup)
        write_report(output, report)
        return {k: report[k] for k in ('status_counts', 'processed_this_run', 'eligible_remaining', 'migration_backup')}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['extract', 'status'])
    parser.add_argument('--output', type=Path, default=ROOT / 'runs/trending_daily')
    parser.add_argument('--max-fetches', type=int, default=50, help='1..1000 successful fetch records per run')
    parser.add_argument('--retry-errors', action='store_true', help='Retry extraction errors, retaining history')
    args = parser.parse_args(argv)
    if args.command == 'status' and (args.retry_errors or args.max_fetches != 50):
        parser.error('status does not extract or retry')
    try:
        if not 1 <= args.max_fetches <= 1000:
            raise ValueError('--max-fetches must be in [1, 1000]')
        with run_lock(args.output):
            if args.command == 'extract':
                result = extract_sources(args.output, args.max_fetches, args.retry_errors)
            else:
                path = args.output / 'sources.sqlite'
                if not path.is_file():
                    raise ValueError('No source database')
                with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                    db.row_factory = sqlite3.Row
                    if db.execute('PRAGMA user_version').fetchone()[0] != 2:
                        raise ValueError('Run extract to initialize article schema first')
                    db.execute('BEGIN')
                    report = article_report(db)
                write_report(args.output, report)
                result = {k: report[k] for k in ('status_counts', 'pending_fetches')}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f'ERROR: {exc}')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
