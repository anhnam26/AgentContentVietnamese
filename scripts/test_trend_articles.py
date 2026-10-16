from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from trend_article_extract import date_candidate, extract_article
from extract_trend_article import extract_sources, main, read_raw
from trend_article_store import article_report, migrate_articles
from trend_source_store import import_sources, open_source_store, save_source_fetch
from trend_source_http import Response
import sqlite3
import hashlib


def html(body=None, head='', title='Tin thử nghiệm'):
    if body is None:
        body = '<article>' + ''.join(f'<p>Đoạn {i} có dữ liệu nguồn được giữ nguyên. ' +
                                    'Thông tin này chỉ phục vụ kiểm thử. ' * 5 + '</p>' for i in range(3)) + '</article>'
    return f'<html lang="vi"><head><meta charset="utf-8"><title>{title}</title>{head}</head><body>{body}</body></html>'.encode()


class ExtractTests(unittest.TestCase):
    def test_bongdaplus_adapter_is_host_scoped_and_conservative(self):
        body = '<div id="postContent" class="content">' + ''.join(
            '<p>' + 'Original fixture article text for conservative extraction. ' * 5 + '</p>'
            for _ in range(3)) + '<div class="related"><p>RELATED</p></div></div>'
        raw = html(body)
        self.assertEqual(extract_article(raw)['status'], 'poor_extraction')
        for url in ('https://example.org/a', 'https://bongdaplus.vn.evil.test/a'):
            self.assertEqual(extract_article(raw, source_url=url)['status'], 'poor_extraction')
        result = extract_article(raw, source_url='https://bongdaplus.vn/a')
        self.assertEqual(result['status'], 'article_candidate')
        self.assertEqual(len(result['paragraphs']), 3)
        self.assertNotIn('RELATED', result['text'])
        self.assertIn('bongdaplus_postcontent_v1', result['warnings'])
        self.assertEqual(extract_article(html('<div id="postContent" class="content"><p>short</p></div>'),
                                        source_url='https://bongdaplus.vn/a')['status'], 'poor_extraction')
        self.assertEqual(extract_article(html(body + '<div class="paywall">Restricted</div>'),
                                        source_url='https://bongdaplus.vn/a')['status'], 'blocked_content')

    def test_explicit_article_and_stable_hashes(self):
        result = extract_article(html())
        self.assertEqual(result['status'], 'article_candidate')
        self.assertEqual(len(result['paragraphs']), 3)
        self.assertEqual(result, extract_article(html()))
        self.assertEqual(result['metadata']['language_candidates'][0]['value'], 'vi')
        self.assertEqual(len(result['text_sha256']), 64)
        self.assertEqual(result['text_sha256'], hashlib.sha256(result['text'].encode()).hexdigest())

    def test_main_body_preferred_over_outer_article(self):
        body = html().decode().split('<article>')[1].split('</article>')[0]
        result = extract_article(html('<article><p>Không lấy</p><div itemprop="articleBody">' + body + '</div></article>'))
        self.assertNotIn('Không lấy', result['text'])
        self.assertIn('/div[', result['body_selector'])

    def test_noise_hidden_and_inline_spacing(self):
        result = extract_article(html('<article><p>Xin <b>chào</b><br>Việt Nam &amp; thế giới.</p>'
            '<div class="box-related-content"><p>RELATED</p></div><p hidden>SECRET</p>'
            '<p style="display: none">HIDDEN</p><figure><p>CAPTION</p></figure>'
            '<script>ATTACK</script><form><p>LOGIN</p></form></article>'))
        self.assertEqual(result['text'], 'Xin chào Việt Nam & thế giới.')

    def test_no_pagewide_fallback(self):
        result = extract_article(html('<main><p>' + 'news ' * 500 + '</p></main>'))
        self.assertEqual(result['status'], 'poor_extraction')
        self.assertFalse(result['paragraphs'])

    def test_jsonld_body_not_used_and_paywall_blocks(self):
        head = '<script type="application/ld+json">' + json.dumps({
            '@type': 'NewsArticle', 'headline': 'Tin', 'articleBody': 'Do not extract',
            'isAccessibleForFree': False}) + '</script>'
        result = extract_article(html(head=head))
        self.assertEqual(result['status'], 'blocked_content')
        self.assertEqual(result['text'], '')

    def test_challenge_and_visible_wall(self):
        for raw in (html(title='Just a moment...'), html('<div class="paywall"><p>Subscribe</p></div>')):
            self.assertEqual(extract_article(raw)['status'], 'blocked_content')

    def test_hidden_login_popup_not_block_article(self):
        raw = html().replace(b'</body>', b'<div class="popup" hidden><div class="login-wall">login</div></div></body>')
        self.assertEqual(extract_article(raw)['status'], 'article_candidate')

    def test_dates_preserve_conflicts_and_missing_timezone(self):
        head = '<meta property="article:published_time" content="2026-10-07T08:00:00+07:00">'
        head += '<meta name="pubdate" content="2026-10-07T09:00:00">'
        result = extract_article(html(head=head))
        dates = result['metadata']['published_candidates']
        self.assertEqual(dates[0]['normalized_utc'], '2026-10-07T01:00:00+00:00')
        self.assertIsNone(dates[1]['normalized_utc'])
        self.assertIn('published_conflicting_candidates', result['warnings'])
        self.assertNotIn('published_at', result)

    def test_date_only_invalid_and_equivalent_dates(self):
        self.assertEqual(date_candidate('2026-10-07', 'test')['precision'], 'date')
        self.assertEqual(date_candidate('2026-99-07', 'test')['precision'], 'unknown')
        head = '<meta name="pubdate" content="2026-10-07T08:00:00+07:00">'
        head += '<meta property="article:published_time" content="2026-10-07T01:00:00Z">'
        self.assertNotIn('published_conflicting_candidates', extract_article(html(head=head))['warnings'])

    def test_jsonld_graph_metadata_and_invalid_json(self):
        head = '<script type="application/ld+json">{bad}</script>'
        head += '<script type="application/ld+json">' + json.dumps({'@graph': [{
            '@type': ['NewsArticle'], 'author': [{'name': 'Tác giả A'}],
            'datePublished': '2026-10-07', 'dateModified': '2026-10-07T01:00:00Z'}]}) + '</script>'
        result = extract_article(html(head=head))
        self.assertEqual(result['metadata']['author_candidates'][0]['value'], 'Tác giả A')
        self.assertIn('invalid_jsonld', result['warnings'])

    def test_h1_title_and_unicode_normalization(self):
        result = extract_article(html('<h1>Tiêu đề chính</h1><article><p>Vie\u0323\u0302t</p></article>'))
        self.assertEqual(result['title']['value'], 'Tiêu đề chính')
        self.assertEqual(result['text'], 'Việt')

    def test_encoding_fallback_requires_review(self):
        result = extract_article(html().replace(b'utf-8', b'unknown-codec'))
        self.assertEqual(result['status'], 'poor_extraction')
        self.assertIn('encoding_uncertain', result['warnings'])
        raw = b'<html><title>Caf\xe9</title><article><p>caf\xe9</p></article></html>'
        self.assertEqual(extract_article(raw, 'text/html; charset=windows-1252')['text'], 'café')

    def test_optional_p_end_and_nested_blocks_no_duplicates(self):
        result = extract_article(html('<article><p>one<p>two</article>'))
        self.assertEqual(result['text'], 'one\n\ntwo')
        result = extract_article(html('<article><blockquote><p>one</p><p>two</p></blockquote></article>'))
        self.assertEqual(result['text'], 'one\n\ntwo')

    def test_limits_and_script_only(self):
        with self.assertRaises(ValueError):
            extract_article(b'x' * 5000001)
        with self.assertRaises(ValueError):
            extract_article(b'<div>' * 201)
        result = extract_article(html('<div id="root"></div><script>bootstrap()</script>'))
        self.assertIn('javascript_or_nonarticle_page_possible', result['warnings'])

    def test_main_column_sidebar_name_not_hidden(self):
        raw = html().replace(b'<body>', b'<body class="detail-no-sidebar"><div class="sidebar-1">')
        raw = raw.replace(b'</body>', b'</div></body>')
        self.assertEqual(extract_article(raw)['status'], 'article_candidate')

    def test_fragmented_body_and_linked_teasers(self):
        raw = html('<div class="post-detail-body">' + ''.join(
            '<div class="ql-editor text-content"><p>' + 'Nội dung. ' * 30 + '</p></div>' for _ in range(3)) +
            '<p><a href="/other">Tin liên quan khác</a></p></div>')
        result = extract_article(raw)
        self.assertEqual(len(result['paragraphs']), 3)
        self.assertNotIn('Tin liên quan', result['text'])

    def test_related_widgets_and_location_boundary(self):
        result = extract_article(html('<article><p><span class="location-stamp">TP HCM</span>Nội dung</p>'
            '<div data-type="boxnewsrelated"><li>RELATED</li></div>'
            '<div class="content-bv-lq"><p>OTHER EVENT</p></div></article>'))
        self.assertEqual(result['text'], 'TP HCM Nội dung')

    def test_table_rows_preserve_cell_relations_without_duplicates(self):
        result = extract_article(html('<article><table><tr><th>Sản phẩm</th><th>Giá</th></tr>'
            '<tr><td><p>A</p></td><td><p>100</p></td></tr></table></article>'))
        self.assertEqual(result['text'], 'Sản phẩm | Giá\n\nA | 100')
        self.assertEqual(len(result['paragraphs']), 2)
        self.assertIn('table_rows_preserved_requires_header_context', result['warnings'])

    def test_article_cards_and_ambiguous_bodies_not_usable(self):
        card = '<article><h2>Card</h2><p>' + 'teaser ' * 100 + '</p></article>'
        self.assertEqual(extract_article(html(card * 5))['paragraphs'], [])
        raw = html(html().decode().split('<body>')[1].split('</body>')[0].replace('<article>', '<div class="entry-body">').replace('</article>', '</div>') * 2)
        self.assertEqual(extract_article(raw)['status'], 'poor_extraction')


class ArticleStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='trend-articles-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / 'sources.sqlite'
        self.fetch()

    def fetch(self, raw=None, url='https://example.com/news'):
        with closing(open_source_store(self.path)) as db:
            ids = import_sources(db, [{'url': url, 'input_sha256': 'fixture', 'context': {'query': 'Tin'}}])
            return save_source_fetch(db, self.root, ids[0], Response(url, 200,
                {'content-type': 'text/html'}, html() if raw is None else raw))

    def test_backup_migration_integrity_history_and_compatibility(self):
        with closing(open_source_store(self.path)) as db:
            before = [tuple(r) for r in db.execute('SELECT * FROM source_fetches')]
            backup = migrate_articles(db, self.path)
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 2)
            self.assertEqual(before, [tuple(r) for r in db.execute('SELECT * FROM source_fetches')])
            self.assertIsNone(migrate_articles(db, self.path))
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 1)
            self.assertEqual(before, db.execute('SELECT * FROM source_fetches').fetchall())
        self.fetch(raw=html(title='Changed'))
        with closing(open_source_store(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT count(*) FROM source_fetches').fetchone()[0], 2)

    def test_backup_failure_leaves_v1(self):
        with closing(open_source_store(self.path)) as db:
            with patch('trend_article_store.sqlite3.connect', side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    migrate_articles(db, self.path)
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 1)

    def test_migration_rollback_on_schema_failure(self):
        with closing(open_source_store(self.path)) as db:
            db.execute('CREATE TABLE article_paragraphs (x TEXT)')
            with self.assertRaises(sqlite3.Error):
                migrate_articles(db, self.path)
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 1)
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='article_versions'").fetchone())

    def test_resume_limit_and_same_payload_multiple_fetches(self):
        self.fetch()
        self.assertEqual(extract_sources(self.root, 1)['eligible_remaining'], 1)
        self.assertEqual(extract_sources(self.root, 1)['processed_this_run'], 1)
        self.assertEqual(extract_sources(self.root)['processed_this_run'], 0)
        with closing(open_source_store(self.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM article_versions').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM article_extractions').fetchone()[0], 2)
            report = article_report(db)
            version = report['versions'][0]
            self.assertEqual(len(version['fetches']), 2)
            self.assertEqual(len(version['result']['paragraphs']), 3)
            for part in version['result']['paragraphs']:
                row = db.execute('SELECT text FROM article_paragraphs WHERE id=?', (part['id'],)).fetchone()
                self.assertEqual(row['text'], part['text'])

    def test_changed_payload_and_same_payload_other_source_distinct(self):
        self.fetch(html(title='New'))
        self.fetch(url='https://other.example/news')
        extract_sources(self.root)
        with closing(open_source_store(self.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM article_versions').fetchone()[0], 3)

    def test_corrupt_missing_raw_explicit_retry_history(self):
        raw_path = next((self.root / 'raw_sources').glob('*.html'))
        original = raw_path.read_bytes()
        raw_path.write_bytes(b'corrupt')
        result = extract_sources(self.root)
        self.assertEqual(result['status_counts'], {'extraction_error': 1})
        self.assertEqual(extract_sources(self.root)['processed_this_run'], 0)
        raw_path.unlink()
        self.assertEqual(extract_sources(self.root, retry_errors=True)['status_counts'], {'extraction_error': 1})
        raw_path.write_bytes(original)
        self.assertEqual(extract_sources(self.root, retry_errors=True)['status_counts'], {'article_candidate': 1})
        with closing(open_source_store(self.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM article_extractions').fetchone()[0], 3)

    def test_storage_failure_abort_and_resume(self):
        with patch('extract_trend_article.save_extraction', side_effect=sqlite3.OperationalError('disk full')):
            with self.assertRaises(sqlite3.Error):
                extract_sources(self.root)
        self.assertEqual(extract_sources(self.root)['processed_this_run'], 1)

    def test_no_implicit_rewrite_with_same_extractor_version(self):
        extract_sources(self.root)
        self.fetch()
        result = extract_article(html())
        result['text'] = 'changed without version'
        with patch('extract_trend_article.extract_article', return_value=result):
            with self.assertRaises(RuntimeError):
                extract_sources(self.root)
        self.assertEqual(extract_sources(self.root)['processed_this_run'], 1)

    def test_cli_status_v1_readonly_and_report(self):
        self.assertEqual(main(['status', '--output', str(self.root)]), 2)
        with closing(open_source_store(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 1)
        self.assertEqual(main(['extract', '--output', str(self.root)]), 0)
        self.assertEqual(main(['status', '--output', str(self.root)]), 0)
        self.assertTrue((self.root / 'article_reports/latest.md').exists())
        self.assertEqual(main(['extract', '--max-fetches', '0', '--output', str(self.root)]), 2)
        with self.assertRaises(SystemExit):
            main(['status', '--retry-errors'])

    def test_digest_path_validation(self):
        for digest in ('../secret', 'A' * 64, None):
            with self.subTest(digest=digest), self.assertRaises(ValueError):
                read_raw(self.root, digest)

    def test_source_status_command_supports_v2(self):
        from collect_trend_sources import main as source_main
        extract_sources(self.root)
        self.assertEqual(source_main(['status', '--output', str(self.root)]), 0)

    def test_cli_respects_shared_lock(self):
        from trending_store import run_lock
        with run_lock(self.root):
            self.assertEqual(main(['extract', '--output', str(self.root)]), 2)
        self.assertEqual(main(['extract', '--output', str(self.root)]), 0)

    def test_no_network_calls(self):
        with patch('socket.socket', side_effect=AssertionError('Network forbidden')), \
                patch('socket.getaddrinfo', side_effect=AssertionError('DNS forbidden')):
            self.assertEqual(extract_sources(self.root)['processed_this_run'], 1)

    def test_report_failure_preserves_committed_history(self):
        with patch('extract_trend_article.atomic_write', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                extract_sources(self.root)
        self.assertEqual(extract_sources(self.root)['processed_this_run'], 0)
        self.assertTrue((self.root / 'article_reports/latest.json').is_file())

    def test_content_type_is_part_of_version_key(self):
        with closing(open_source_store(self.path)) as db:
            url_id = db.execute('SELECT id FROM source_urls').fetchone()[0]
            save_source_fetch(db, self.root, url_id, Response('https://example.com/news', 200,
                              {'content-type': 'text/html; charset=utf-8'}, html()))
        extract_sources(self.root)
        with closing(open_source_store(self.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM article_versions').fetchone()[0], 2)


if __name__ == '__main__':
    unittest.main()
