from contextlib import closing
from io import BytesIO
import gzip
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch

from trend_source_http import (DEFAULTS, PinnedConnection, Response, SourceClient, SourceError,
                               canonical_url, parse_robots, public_address, request_once,
                               resolve_public, robots_allowed)
from collect_trend_sources import collect_sources, input_entries, load_config, main
from trend_source_store import DomainGate, import_sources, open_source_store, source_report


def response(url='https://example.com/a', code=200, body=b'<html>news</html>', **headers):
    return Response(url, code, {'content-type': 'text/html'} | headers, body)


class SourceHttpTests(unittest.TestCase):
    def client(self, **config):
        return SourceClient(DEFAULTS | config, gate=Mock(), postpone=Mock())

    def test_url_normalization_is_conservative(self):
        self.assertEqual(canonical_url('https://EXAMPLE.com:443/a?b=2#part'), 'https://example.com/a?b=2')
        self.assertEqual(canonical_url('https://example.com/tin-mới'), 'https://example.com/tin-m%E1%BB%9Bi')
        self.assertNotEqual(canonical_url('https://example.com/a?x=1'), canonical_url('https://example.com/a?x=2'))
        self.assertEqual(canonical_url('http://[2606:4700::1111]/'), 'http://[2606:4700::1111]/')

    def test_url_rejects_credentials_schemes_ports_controls(self):
        for url in ('file:///a', 'http://u:p@example.com', 'https://example.com:22/a',
                    'https://example.com/a b', 'https://example.com/\\x', 'http://[bad',
                    'https://example.com./', 'http://[fe80::1%25eth0]/', '', None,
                    'https://example.com:0/', 'https://example.com/a/../private',
                    'https://example.com/a/%2e%2e/private'):
            with self.subTest(url=url), self.assertRaises(SourceError):
                canonical_url(url)

    def test_public_ip_policy(self):
        for ip in ('127.0.0.1', '10.0.0.1', '169.254.169.254', '192.168.1.1',
                   '100.64.0.1', '0.0.0.0', '224.0.0.1', '::1', 'fc00::1',
                   'fe80::1', '::ffff:127.0.0.1', '2002:0808:0808::1', 'ff02::1'):
            self.assertFalse(public_address(ip), ip)
        self.assertTrue(public_address('8.8.8.8'))
        self.assertTrue(public_address('2606:4700::1111'))

    def test_mixed_dns_rejected_before_connection(self):
        addresses = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 443))
                     for ip in ('8.8.8.8', '127.0.0.1')]
        with patch('trend_source_http.socket.getaddrinfo', return_value=addresses), self.assertRaises(SourceError):
            resolve_public('example.com', 443)

    def test_pinned_ip_and_tls_hostname(self):
        address = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))
        sock, context = Mock(), Mock()
        sock.getpeername.return_value = ('8.8.8.8', 443)
        with patch('trend_source_http.socket.socket', return_value=sock), \
                patch('trend_source_http.ssl.create_default_context', return_value=context), \
                patch('trend_source_http.socket.getaddrinfo') as dns:
            conn = PinnedConnection('example.com', 443, 'https', [address], 25)
            conn.connect()
        sock.connect.assert_called_once_with(('8.8.8.8', 443))
        context.wrap_socket.assert_called_once_with(sock, server_hostname='example.com')
        dns.assert_not_called()

    def test_peer_mismatch_refused(self):
        sock = Mock()
        sock.getpeername.return_value = ('127.0.0.1', 443)
        with patch('trend_source_http.socket.socket', return_value=sock), self.assertRaises(SourceError):
            PinnedConnection('example.com', 443, 'https', [
                (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))], 25).connect()
        sock.close.assert_called_once()

    def test_connection_close_headers_keep_socket_until_body_read(self):
        conn = PinnedConnection('example.com', 80, 'http', [], 25)
        sock = Mock()
        sock.makefile.return_value = BytesIO(b'HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 5\r\n\r\nhello')
        conn.sock = sock
        conn.request('GET', '/a')
        result = conn.getresponse()
        self.assertTrue(result.will_close)
        self.assertIs(conn.sock, sock)
        sock.close.assert_not_called()
        sock.settimeout(10)
        self.assertEqual(result.read1(10), b'hello')
        result.close()
        conn.close()
        sock.close.assert_called_once()

    def test_robots_specific_agent_combines_groups_and_longest_rule(self):
        rules, delay = parse_robots(b'''User-agent: *
Disallow: /
User-agent: AgentContentVietnameseSources
Disallow: /private
Allow: /private/open
Crawl-delay: 5
User-agent: AgentContentVietnameseSources
Disallow: /*?secret=*$
''')
        self.assertEqual(delay, 5)
        self.assertTrue(robots_allowed(rules, 'https://example.com/a'))
        self.assertFalse(robots_allowed(rules, 'https://example.com/private/x'))
        self.assertTrue(robots_allowed(rules, 'https://example.com/private/open'))
        self.assertFalse(robots_allowed(rules, 'https://example.com/a?secret=1'))

    def test_robots_percent_encoding_and_allow_tie(self):
        rules, _ = parse_robots('User-agent: *\nDisallow: /tin-mới\nDisallow: /a\nAllow: /a'.encode())
        self.assertFalse(robots_allowed(rules, 'https://example.com/tin-m%E1%BB%9Bi'))
        self.assertTrue(robots_allowed(rules, 'https://example.com/%61'))

    def test_real_world_unrelated_agent_names_do_not_break_policy(self):
        rules, _ = parse_robots(b'''User-agent: *
Disallow: /private
User-agent: facebookexternalhit/1.1
Disallow: /
User-agent: Poseidon Research Crawler
Disallow: /
''')
        self.assertTrue(robots_allowed(rules, 'https://example.com/a'))
        self.assertFalse(robots_allowed(rules, 'https://example.com/private/a'))

    def test_ambiguous_robots_hoisted_to_unknown(self):
        for body in (b'<html>blocked</html>', b'bad line', b'\xff', b'Disallow: /',
                     b'User-agent: *\nCrawl-delay: nan', b'User-agent: *\nDisallow: all',
                     b'User-agent: *\nRequest-rate: 1/10', b'Error: Access denied'):
            with self.subTest(body=body), self.assertRaises(SourceError):
                parse_robots(body)

    def test_robots_denied_no_article_request(self):
        client = self.client()
        with patch('trend_source_http.request_once', return_value=response(body=b'User-agent: *\nDisallow: /')) as request:
            with self.assertRaises(SourceError) as error:
                client.fetch('https://example.com/a')
        self.assertEqual(error.exception.status, 'robots_denied')
        self.assertEqual(request.call_count, 1)

    def test_robots_http_unknown_no_article_request(self):
        client = self.client(attempts=1)
        with patch('trend_source_http.request_once', return_value=response(code=503)) as request:
            with self.assertRaises(SourceError) as error:
                client.fetch('https://example.com/a')
        self.assertEqual(error.exception.status, 'robots_unknown')
        self.assertEqual(request.call_count, 1)

    def test_absent_robots_cache_and_expiry(self):
        client = self.client()
        with patch('trend_source_http.request_once', side_effect=[response(code=404), response(), response(),
                                                                response(code=404), response()]) as request:
            client.fetch('https://example.com/a')
            client.fetch('https://example.com/b')
            self.assertEqual(request.call_count, 3)
            client.robots['https://example.com']['checked'] -= DEFAULTS['robots_cache_seconds'] + 1
            client.fetch('https://example.com/c')
            self.assertEqual(request.call_count, 5)
        self.assertTrue(any(e['purpose'] == 'robots_policy' for e in client.trace))

    def test_redirect_checks_target_robots(self):
        client = self.client()
        results = [response(code=404), response(code=302, location='https://other.com/b'),
                   response(body=b'User-agent: *\nDisallow: /b')]
        with patch('trend_source_http.request_once', side_effect=results) as request:
            with self.assertRaises(SourceError) as error:
                client.fetch('https://example.com/a')
        self.assertEqual(error.exception.status, 'robots_denied')
        self.assertEqual(request.call_args.args[0], 'https://other.com/robots.txt')

    def test_redirect_to_private_never_connects(self):
        client = self.client()
        with patch('trend_source_http.request_once', side_effect=[response(code=404),
                   response(code=302, location='http://127.0.0.1/a')]):
            with self.assertRaises(SourceError) as error:
                client.fetch('https://example.com/a')
        self.assertEqual(error.exception.status, 'unsafe_url')  # downgrade refused first
        with patch('trend_source_http.socket.getaddrinfo', return_value=[
                (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 80))]), \
                patch('trend_source_http.PinnedConnection') as connection, self.assertRaises(SourceError):
            request_once('http://127.0.0.1/', DEFAULTS, 10)
        connection.assert_not_called()

    def test_redirect_loop_and_limit(self):
        client = self.client(max_redirects=1)
        with patch('trend_source_http.request_once', side_effect=[response(code=404), response(code=302, location='/a')]):
            with self.assertRaises(SourceError) as error:
                client.fetch('https://example.com/a')
        self.assertEqual(error.exception.status, 'redirect_error')

    def test_malformed_redirect_remains_per_source_failure(self):
        client = self.client()
        with patch('trend_source_http.request_once', side_effect=[response(code=404),
                   response(code=302, location='http://[bad')]):
            with self.assertRaises(SourceError) as error:
                client.fetch('https://example.com/a')
        self.assertEqual(error.exception.status, 'redirect_error')

    def test_retry_after_and_budget(self):
        client = self.client()
        with patch('trend_source_http.request_once', side_effect=[response(code=429, **{'retry-after': '15'}), response()]):
            client.request('https://example.com/a', 100)
        client.postpone.assert_called_once_with('example.com', 15)
        self.assertEqual(len(client.trace), 2)
        with patch('trend_source_http.request_once', return_value=response(code=429, **{'retry-after': '3600'})) as request:
            with self.assertRaises(SourceError):
                client.request('https://example.com/a', 100)
        self.assertEqual(request.call_count, 1)
        client.postpone.assert_called_with('example.com', 3600)

    def test_network_retry_and_no_retry_on_security_error(self):
        client = self.client()
        with patch('trend_source_http.request_once', side_effect=[TimeoutError('slow'), response()]):
            self.assertEqual(client.request('https://example.com/a', 100).code, 200)
        with patch('trend_source_http.request_once', side_effect=SourceError('unsafe_url', 'private')) as request:
            with self.assertRaises(SourceError):
                client.request('https://example.com/a', 100)
        self.assertEqual(request.call_count, 1)

    def test_content_type_and_access_errors(self):
        for result, status in [(response(code=403), 'access_denied'),
                               (response(**{'content-type': 'application/pdf'}), 'unsupported_content'),
                               (response(body=b''), 'empty_response')]:
            client = self.client()
            with patch('trend_source_http.request_once', side_effect=[response(code=404), result]):
                with self.assertRaises(SourceError) as error:
                    client.fetch('https://example.com/a')
            self.assertEqual(error.exception.status, status)

    def test_rate_gate_and_cooldown(self):
        client = SourceClient(DEFAULTS)
        client.last['example.com'] = 10
        with patch('trend_source_http.time.monotonic', return_value=11), patch('trend_source_http.time.sleep') as sleep:
            client._gate('example.com', 2)
            sleep.assert_called_once_with(1)
            client._postpone('example.com', 3600)
            with self.assertRaises(SourceError):
                client._gate('example.com', 2)

    def test_body_limit_gzip_and_unknown_encoding(self):
        for body, headers, limit, status in [
                (b'abcdef', {}, 5, 'response_too_large'),
                (gzip.compress(b'x' * 1000), {'content-encoding': 'gzip'}, 100, 'response_too_large'),
                (b'abc', {'content-encoding': 'br'}, 100, 'unsupported_encoding'),
                (b'abc', {'content-length': '1000'}, 10, 'response_too_large')]:
            stream = BytesIO(body)
            result = Mock(status=200)
            result.getheaders.return_value = list(headers.items())
            result.read1.side_effect = stream.read1
            conn = Mock()
            conn.getresponse.return_value = result
            with patch('trend_source_http.resolve_public', return_value=[]), \
                    patch('trend_source_http.PinnedConnection', return_value=conn):
                with self.assertRaises(SourceError) as error:
                    request_once('https://example.com/a', DEFAULTS, limit)
            self.assertEqual(error.exception.status, status)
            conn.close.assert_called_once()

    def test_transport_reads_success_and_never_follows_redirect(self):
        for code, body, headers, expected in [
                (200, b'<html>ok</html>', {}, b'<html>ok</html>'),
                (200, gzip.compress(b'hello'), {'Content-Encoding': 'gzip'}, b'hello'),
                (302, b'ignored', {'Location': 'http://127.0.0.1/'}, b'')]:
            result = Mock(status=code)
            result.getheaders.return_value = list(headers.items())
            result.read1.side_effect = BytesIO(body).read1
            conn = Mock()
            conn.getresponse.return_value = result
            with patch('trend_source_http.resolve_public', return_value=[]), \
                    patch('trend_source_http.PinnedConnection', return_value=conn):
                actual = request_once('https://example.com/a?x=1', DEFAULTS, 100)
            self.assertEqual(actual.body, expected)
            self.assertEqual(actual.code, code)
            self.assertEqual(conn.request.call_args.args, ('GET', '/a?x=1'))
            self.assertNotIn('Cookie', conn.request.call_args.kwargs['headers'])
            conn.close.assert_called_once()

    def test_truncated_response_not_accepted_as_html(self):
        result = Mock(status=200)
        result.getheaders.return_value = [('Content-Length', '10')]
        result.read1.side_effect = BytesIO(b'abc').read1
        conn = Mock()
        conn.getresponse.return_value = result
        with patch('trend_source_http.resolve_public', return_value=[]), \
                patch('trend_source_http.PinnedConnection', return_value=conn), self.assertRaises(OSError):
            request_once('https://example.com/a', DEFAULTS, 100)
        result.close.assert_called_once()
        conn.close.assert_called_once()


class SourcePipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='trend-sources-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = DEFAULTS | {'max_urls': 1}

    def entries(self, *urls):
        return [{'url': url, 'input_sha256': 'fixture', 'context': {'query': 'tin mới'}} for url in urls]

    def fake_client(self, *results):
        client = Mock(trace=[])
        client.fetch.side_effect = results
        return client

    def test_resume_cache_dedup_and_limit(self):
        entries = self.entries('https://example.com/a#one', 'https://example.com/a#two', 'https://example.com/b')
        first = collect_sources(self.config, self.root, entries, client=self.fake_client(response()))
        self.assertEqual(first['total_urls'], 2)
        self.assertEqual(first['status_counts'], {'html_fetched': 1, 'pending': 1})
        second = collect_sources(self.config, self.root, entries, client=self.fake_client(response(url='https://example.com/b')))
        self.assertEqual(second['status_counts'], {'html_fetched': 2})
        client = self.fake_client()
        third = collect_sources(self.config, self.root, entries, client=client)
        self.assertEqual(third['processed_this_run'], 0)
        client.fetch.assert_not_called()
        self.assertEqual(len(list((self.root / 'raw_sources').glob('*.html'))), 1)
        with closing(open_source_store(self.root / 'sources.sqlite')) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM source_fetches').fetchone()[0], 2)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    def test_retry_failed_refetch_and_history(self):
        entries = self.entries('https://example.com/a')
        collect_sources(self.config, self.root, entries, client=self.fake_client(SourceError('network_error', 'offline')))
        self.assertEqual(collect_sources(self.config, self.root, client=self.fake_client())['processed_this_run'], 0)
        collect_sources(self.config, self.root, retry_failed=True, client=self.fake_client(response()))
        collect_sources(self.config, self.root, refetch=True, client=self.fake_client(response(body=b'<html>changed</html>')))
        with closing(open_source_store(self.root / 'sources.sqlite')) as db:
            report = source_report(db)
        self.assertEqual(report['sources'][0]['fetch_count'], 3)
        self.assertEqual(report['sources'][0]['status'], 'html_fetched')
        self.assertEqual(len(list((self.root / 'raw_sources').glob('*.html'))), 2)

    def test_failure_isolation_and_malformed_url_visibility(self):
        client = self.fake_client(SourceError('robots_denied', 'deny'), response())
        result = collect_sources(DEFAULTS, self.root, self.entries('file:///private', 'https://example.com/a',
                                 'https://example.com/b'), client=client)
        self.assertEqual(result['status_counts'], {'unsafe_url': 1, 'robots_denied': 1, 'html_fetched': 1})
        self.assertEqual(client.fetch.call_count, 2)
        report = json.loads((self.root / 'source_reports/latest.json').read_text(encoding='utf-8'))
        self.assertEqual(len(report['sources']), 3)
        self.assertEqual(report['sources'][0]['url'], 'file:///private')

    def test_import_retains_query_associations_and_input_provenance(self):
        entries = self.entries('https://example.com/a', 'https://example.com/a')
        entries[1]['context'] = {'query': 'another query'}
        with closing(open_source_store(self.root / 'sources.sqlite')) as db:
            import_sources(db, entries)
            import_sources(db, entries)
            report = source_report(db)
        self.assertEqual(report['total_urls'], 1)
        self.assertEqual(len(report['sources'][0]['discoveries']), 2)

    def test_read_report_and_supplemental_input(self):
        report, urls = self.root / 'daily.json', self.root / 'urls.json'
        report.write_text(json.dumps({'schema_version': 1, 'trends': [
            {'query': 'X', 'related_news': [{'url': 'https://example.com/a', 'title': 'Tin'}]}]}), encoding='utf-8')
        urls.write_text('["https://other.com/b"]', encoding='utf-8')
        entries = input_entries(report, urls)
        self.assertEqual(len(entries), 2)
        self.assertFalse(entries[0]['context']['metadata_verified'])
        self.assertEqual(len(entries[0]['input_sha256']), 64)
        urls.write_text('[1]', encoding='utf-8')
        with self.assertRaises(ValueError):
            input_entries(report, urls)

    def test_invalid_input_atomic_no_database_creation(self):
        path = self.root / 'bad.json'
        path.write_text('{"schema_version": 1, "trends": [{"related_news": null}]}', encoding='utf-8')
        self.assertEqual(main(['collect', '--report', str(path), '--output', str(self.root)]), 2)
        self.assertFalse((self.root / 'sources.sqlite').exists())

    def test_config_validation(self):
        for key, value in [('unknown', 1), ('attempts', True), ('max_urls', 0),
                           ('domain_delay_seconds', 1), ('max_response_bytes', 999999999), ('output', '')]:
            path = self.root / 'config.json'
            path.write_text(json.dumps({key: value}), encoding='utf-8')
            with self.subTest(key=key), self.assertRaises(ValueError):
                load_config(path)

    def test_persisted_domain_cooldown_and_crawl_delay(self):
        with closing(open_source_store(self.root / 'sources.sqlite')) as db:
            gate = DomainGate(db, DEFAULTS)
            with patch('trend_source_store.time.time', return_value=100), patch('trend_source_store.time.sleep'):
                gate('example.com', 5)
                gate.postpone('example.com', 3600)
            with patch('trend_source_store.time.time', return_value=101):
                with self.assertRaises(SourceError):
                    DomainGate(db, DEFAULTS)('example.com', 2)
            with db:
                db.execute('UPDATE source_domain_state SET not_before=0')
            with patch('trend_source_store.time.time', return_value=102), patch('trend_source_store.time.sleep') as sleep:
                DomainGate(db, DEFAULTS)('example.com', 2)
                sleep.assert_called_once_with(3)

    def test_cli_collect_status_and_reject_status_import(self):
        path = self.root / 'urls.json'
        path.write_text('["https://example.com/a"]', encoding='utf-8')
        with patch('collect_trend_sources.SourceClient', return_value=self.fake_client(response())):
            self.assertEqual(main(['collect', '--urls', str(path), '--output', str(self.root)]), 0)
        self.assertEqual(main(['status', '--output', str(self.root)]), 0)
        with self.assertRaises(SystemExit):
            main(['status', '--urls', str(path)])

    def test_storage_failure_not_reported_as_network_failure(self):
        with patch('trend_source_store.atomic_write', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                collect_sources(self.config, self.root, self.entries('https://example.com/a'),
                                client=self.fake_client(response()))
        with closing(open_source_store(self.root / 'sources.sqlite')) as db:
            self.assertEqual(source_report(db)['status_counts'], {'pending': 1})
            self.assertEqual(db.execute('SELECT count(*) FROM source_fetches').fetchone()[0], 0)

    def test_unknown_database_version_rejected(self):
        import sqlite3
        path = self.root / 'future.sqlite'
        with closing(sqlite3.connect(path)) as db:
            db.execute('PRAGMA user_version=99')
        with self.assertRaises(RuntimeError):
            open_source_store(path)


if __name__ == '__main__':
    unittest.main()