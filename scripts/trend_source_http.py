"""Bounded public-web retrieval, without proxies, cookies or automatic redirects."""
from dataclasses import dataclass
from datetime import datetime, timezone
import gzip
from http.client import HTTPConnection, HTTPException
import ipaddress
import math
import re
import socket
import ssl
import time
import zlib
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

from collect_trends import retry_delay

USER_AGENT = 'AgentContentVietnameseSources/1.0'
PRODUCT = USER_AGENT.split('/')[0].lower()
DEFAULTS = {
    'output': 'runs/trending_daily', 'timeout_seconds': 25,
    'max_response_bytes': 5000000, 'max_robots_bytes': 512000,
    'attempts': 3, 'retry_base_seconds': 2, 'max_retry_wait_seconds': 120,
    'domain_delay_seconds': 2, 'max_redirects': 5, 'max_urls': 50,
    'robots_cache_seconds': 3600,
}


class SourceError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def canonical_url(value):
    """Only strip fragments/default ports; never strip query parameters or merge paths."""
    if (not isinstance(value, str) or not value or len(value) > 8192 or
            any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c == '\\' for c in value)):
        raise SourceError('unsafe_url', 'Invalid URL characters or length')
    try:
        p = urlsplit(value)
        if p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password:
            raise ValueError('Only credential-free HTTP(S) URLs are accepted')
        host = p.hostname.encode('idna').decode('ascii').lower()
        if '%' in host or host.endswith('.') or not re.fullmatch(r'[a-z0-9.:-]+', host):
            raise ValueError('Invalid hostname')
        port = p.port if p.port is not None else (443 if p.scheme == 'https' else 80)
        if port not in (80, 443):
            raise ValueError('Only public web ports 80/443 are supported')
        netloc = f'[{host}]' if ':' in host else host
        if port != (443 if p.scheme == 'https' else 80):
            netloc += f':{port}'
        path = quote(p.path or '/', safe="/%:@!$&'()*+,;=-._~")
        if any(unquote(segment) in ('.', '..') for segment in path.split('/')):
            raise ValueError('Dot path segments require manual URL correction')
        query = quote(p.query, safe="/%?:@!$&'()*+,;=-._~")
        return urlunsplit((p.scheme, netloc, path, query, ''))
    except (ValueError, UnicodeError) as exc:
        raise SourceError('unsafe_url', str(exc)) from exc


def public_address(value):
    ip = ipaddress.ip_address(value)
    # Block special IPv6 transition addresses as well as mapped nonpublic IPv4.
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return public_address(str(ip.ipv4_mapped))
        if ip.sixtofour or ip.teredo:
            return False
    return ip.is_global and not ip.is_multicast


def resolve_public(host, port):
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not addresses:
        raise SourceError('network_error', 'DNS returned no addresses')
    if any(not public_address(entry[4][0]) for entry in addresses):
        raise SourceError('unsafe_url', 'DNS contains a nonpublic address')
    return addresses


class PinnedConnection(HTTPConnection):
    """The connect target is a numeric validated IP; Host/SNI remain the original host."""
    def __init__(self, host, port, scheme, addresses, timeout):
        super().__init__(host, port, timeout=timeout)
        self.scheme = scheme
        self.addresses = addresses
        self.reading_headers = False

    def getresponse(self):
        # HTTPConnection normally closes/detaches a will_close socket here.
        # Keep ownership until request_once finishes its bounded body read.
        self.reading_headers = True
        try:
            return super().getresponse()
        finally:
            self.reading_headers = False

    def close(self):
        if not self.reading_headers:
            super().close()

    def connect(self):
        last_error = None
        # One bounded attempt uses one address; retries re-resolve/validate all answers.
        for family, socktype, proto, _, address in self.addresses[:1]:
            sock = socket.socket(family, socktype, proto)
            try:
                sock.settimeout(self.timeout)
                sock.connect(address)
                peer = sock.getpeername()[0]
                if not public_address(peer) or ipaddress.ip_address(peer) != ipaddress.ip_address(address[0]):
                    raise SourceError('unsafe_url', 'Connected peer does not match pinned public IP')
                if self.scheme == 'https':
                    sock = ssl.create_default_context().wrap_socket(sock, server_hostname=self.host)
                self.sock = sock
                return
            except BaseException as exc:
                sock.close()
                if isinstance(exc, SourceError) or not isinstance(exc, OSError):
                    raise
                last_error = exc
        raise last_error or OSError('No connection address')


@dataclass
class Response:
    url: str
    code: int
    headers: dict
    body: bytes


