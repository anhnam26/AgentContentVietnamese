"""Collect source HTML from a daily Trends JSON and/or a supplemental URL JSON list."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

from collect_trends import markdown_text
from trend_source_http import DEFAULTS, SourceClient, SourceError
from trend_source_store import (DomainGate, import_sources, open_source_store,
                                save_source_fetch, source_report)
from trending_store import atomic_write, run_lock

ROOT = Path(__file__).resolve().parents[1]


def load_config(path):
    values = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(values, dict) or set(values) - set(DEFAULTS):
        raise ValueError('Config must be an object with supported keys only')
    config = DEFAULTS | values
    if not isinstance(config['output'], str) or not config['output'].strip():
        raise ValueError('output must be a nonempty path')
    maxima = {'timeout_seconds': 300, 'max_response_bytes': 10000000, 'max_robots_bytes': 1000000,
              'attempts': 5, 'retry_base_seconds': 60, 'max_retry_wait_seconds': 3600,
              'domain_delay_seconds': 120, 'max_redirects': 10, 'max_urls': 1000,
              'robots_cache_seconds': 86400}
    for key, maximum in maxima.items():
        minimum = 2 if key == 'domain_delay_seconds' else 1
        if type(config[key]) is not int or not minimum <= config[key] <= maximum:
            raise ValueError(f'{key} must be an integer in [{minimum}, {maximum}]')
    return config


def read_input(path):
    with Path(path).open('rb') as stream:
        raw = stream.read(10000001)
    if len(raw) > 10000000:
        raise ValueError('Input JSON exceeds 10 MB')
    return json.loads(raw.decode('utf-8-sig')), hashlib.sha256(raw).hexdigest()


def input_entries(report=None, urls=None):
    entries = []
    if report is not None:
        data, digest = read_input(report)
        if not isinstance(data, dict) or data.get('schema_version') != 1 or not isinstance(data.get('trends'), list):
            raise ValueError('Expected a schema_version=1 daily Trends report')
        for trend in data['trends']:
            if not isinstance(trend, dict) or not isinstance(trend.get('related_news'), list):
                raise ValueError('Invalid trend/related_news in report')
            for news in trend['related_news']:
                if not isinstance(news, dict) or not isinstance(news.get('url'), str):
                    raise ValueError('Every related_news entry must contain a URL string')
                context = {'kind': 'trends_rss', 'query': trend.get('query'),
                           'title': news.get('title'), 'source': news.get('source'),
                           'geo': data.get('geo'), 'report_generated_at': data.get('generated_at'),
                           'window_end_inclusive': data.get('window_end_inclusive'),
                           'metadata_verified': False}
                entries.append({'url': news['url'], 'input_sha256': digest, 'context': context})
    if urls is not None:
        data, digest = read_input(urls)
        if not isinstance(data, list) or any(not isinstance(url, str) for url in data):
            raise ValueError('Supplemental URLs must be a JSON list of strings')
        entries.extend({'url': url, 'input_sha256': digest,
                        'context': {'kind': 'user_url', 'metadata_verified': False}} for url in data)
    if len(entries) > 10000:
        raise ValueError('At most 10000 URL references per import')
    return entries


def report_markdown(report):
    lines = ['# Trạng thái nguồn Google Trends', '',
             '**HTML chưa được trích xuất/kiểm chứng. Chưa có quyết định duyệt hay xuất bản.**', '',
             f'Tổng URL: {report["total_urls"]}. Trạng thái: `{json.dumps(report["status_counts"])}`', '',
             '| ID | URL | Trạng thái | Ghi chú |', '|---|---|---|---|']
    for source in report['sources']:
        lines.append(f'| {source["id"]} | {markdown_text(source["url"])} | '
                     f'{source["status"]} | {markdown_text(source["error"] or "")} |')
    lines.extend(['', 'Ngày tải không phải ngày đăng bài. URL pending chưa được xử lý do giới hạn lượt.'])
    return '\n'.join(lines) + '\n'


def write_report(output, report):
    base = Path(output) / 'source_reports' / 'latest'
    atomic_write(base.with_suffix('.md'), report_markdown(report))
    atomic_write(base.with_suffix('.json'), json.dumps(report, ensure_ascii=False, indent=2,
                                                     allow_nan=False) + '\n')


def collect_sources(config, output, entries=None, retry_failed=False, refetch=False, client=None):
    with closing(open_source_store(Path(output) / 'sources.sqlite')) as db:
        ids = import_sources(db, entries) if entries is not None else None
        rows = db.execute('SELECT * FROM source_urls ORDER BY id').fetchall()
        selected = [r for r in rows if ids is None or r['id'] in ids]
        gate = DomainGate(db, config)
        client = client or SourceClient(config, gate=gate, postpone=gate.postpone)
        eligible = [r for r in selected if r['status'] == 'pending' or
                    (r['host'] is not None and ((refetch and r['status'] == 'html_fetched') or
                     (retry_failed and r['status'] not in ('pending', 'html_fetched', 'unsafe_url'))))]
        processed = 0
        for row in eligible[:config['max_urls']]:
            start = len(client.trace)
            try:
                response = client.fetch(row['url'])
            except SourceError as exc:
                save_source_fetch(db, output, row['id'], error=exc, trace=client.trace[start:])
            else:
                # Storage failure aborts rather than pretending the network fetch failed.
                save_source_fetch(db, output, row['id'], response=response, trace=client.trace[start:])
            processed += 1
        report = source_report(db, ids)
        report.update({'processed_this_run': processed, 'eligible_remaining': max(0, len(eligible) - processed)})
        write_report(output, report)
        return {k: report[k] for k in ('total_urls', 'status_counts', 'processed_this_run', 'eligible_remaining')}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['collect', 'status'])
    parser.add_argument('--config', type=Path, default=ROOT / 'configs/trend_sources.json')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--report', type=Path, help='Daily Trends JSON to import and process')
    parser.add_argument('--urls', type=Path, help='Additional JSON list of URL strings')
    parser.add_argument('--max-urls', type=int, help='Override bounded URLs per run (1..1000)')
    parser.add_argument('--retry-failed', action='store_true', help='Explicitly retry failed URLs')
    parser.add_argument('--refetch', action='store_true', help='Explicitly refetch successful URLs, keeping history')
    args = parser.parse_args(argv)
    if args.command == 'status' and (args.report or args.urls or args.max_urls is not None or args.retry_failed or args.refetch):
        parser.error('status does not import or collect URLs')
    try:
        config = load_config(args.config)
        if args.max_urls is not None:
            if not 1 <= args.max_urls <= 1000:
                raise ValueError('--max-urls must be in [1, 1000]')
            config['max_urls'] = args.max_urls
        output = args.output or ROOT / config['output']
        entries = input_entries(args.report, args.urls) if args.report or args.urls else None
        with run_lock(output):
            if args.command == 'collect':
                result = collect_sources(config, output, entries, args.retry_failed, args.refetch)
            else:
                path = Path(output) / 'sources.sqlite'
                if not path.is_file():
                    raise ValueError('No source database; run collect first')
                with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                    db.row_factory = sqlite3.Row
                    if db.execute('PRAGMA user_version').fetchone()[0] not in (1, 2):
                        raise ValueError('Unsupported source database version')
                    db.execute('BEGIN')
                    report = source_report(db)
                write_report(output, report)
                result = {k: report[k] for k in ('total_urls', 'status_counts')}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        print(f'ERROR: {exc}')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())