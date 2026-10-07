from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from trend_article_extract import date_candidate, extract_article


def html(body=None, head='', title='Tin thử nghiệm'):
    if body is None:
        body = '<article>' + ''.join(f'<p>Đoạn {i} có dữ liệu nguồn được giữ nguyên. ' +
                                    'Thông tin này chỉ phục vụ kiểm thử. ' * 5 + '</p>' for i in range(3)) + '</article>'
    return f'<html lang="vi"><head><meta charset="utf-8"><title>{title}</title>{head}</head><body>{body}</body></html>'.encode()


class ExtractTests(unittest.TestCase):
    def test_explicit_article_and_stable_hashes(self):
        result = extract_article(html())
        self.assertEqual(result['status'], 'article_candidate')
        self.assertEqual(len(result['paragraphs']), 3)
        self.assertEqual(result, extract_article(html()))
        self.assertEqual(result['metadata']['language_candidates'][0]['value'], 'vi')
        self.assertEqual(len(result['text_sha256']), 64)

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


if __name__ == '__main__':
    unittest.main()