def request_once(url, config, limit):
    """No environment proxy, DNS re-resolution, cookies, redirect following or auth."""
    url = canonical_url(url)
    p = urlsplit(url)
    port = p.port or (443 if p.scheme == 'https' else 80)
    addresses = resolve_public(p.hostname, port)
    conn = PinnedConnection(p.hostname, port, p.scheme, addresses, config['timeout_seconds'])
    start = time.monotonic()
    response = None
    try:
        path = p.path + ('?' + p.query if p.query else '')
        conn.request('GET', path, headers={
            'User-Agent': USER_AGENT, 'Accept': 'text/html, application/xhtml+xml, text/plain;q=0.5',
            'Accept-Encoding': 'identity', 'Connection': 'close',
        })
        active_socket = conn.sock
        response = conn.getresponse()
        headers = {key.lower(): value for key, value in response.getheaders()}
        # Do not read potentially huge redirect/error bodies.
        if not 200 <= response.status < 300:
            return Response(url, response.status, headers, b'')
        encoding = headers.get('content-encoding', 'identity').lower().strip()
        if encoding not in ('identity', '', 'gzip'):
            raise SourceError('unsupported_encoding', f'Unsupported content encoding: {encoding}')
        length = headers.get('content-length')
        if length and (not length.isdigit() or int(length) > limit):
            raise SourceError('response_too_large', 'Response length is invalid or exceeds limit')
        chunks, size = [], 0
        while True:
            if time.monotonic() - start > config['timeout_seconds']:
                raise TimeoutError('Response elapsed-time budget exhausted')
            if active_socket is not None:
                active_socket.settimeout(max(0.01, config['timeout_seconds'] - (time.monotonic() - start)))
            chunk = response.read1(min(65536, limit - size + 1))
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                raise SourceError('response_too_large', 'Response exceeds byte limit')
            chunks.append(chunk)
        body = b''.join(chunks)
        if length and len(body) != int(length):
            raise OSError('Truncated response: body length differs from Content-Length')
        if encoding == 'gzip':
            from io import BytesIO
            try:
                with gzip.GzipFile(fileobj=BytesIO(body)) as compressed:
                    body = compressed.read(limit + 1)
            except (OSError, EOFError, zlib.error) as exc:
                raise SourceError('unsupported_encoding', 'Invalid gzip body') from exc
            if len(body) > limit:
                raise SourceError('response_too_large', 'Decompressed response exceeds limit')
        return Response(url, response.status, headers, body)
    finally:
        if response is not None:
            response.close()
        conn.close()


def robots_path(value):
    """RFC 9309 comparison: UTF-8 escaping; decode only percent-encoded unreserved octets."""
    value = quote(value, safe="/%?:@!$&'()*+,;=-._~")
    def decode(match):
        byte = int(match[0][1:], 16)
        char = chr(byte)
        return char if char in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~' else f'%{byte:02X}'
    return re.sub(r'%[0-9a-fA-F]{2}', decode, value)


def redirect_target(current, location):
    try:
        return canonical_url(urljoin(current, location))
    except ValueError as exc:
        raise SourceError('redirect_error', f'Invalid redirect URL: {exc}') from exc


