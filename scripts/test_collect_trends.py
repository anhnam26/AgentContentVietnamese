from contextlib import closing
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from collect_trends import (FetchError, collect, fetch_feed, load_config, parse_feed,
                            retry_delay, traffic_value, web_url)
from trending_store import atomic_write, open_store, run_lock, save_fetch, utc_text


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
        for value in ('javascript:x', 'file:///tmp/a', 'https://a:b@example.com', 'http://[bad'):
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


if __name__ == '__main__':
    unittest.main()