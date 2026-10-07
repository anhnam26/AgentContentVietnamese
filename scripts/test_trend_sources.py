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
                    'https://example.com./', 'http://[fe80::1%25eth0]/', '', None):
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


if __name__ == '__main__':
    unittest.main()