def parse_robots(body):
    try:
        text = body.decode('utf-8-sig')
    except UnicodeError as exc:
        raise SourceError('robots_unknown', 'robots.txt is not UTF-8') from exc
    if '<html' in text.lower() or '<!doctype' in text.lower() or '\x00' in text:
        raise SourceError('robots_unknown', 'robots.txt looks like HTML or binary')
    groups, agents, rules, delays, started = [], [], [], [], False
    has_directive = False
    for raw in text.splitlines():
        line = raw.split('#', 1)[0].strip()
        if not line:
            continue
        if ':' not in line:
            raise SourceError('robots_unknown', 'Malformed robots directive')
        key, value = (part.strip() for part in line.split(':', 1))
        has_directive = True
        key = key.lower()
        if key == 'user-agent':
            if started:
                groups.append((agents, rules, delays))
                agents, rules, delays, started = [], [], [], False
            # Real policies include version suffixes and names with spaces for
            # unrelated bots. Do not reject their entire policy; compare product tokens.
            if not value or any(ord(c) < 32 or ord(c) > 126 for c in value):
                raise SourceError('robots_unknown', 'Ambiguous robots user-agent')
            agent = value.split('/', 1)[0].strip().lower()
            if '*' in agent and agent != '*':
                raise SourceError('robots_unknown', 'Ambiguous wildcard user-agent')
            agents.append(agent)
        elif key in ('allow', 'disallow', 'crawl-delay', 'request-rate'):
            if not agents:
                raise SourceError('robots_unknown', 'Robots rule without user-agent')
            started = True
            if key in ('allow', 'disallow') and value:
                if not value.startswith('/'):
                    raise SourceError('robots_unknown', 'Robots path does not start with /')
                rules.append((key == 'allow', robots_path(value)))
            elif key == 'crawl-delay':
                try:
                    delay = float(value)
                    if not math.isfinite(delay) or delay < 0:
                        raise ValueError()
                    delays.append(delay)
                except ValueError as exc:
                    raise SourceError('robots_unknown', 'Invalid crawl-delay') from exc
            elif key == 'request-rate':
                raise SourceError('robots_unknown', 'request-rate needs manual interpretation')
    groups.append((agents, rules, delays))
    if has_directive and not any(group[0] for group in groups):
        raise SourceError('robots_unknown', 'Nonempty robots without any user-agent group')
    scored = []
    for agents, rules, delays in groups:
        scores = [0 if agent == '*' else len(agent) for agent in agents
                  if agent == '*' or agent in PRODUCT]
        if scores:
            scored.append((max(scores), rules, delays))
    score = max((g[0] for g in scored), default=-1)
    selected = [g for g in scored if g[0] == score]
    return ([rule for g in selected for rule in g[1]],
            max((delay for g in selected for delay in g[2]), default=0))


def robots_allowed(rules, url):
    p = urlsplit(url)
    path = robots_path(p.path + ('?' + p.query if p.query else ''))
    matches = []
    for allow, rule in rules:
        end = rule.endswith('$')
        pattern = rule[:-1] if end else rule
        # Sequential wildcard segments avoid regex backtracking on untrusted policies.
        segments = pattern.split('*')
        matched = path.startswith(segments[0])
        position = len(segments[0])
        for index, segment in enumerate(segments[1:], 1):
            if end and index == len(segments) - 1:
                found = len(path) - len(segment) if path.endswith(segment) else -1
                if found < position:
                    matched = False
                    break
            else:
                found = path.find(segment, position)
                if found < 0:
                    matched = False
                    break
            position = found + len(segment)
        if end and len(segments) == 1 and position != len(path):
            matched = False
        if matched:
            matches.append((len(pattern.replace('*', '')), allow))
    return max(matches, default=(0, True))[1]


