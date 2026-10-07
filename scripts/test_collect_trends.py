from contextlib import closing
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from collect_trends import (FetchError, collect, export_daily, fetch_feed, load_config, main,
                            parse_feed, report_window, retry_delay,
                            traffic_value, web_url)
from trending_store import (atomic_write, build_report, open_store, run_lock,
                            save_fetch, utc_text)


def feed(title='Tin mới', traffic='2,000+', date='Tue, 6 Oct 2026 22:10:00 -0700'):
    return f'''<rss xmlns:ht="https://trends.google.com/trending/rss"><channel><item>
        <title>{title}</title><ht:approx_traffic>{traffic}</ht:approx_traffic>
        <pubDate>{date}</pubDate><ht:news_item>
        <ht:news_item_title>Bản tin</ht:news_item_title>
        <ht:news_item_url>https://example.com/news</ht:news_item_url>
        <ht:news_item_source>Báo thử nghiệm</ht:news_item_source>
        </ht:news_item></item></channel></rss>'''.encode('utf-8')


class TrendsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='trends-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = load_config(Path(__file__).resolve().parents[1] / 'configs/trending_daily.json')
        self.now = datetime(2026, 10, 7, 6, tzinfo=timezone.utc)

    def test_rss_metadata_and_timezone(self):
        items, warnings = parse_feed(feed())
        self.assertEqual(warnings, [])
        item = items[0]
        self.assertEqual(item['normalized_query'], 'tin mới')
        self.assertEqual(item['approx_traffic_value'], 2000)
        self.assertEqual(item['approx_traffic_raw'], '2,000+')
        self.assertEqual(item['feed_published_at'], '2026-10-07T05:10:00.000000+00:00')
        self.assertEqual(item['news'][0]['snippet'], '')
        self.assertIsNone(item['news'][0]['published_at'])

    def test_missing_optional_fields_allowed(self):
        items, warnings = parse_feed(b'<rss><channel><item><title>A</title></item></channel></rss>')
        self.assertEqual(warnings, [])
        self.assertIsNone(items[0]['approx_traffic_value'])
        self.assertIsNone(items[0]['feed_published_at'])
        self.assertEqual(items[0]['news'], [])

    def test_dates_without_timezone_or_invalid_flagged(self):
        for date in ('not a date', 'Tue, 6 Oct 2026 22:10:00'):
            items, warnings = parse_feed(feed(date=date))
            self.assertIsNone(items[0]['feed_published_at'])
            self.assertTrue(warnings)

    def test_empty_valid_feed_and_invalid_documents(self):
        self.assertEqual(parse_feed(b'<rss><channel/></rss>'), ([], []))
        for payload in (b'<html/>', b'<rss/>', b'bad xml',
                        b'<!DOCTYPE rss [<!ENTITY x "bad">]><rss><channel/></rss>',
                        b'<rss><channel><item/></channel></rss>',
                        '<rss><channel/></rss>'.encode('utf-16')):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                parse_feed(payload)

    def test_unicode_duplicates_and_invalid_news_url(self):
        payload = ('<rss xmlns:ht="https://trends.google.com/trending/rss"><channel>'
                   '<item><title>  TIN mới </title><ht:news_item>'
                   '<ht:news_item_url>javascript:bad</ht:news_item_url>'
                   '</ht:news_item></item><item><title>tin mới</title></item>'
                   '<item/><item><title>B</title></item></channel></rss>').encode('utf-8')
        items, warnings = parse_feed(payload)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]['query'], 'TIN mới')
        self.assertEqual(len(warnings), 3)

    def test_traffic_formats_are_conservative(self):
        for raw, value in [('500+', 500), ('2,000+', 2000), ('1.5K+', 1500),
                           ('2M+', 2000000), ('10K', 10000), ('', None),
                           ('2 nghìn+', None), ('-5', None), ('1,5', None)]:
            self.assertEqual(traffic_value(raw), value)

    def test_url_validation(self):
        self.assertEqual(web_url('https://example.com/a'), 'https://example.com/a')
        for value in ('javascript:x', 'file:///tmp/a', 'https://a:b@example.com', 'http://[bad',
                      'https://example.com/a b', 'https://example.com/\nbad',
                      'https://example.com:99999/a', 'https://example.com/\\bad'):
            self.assertIsNone(web_url(value))

    def test_config_validation(self):
        for key, value in [('geo', 'vn'), ('attempts', 0), ('attempts', True),
                           ('timeout_seconds', 1.5), ('cutoff_local', '25:00'),
                           ('unknown', 1), ('output', '')]:
            path = self.root / 'config.json'
            path.write_text(json.dumps({key: value}), encoding='utf-8')
            with self.subTest(key=key), self.assertRaises(ValueError):
                load_config(path)

    def test_successful_fetch_and_byte_limit(self):
        with patch('collect_trends.urlopen', return_value=BytesIO(feed())) as opener:
            data, attempts = fetch_feed('https://example.com/rss', self.config)
        self.assertEqual(data, feed())
        self.assertEqual(attempts, 1)
        self.assertEqual(opener.call_args.kwargs['timeout'], 25)
        with patch('collect_trends.urlopen', return_value=BytesIO(b'x' * 11)):
            with self.assertRaises(FetchError) as caught:
                fetch_feed('https://example.com/rss', self.config | {'max_response_bytes': 10})
        self.assertEqual(caught.exception.attempts, 1)

    def test_network_retry_then_success(self):
        with patch('collect_trends.urlopen', side_effect=[URLError('offline'), BytesIO(feed())]), \
                patch('collect_trends.time.sleep') as sleep:
            _, attempts = fetch_feed('https://example.com/rss', self.config)
        self.assertEqual(attempts, 2)
        sleep.assert_called_once_with(2)

    def test_retry_after_honored(self):
        error = HTTPError('https://example.com', 429, 'limited', {'Retry-After': '12'}, None)
        with patch('collect_trends.urlopen', side_effect=[error, BytesIO(feed())]), \
                patch('collect_trends.time.sleep') as sleep:
            fetch_feed('https://example.com/rss', self.config)
        sleep.assert_called_once_with(12)
        self.assertEqual(retry_delay('Wed, 07 Oct 2026 06:01:00 GMT', self.now), 60)
        self.assertIsNone(retry_delay('bad', self.now))

    def test_long_retry_after_aborts_without_early_retry(self):
        error = HTTPError('https://example.com', 429, 'limited', {'Retry-After': '999'}, None)
        with patch('collect_trends.urlopen', side_effect=error) as opener, \
                patch('collect_trends.time.sleep') as sleep:
            with self.assertRaises(FetchError):
                fetch_feed('https://example.com/rss', self.config)
        self.assertEqual(opener.call_count, 1)
        sleep.assert_not_called()

    def test_permanent_error_and_exhausted_retries(self):
        error = HTTPError('https://example.com', 404, 'not found', {}, None)
        with patch('collect_trends.urlopen', side_effect=error) as opener:
            with self.assertRaises(FetchError):
                fetch_feed('https://example.com/rss', self.config)
        self.assertEqual(opener.call_count, 1)
        with patch('collect_trends.urlopen', side_effect=URLError('offline')), \
                patch('collect_trends.time.sleep') as sleep:
            with self.assertRaises(FetchError) as caught:
                fetch_feed('https://example.com/rss', self.config)
        self.assertEqual(caught.exception.attempts, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 4])

    def test_store_replay_and_separate_polls(self):
        items, _ = parse_feed(feed())
        with closing(open_store(self.root / 'db.sqlite')) as db:
            result = save_fetch(db, 'VN', self.now, 'rss', items, 'hash')
            self.assertTrue(result['inserted'])
            self.assertFalse(save_fetch(db, 'VN', self.now, 'rss', items, 'hash')['inserted'])
            save_fetch(db, 'VN', self.now + timedelta(minutes=30), 'rss', items, 'hash')
            self.assertEqual(db.execute('SELECT count(*) FROM trends').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM observations').fetchone()[0], 2)
            row = db.execute('SELECT * FROM trends').fetchone()
            self.assertEqual(row['first_seen'], utc_text(self.now))
            self.assertEqual(row['last_seen'], utc_text(self.now + timedelta(minutes=30)))

    def test_transaction_rolls_back_invalid_duplicate_observations(self):
        items, _ = parse_feed(feed())
        with closing(open_store(self.root / 'db.sqlite')) as db:
            import sqlite3
            with self.assertRaises(sqlite3.IntegrityError):
                save_fetch(db, 'VN', self.now, 'rss', items * 2, 'hash')
            self.assertEqual(db.execute('SELECT count(*) FROM fetches').fetchone()[0], 0)

    def test_failed_collect_preserves_existing_observations(self):
        with patch('collect_trends.fetch_feed', return_value=(feed(), 1)):
            collect(self.config, self.root)
        with patch('collect_trends.fetch_feed', side_effect=FetchError('offline', 3)):
            with self.assertRaises(FetchError):
                collect(self.config, self.root)
        with closing(open_store(self.root / 'trends.sqlite')) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM observations').fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT attempts FROM fetches WHERE status='error'").fetchone()[0], 3)

    def test_malformed_collect_saved_as_error_and_raw_retained(self):
        with patch('collect_trends.fetch_feed', return_value=(b'<html/>', 1)):
            with self.assertRaises(ValueError):
                collect(self.config, self.root)
        self.assertEqual(len(list((self.root / 'raw').glob('*.xml'))), 1)
        with closing(open_store(self.root / 'trends.sqlite')) as db:
            self.assertEqual(db.execute('SELECT status FROM fetches').fetchone()[0], 'error')

    def test_empty_collect_is_success_not_error(self):
        with patch('collect_trends.fetch_feed', return_value=(b'<rss><channel/></rss>', 1)):
            result = collect(self.config, self.root)
        self.assertEqual(result['items'], 0)
        self.assertEqual(result['status'], 'ok')

    def test_atomic_write_and_lock_release(self):
        path = self.root / 'a' / 'result.json'
        atomic_write(path, 'Tiếng Việt')
        self.assertEqual(path.read_text(encoding='utf-8'), 'Tiếng Việt')
        atomic_write(path, b'new')
        self.assertEqual(path.read_bytes(), b'new')
        self.assertEqual(list(path.parent.glob('*.tmp')), [])
        with run_lock(self.root):
            with self.assertRaises(RuntimeError):
                with run_lock(self.root):
                    pass
        with run_lock(self.root):
            pass

    def test_vietnam_window_crosses_utc_day(self):
        start, end = report_window('2026-10-07', '18:00')
        self.assertEqual(utc_text(end), '2026-10-07T11:00:00.000000+00:00')
        self.assertEqual(end - start, timedelta(hours=24))
        _, midnight = report_window('2026-10-07', '00:00')
        self.assertEqual(utc_text(midnight), '2026-10-06T17:00:00.000000+00:00')

    def test_report_boundaries_and_no_additive_traffic(self):
        start, end = report_window('2026-10-07', '18:00')
        items, _ = parse_feed(feed())
        with closing(open_store(self.root / 'db.sqlite')) as db:
            for stamp in (start, end - timedelta(minutes=30), end, end + timedelta(minutes=30)):
                save_fetch(db, 'VN', stamp, 'rss', items, utc_text(stamp))
            report = build_report(db, 'VN', start, end, end + timedelta(hours=2))
        self.assertFalse(report['provisional'])
        self.assertFalse(report['stale'])
        self.assertEqual(report['successful_fetches'], 2)
        trend = report['trends'][0]
        self.assertEqual(trend['observation_count'], 2)
        self.assertEqual(trend['max_observed_traffic_estimate'], 2000)
        self.assertEqual(trend['first_seen'], utc_text(start))
        self.assertEqual(trend['last_seen'], utc_text(end))  # Excludes future observations.
        self.assertEqual(len(trend['versions']), 1)
        self.assertEqual(len(trend['related_news']), 1)

    def test_changed_items_retain_versions_and_related_news(self):
        start, end = report_window('2026-10-07', '18:00')
        items, _ = parse_feed(feed(traffic='500+'))
        updated, _ = parse_feed(feed(traffic='2K+').replace(b'/news', b'/updated'))
        with closing(open_store(self.root / 'db.sqlite')) as db:
            save_fetch(db, 'VN', end - timedelta(minutes=30), 'rss', items, 'a')
            save_fetch(db, 'VN', end, 'rss', updated, 'b')
            report = build_report(db, 'VN', start, end, end)
        trend = report['trends'][0]
        self.assertEqual(trend['latest_item']['approx_traffic_raw'], '2K+')
        self.assertEqual(trend['max_observed_traffic_estimate'], 2000)
        self.assertEqual(len(trend['versions']), 2)
        self.assertEqual(len(trend['related_news']), 2)

    def test_stale_failed_poll_and_country_isolation(self):
        start, end = report_window('2026-10-07', '18:00')
        items, _ = parse_feed(feed())
        with closing(open_store(self.root / 'db.sqlite')) as db:
            save_fetch(db, 'VN', end - timedelta(hours=2), 'rss', items, 'a')
            save_fetch(db, 'VN', end, 'rss', error='offline')
            save_fetch(db, 'US', end, 'rss', items, 'b')
            report = build_report(db, 'VN', start, end, end)
        self.assertTrue(report['stale'])
        self.assertEqual(report['failed_fetches'], 1)
        self.assertEqual(report['successful_fetches'], 1)
        self.assertEqual(report['minutes_since_success_at_as_of'], 120)
        self.assertTrue(report['collection_gaps'])

    def test_early_export_is_provisional_and_ignores_future(self):
        start, end = report_window('2026-10-07', '18:00')
        items, _ = parse_feed(feed())
        now = end - timedelta(hours=2)
        with closing(open_store(self.root / 'db.sqlite')) as db:
            save_fetch(db, 'VN', now, 'rss', items, 'a')
            save_fetch(db, 'VN', end, 'rss', items, 'b')
            report = build_report(db, 'VN', start, end, now)
        self.assertTrue(report['provisional'])
        self.assertEqual(report['as_of'], utc_text(now))
        self.assertEqual(report['successful_fetches'], 1)

    def test_old_observations_not_carried_into_empty_window(self):
        start, end = report_window('2026-10-07', '18:00')
        items, _ = parse_feed(feed())
        with closing(open_store(self.root / 'db.sqlite')) as db:
            save_fetch(db, 'VN', start - timedelta(hours=1), 'rss', items, 'a')
            report = build_report(db, 'VN', start, end, end)
        self.assertEqual(report['trends'], [])
        self.assertTrue(report['stale'])
        self.assertEqual(report['successful_fetches'], 0)

    def test_recent_empty_feed_is_fresh_but_has_no_topics(self):
        start, end = report_window('2026-10-07', '18:00')
        with closing(open_store(self.root / 'db.sqlite')) as db:
            save_fetch(db, 'VN', end, 'rss', [], 'empty')
            report = build_report(db, 'VN', start, end, end)
        self.assertEqual(report['trends'], [])
        self.assertFalse(report['stale'])

    def test_export_json_markdown_replay_and_escaping(self):
        _, end = report_window('2026-10-07', '18:00')
        items, _ = parse_feed(feed(title='&lt;script&gt;[bad](url)'))
        with closing(open_store(self.root / 'trends.sqlite')) as db:
            save_fetch(db, 'VN', end, 'rss', items, 'a')
        result = export_daily(self.config, self.root, '2026-10-07', end)
        export_daily(self.config, self.root, '2026-10-07', end)
        report = json.loads(Path(result['json']).read_text(encoding='utf-8'))
        markdown = Path(result['markdown']).read_text(encoding='utf-8')
        self.assertIn('&lt;script&gt;', markdown)
        self.assertNotIn('<script>', markdown)
        self.assertIn(r'\[bad\]\(url\)', markdown)
        self.assertEqual(len(report['trends']), 1)
        self.assertEqual(len(list((self.root / 'daily').glob('*.json'))), 1)
        self.assertEqual(list((self.root / 'daily').glob('*.tmp')), [])
        self.assertIn('2026-10-07T18:00:00+07:00', markdown)

    def test_export_rejects_invalid_date_future_and_missing_store(self):
        for day in ('not a date', '2026-02-30', '2026-10-10'):
            with self.assertRaises(ValueError):
                export_daily(self.config, self.root, day, self.now)
        with self.assertRaisesRegex(ValueError, 'No trends database'):
            export_daily(self.config, self.root, '2026-10-07', self.now)
        self.assertFalse((self.root / 'trends.sqlite').exists())

    def test_cli_collect_export_and_failure_exit_codes(self):
        with patch('collect_trends.fetch_feed', return_value=(feed(), 1)), \
                patch('builtins.print'):
            self.assertEqual(main(['--output', str(self.root), 'collect']), 0)
            self.assertEqual(main(['--output', str(self.root), 'export']), 0)
        with patch('collect_trends.fetch_feed', side_effect=FetchError('offline', 3)), \
                patch('builtins.print'):
            self.assertEqual(main(['--output', str(self.root), 'collect']), 2)

    def test_database_version_rejected(self):
        import sqlite3
        path = self.root / 'db.sqlite'
        with closing(sqlite3.connect(path)) as db:
            db.execute('PRAGMA user_version=99')
        with self.assertRaisesRegex(RuntimeError, 'version'):
            open_store(path)


if __name__ == '__main__':
    unittest.main()