class SourceClient:
    def __init__(self, config, gate=None, postpone=None):
        self.config = config
        self.last = {}
        self.cooldown = {}
        self.gate = gate or self._gate
        self.postpone = postpone or self._postpone
        self.robots = {}
        self.trace = []

    def _postpone(self, host, delay):
        self.cooldown[host] = max(self.cooldown.get(host, 0), time.monotonic() + delay)

    def _gate(self, host, delay):
        now = time.monotonic()
        wait = max(self.last.get(host, 0) + delay, self.cooldown.get(host, 0)) - now
        if wait > self.config['max_retry_wait_seconds']:
            raise SourceError('rate_limited', 'Domain cooldown exceeds wait budget')
        if wait > 0:
            time.sleep(wait)
        self.last[host] = time.monotonic()

    def request(self, url, limit, delay=None, purpose='article'):
        url = canonical_url(url)
        host = urlsplit(url).hostname
        delay = max(delay or 0, self.config['domain_delay_seconds'])
        for attempt in range(1, self.config['attempts'] + 1):
            self.gate(host, delay)
            event = {'url': url, 'purpose': purpose, 'attempt': attempt,
                     'at': datetime.now(timezone.utc).isoformat(), 'http_status': None}
            self.trace.append(event)
            try:
                result = request_once(url, self.config, limit)
                event['http_status'] = result.code
                if result.code not in (408, 429, 500, 502, 503, 504):
                    return result
                wait = max(self.config['retry_base_seconds'] * 2**(attempt - 1),
                           retry_delay(result.headers.get('retry-after'), datetime.now(timezone.utc)) or 0)
                self.postpone(host, wait)
                error = SourceError('rate_limited' if result.code == 429 else 'http_error', f'HTTP {result.code}')
            except SourceError as exc:
                event['error'] = str(exc)
                raise
            except (OSError, HTTPException) as exc:
                event['error'] = f'{type(exc).__name__}: {exc}'
                wait = self.config['retry_base_seconds'] * 2**(attempt - 1)
                self.postpone(host, wait)
                error = SourceError('network_error', event['error'])
            if attempt == self.config['attempts'] or wait > self.config['max_retry_wait_seconds']:
                raise error
        raise AssertionError('Unreachable retry loop')

    def check_robots(self, url):
        p = urlsplit(url)
        origin = f'{p.scheme}://{p.netloc}'
        cached = self.robots.get(origin)
        if cached is None or time.monotonic() - cached['checked'] >= self.config['robots_cache_seconds']:
            trace_start = len(self.trace)
            robots_url = origin + '/robots.txt'
            response = None
            try:
                current = robots_url
                for hop in range(self.config['max_redirects'] + 1):
                    response = self.request(current, self.config['max_robots_bytes'], purpose='robots')
                    if response.code not in (301, 302, 303, 307, 308):
                        break
                    if hop == self.config['max_redirects'] or not response.headers.get('location'):
                        raise SourceError('robots_unknown', 'robots redirect limit or missing Location')
                    following = redirect_target(current, response.headers['location'])
                    if urlsplit(current).scheme == 'https' and urlsplit(following).scheme == 'http':
                        raise SourceError('robots_unknown', 'robots HTTPS downgrade refused')
                    current = following
                if response.code in (404, 410):
                    rules, delay = [], 0
                    decision = 'absent'
                elif 200 <= response.code < 300:
                    rules, delay = parse_robots(response.body)
                    decision = 'parsed'
                elif response.code in (401, 403):
                    raise SourceError('robots_denied', f'robots HTTP {response.code}')
                else:
                    raise SourceError('robots_unknown', f'robots HTTP {response.code}')
                if delay > self.config['max_retry_wait_seconds']:
                    raise SourceError('robots_unknown', 'crawl-delay exceeds wait budget')
                cached = {'checked': time.monotonic(), 'rules': rules, 'delay': delay,
                          'decision': decision, 'url': robots_url, 'final_url': current,
                          'http_status': response.code, 'body': response.body.decode('utf-8-sig', errors='replace'),
                          'trace': self.trace[trace_start:]}
            except SourceError as exc:
                cached = {'checked': time.monotonic(), 'error_status':
                          exc.status if exc.status == 'robots_denied' else 'robots_unknown',
                          'error': str(exc), 'url': robots_url, 'trace': self.trace[trace_start:]}
                if response is not None:
                    cached.update({'final_url': response.url, 'http_status': response.code,
                                   'body': response.body.decode('utf-8-sig', errors='replace')})
            self.robots[origin] = cached
        # Record policy provenance even if this URL uses cached robots.
        policy = {k: v for k, v in cached.items() if k not in ('checked', 'rules', 'delay')}
        policy.update({'url_checked': url, 'purpose': 'robots_policy',
                       'at': datetime.now(timezone.utc).isoformat(),
                       'allowed': robots_allowed(cached['rules'], url) if 'rules' in cached else None,
                       'crawl_delay': cached.get('delay')})
        self.trace.append(policy)
        if 'error' in cached:
            raise SourceError(cached['error_status'], cached['error'])
        if not robots_allowed(cached['rules'], url):
            raise SourceError('robots_denied', 'robots.txt disallows this path')
        return cached['delay']

    def fetch(self, url):
        current = canonical_url(url)
        seen = set()
        for hop in range(self.config['max_redirects'] + 1):
            if current in seen:
                raise SourceError('redirect_error', 'Redirect loop')
            seen.add(current)
            delay = self.check_robots(current)
            response = self.request(current, self.config['max_response_bytes'], delay)
            if response.code in (301, 302, 303, 307, 308):
                if hop == self.config['max_redirects'] or not response.headers.get('location'):
                    raise SourceError('redirect_error', 'Redirect limit or missing Location')
                following = redirect_target(current, response.headers['location'])
                if urlsplit(current).scheme == 'https' and urlsplit(following).scheme == 'http':
                    raise SourceError('unsafe_url', 'HTTPS downgrade refused')
                current = following
                continue
            if response.code in (401, 403):
                raise SourceError('access_denied', f'HTTP {response.code}; no bypass attempted')
            if response.code != 200:
                raise SourceError('http_error', f'HTTP {response.code}')
            content_type = response.headers.get('content-type', '').split(';', 1)[0].strip().lower()
            if content_type not in ('text/html', 'application/xhtml+xml'):
                raise SourceError('unsupported_content', f'Not HTML: {content_type or "missing Content-Type"}')
            if not response.body.strip():
                raise SourceError('empty_response', 'Empty HTML body')
            return response
        raise AssertionError('Unreachable redirect loop')