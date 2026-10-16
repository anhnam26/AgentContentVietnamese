"""Conservative, offline HTML article candidates; no fetching or fact verification."""
import codecs
import hashlib
from datetime import datetime, timezone
from html.parser import HTMLParser
import json
import re
import unicodedata
from urllib.parse import urlsplit

EXTRACTOR_VERSION = 'article-4'
MAX_BYTES = 5000000
VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta',
        'param', 'source', 'track', 'wbr'}
BODY_MARKERS = {'maincontent', 'main-content', 'article-content', 'article-body',
                'article-body-content', 'article__body', 'entry-body', 'entry-content',
                'post-content', 'post-article-body', 'detail-content', 'detail__content',
                'fck_detail', 'b-maincontent', 'text-content', 'news-content',
                'news-detail-content', 'content-news', 'cate-24h-foot-arti-deta-info',
                'post-detail-body'}
NOISE = re.compile(r'(?:^|[-_ ])(?:related|recommend|comment|advert|ads|banner|social|'
                   r'share|toolbar|breadcrumb|menu|popup|modal|subscribe|'
                   r'caption|author|byline)(?:$|[-_ ])', re.I)
BLOCKS = {'p', 'li', 'h2', 'h3', 'blockquote'}


def clean(value):
    return unicodedata.normalize('NFC', re.sub(r'\s+', ' ', value)).strip()


class Node:
    def __init__(self, tag, attrs=None, parent=None):
        self.tag, self.attrs, self.parent = tag, dict(attrs or []), parent
        self.children = []

    def path(self):
        if self.parent is None:
            return 'document'
        peers = [c for c in self.parent.children if isinstance(c, Node) and c.tag == self.tag]
        return f'{self.parent.path()}/{self.tag}[{peers.index(self) + 1}]'


class Document(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node('document')
        self.stack = [self.root]
        self.nodes = []

    def handle_starttag(self, tag, attrs):
        if len(self.nodes) >= 100000 or len(self.stack) >= 200:
            raise ValueError('HTML structure exceeds extraction limit')
        # Recover common optional paragraph/list end tags without inventing text.
        if tag in {'p', 'li'} and self.stack[-1].tag == tag:
            self.stack.pop()
        node = Node(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(node)
        self.nodes.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def markers(node):
    return (node.attrs.get('class', '') + ' ' + node.attrs.get('id', '')).lower()


def excluded(node):
    attrs = node.attrs
    style = re.sub(r'\s+', '', attrs.get('style', '').lower())
    return (node.tag in {'script', 'style', 'noscript', 'nav', 'footer', 'header',
                         'aside', 'form', 'button', 'iframe', 'figure', 'figcaption'}
            or 'hidden' in attrs or attrs.get('aria-hidden', '').lower() == 'true'
            or 'display:none' in style or 'visibility:hidden' in style
            or bool(NOISE.search(markers(node)))
            or bool(set(markers(node).split()) & {'sidebar', 'ck-cms-wiki-news-full',
                                                  'relate-news-demo', 'content-bv-lq', 'bv-lq-inner',
                                                  'box_tin_lien_quan_duoi_noi_dung_bai_pc'})
            or node.attrs.get('data-type', '').lower() == 'boxnewsrelated')


def visible(node):
    while node is not None:
        if excluded(node):
            return False
        node = node.parent
    return True


def text(node):
    if excluded(node):
        return ''
    return ''.join(c if isinstance(c, str) else (' ' if c.tag == 'br' else
                   text(c) + (' ' if 'location-stamp' in markers(c).split() else ''))
                   for c in node.children)


def descendants(node):
    for child in node.children:
        if isinstance(child, Node):
            yield child
            yield from descendants(child)


def paragraphs(node):
    result = []

    def visit(current):
        if excluded(current):
            return
        if current.tag == 'table':
            for row in descendants(current):
                if row.tag != 'tr' or not visible(row):
                    continue
                cells = [clean(text(c)) for c in row.children if isinstance(c, Node) and c.tag in {'th', 'td'}]
                if any(cells):
                    result.append({'text': ' | '.join(cells), 'kind': 'table_row', 'dom_path': row.path()})
            return
        if current.tag in BLOCKS:
            # A wrapping blockquote/list must not duplicate its inner paragraphs.
            inner = [n for n in descendants(current) if n.tag in BLOCKS and visible(n)]
            if not inner:
                value = clean(text(current))
                # Linked teasers and related headlines are not article paragraphs.
                linked = sum(len(clean(text(n))) for n in descendants(current) if n.tag == 'a')
                if value and linked < len(value) * 0.8:
                    result.append({'text': value, 'kind': current.tag, 'dom_path': current.path()})
                return
        for child in current.children:
            if isinstance(child, Node):
                visit(child)

    visit(node)
    return result


def decode_html(raw, content_type):
    warnings = []
    if raw.startswith(codecs.BOM_UTF8):
        encoding, provenance = 'utf-8-sig', 'byte_order_mark'
    else:
        match = re.search(r'charset\s*=\s*["\']?([\w-]+)', content_type, re.I)
        provenance = 'http_content_type'
        if not match:
            match = re.search(r'<meta\b[^>]*charset\s*=\s*["\']?([\w-]+)',
                              raw[:8192].decode('ascii', 'ignore'), re.I)
            provenance = 'html_meta'
        encoding = match.group(1) if match else 'utf-8'
        if not match:
            provenance = 'default_utf8'
    try:
        codec = codecs.lookup(encoding)
        if codec.name not in {'utf-8', 'utf-8-sig', 'ascii', 'iso8859-1', 'cp1252', 'cp1258'}:
            raise LookupError(encoding)
        decoded = raw.decode(encoding, errors='strict')
    except (LookupError, UnicodeError):
        decoded = raw.decode('utf-8', errors='replace')
        warnings.append('encoding_uncertain')
        encoding, provenance = 'utf-8', 'fallback_with_replacement'
    return decoded, {'name': encoding, 'provenance': provenance}, warnings


def date_candidate(value, provenance):
    item = {'raw': value, 'provenance': provenance, 'normalized_utc': None,
            'precision': 'unknown', 'timezone_known': False}
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            datetime.fromisoformat(value)
            item['precision'] = 'date'
        elif re.match(r'^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}', value):
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            item['precision'] = 'datetime'
            if parsed.tzinfo is not None:
                item['timezone_known'] = True
                item['normalized_utc'] = parsed.astimezone(timezone.utc).isoformat()
    except ValueError:
        pass
    return item


def extract_article(raw, content_type='text/html', source_url=None):
    if not isinstance(raw, bytes) or len(raw) > MAX_BYTES:
        raise ValueError('Expected HTML bytes at most 5 MB')
    decoded, encoding, warnings = decode_html(raw, content_type)
    parser = Document()
    parser.feed(decoded)
    parser.close()
    metadata = {'title_candidates': [], 'author_candidates': [],
                'published_candidates': [], 'modified_candidates': [], 'language_candidates': []}
    blocked = False

    def add(field, value, provenance):
        if isinstance(value, str) and clean(value):
            value = clean(value)
            item = (date_candidate(value, provenance) if field in {'published', 'modified'}
                    else {'value': value, 'provenance': provenance})
            if item not in metadata[field + '_candidates']:
                metadata[field + '_candidates'].append(item)

    date_keys = {'article:published_time': 'published', 'datepublished': 'published',
                 'pubdate': 'published', 'article:modified_time': 'modified',
                 'datemodified': 'modified', 'lastmod': 'modified'}
    for node in parser.nodes:
        origin = node.path()
        if node.tag == 'html':
            add('language', node.attrs.get('lang'), origin + '@lang')
        if node.tag == 'meta':
            keys = [node.attrs.get(k, '').lower() for k in ('property', 'name', 'itemprop')]
            value = node.attrs.get('content')
            for key in sorted(set(keys)):
                if key in date_keys:
                    add(date_keys[key], value, origin + '@' + key)
                elif key in {'og:title', 'twitter:title'}:
                    add('title', value, origin + '@' + key)
                elif key in {'author', 'article:author'}:
                    add('author', value, origin + '@' + key)
        if node.tag in {'h1', 'title'} and (node.tag == 'title' or visible(node)):
            add('title', clean(text(node)), origin)
        if node.tag == 'time' and visible(node):
            key = node.attrs.get('itemprop', '').lower()
            if key in date_keys:
                add(date_keys[key], node.attrs.get('datetime') or clean(text(node)), origin)
        if node.tag == 'script' and node.attrs.get('type', '').lower() == 'application/ld+json':
            source = ''.join(c for c in node.children if isinstance(c, str))
            try:
                data = json.loads(source)
            except (ValueError, RecursionError):
                warnings.append('invalid_jsonld')
                continue
            roots = data if isinstance(data, list) else [data]
            items = []
            for root in roots:
                if isinstance(root, dict):
                    items.extend(root.get('@graph', []) if isinstance(root.get('@graph'), list) else [])
                    items.append(root)
            for index, item in enumerate(items):
                if not isinstance(item, dict):
                    continue
                types = item.get('@type', [])
                types = [types] if isinstance(types, str) else types
                if not isinstance(types, list) or not set(t for t in types if isinstance(t, str)) & {
                        'Article', 'NewsArticle', 'ReportageNewsArticle', 'BlogPosting'}:
                    continue
                loc = f'{origin}:jsonld[{index}]'
                add('title', item.get('headline'), loc + '.headline')
                for key, field in [('datePublished', 'published'), ('dateModified', 'modified'),
                                   ('inLanguage', 'language')]:
                    add(field, item.get(key), loc + '.' + key)
                authors = item.get('author', [])
                authors = authors if isinstance(authors, list) else [authors]
                for author in authors:
                    add('author', author.get('name') if isinstance(author, dict) else author, loc + '.author')
                if item.get('isAccessibleForFree') in (False, 'False', 'false'):
                    blocked = True
    for field in ('published', 'modified'):
        values = metadata[field + '_candidates']
        normalized = {i['normalized_utc'] for i in values if i['normalized_utc']}
        raw_values = {i['raw'] for i in values}
        if len(normalized) > 1 or (len(raw_values) > 1 and any(not i['normalized_utc'] for i in values)):
            warnings.append(field + '_conflicting_candidates')
        if values and any(not i['timezone_known'] for i in values):
            warnings.append(field + '_timezone_or_format_unknown')
    titles = metadata['title_candidates']
    selected_title = next((i for i in titles if '/h1[' in i['provenance']), None)
    if selected_title is None:
        selected_title = next((i for i in titles if '@og:title' in i['provenance']), None)
    selected_title = selected_title or (titles[0] if titles else None)
    candidates = []
    # Use the retrieval URL, never an HTML canonical link, to scope this DOM adapter.
    # The adapter only chooses a body; it grants no fetching, rights or approval.
    try:
        source_host = urlsplit(source_url or '').hostname
    except ValueError:
        source_host = None
    article_nodes = [n for n in parser.nodes if n.tag == 'article' and visible(n)]
    for node in parser.nodes:
        if not visible(node):
            continue
        props = node.attrs.get('itemprop', '').lower().split()
        tokens = set(markers(node).split())
        bongdaplus_body = (source_host in {'bongdaplus.vn', 'www.bongdaplus.vn'}
                          and node.tag == 'div' and node.attrs.get('id') == 'postContent'
                          and 'content' in node.attrs.get('class', '').split())
        priority = (4 if bongdaplus_body or 'post-detail-body' in tokens else 3 if 'articlebody' in props else 2 if tokens & BODY_MARKERS else
                    1 if node.tag == 'article' else 0)
        if priority == 1 and len(article_nodes) > 1 and not any(
                n.tag == 'h1' and visible(n) for n in descendants(node)):
            continue
        if priority:
            parts = paragraphs(node)
            length = sum(len(p['text']) for p in parts)
            candidates.append((priority, length, node, parts))
    candidates.sort(key=lambda c: (c[0], c[1]), reverse=True)
    chosen = candidates[0] if candidates else None
    if chosen and source_host in {'bongdaplus.vn', 'www.bongdaplus.vn'} and chosen[2].attrs.get('id') == 'postContent':
        warnings.append('bongdaplus_postcontent_v1')
    title_text = (selected_title or {}).get('value', '').lower()
    if re.search(r'just a moment|access denied|verify.*human|captcha|đăng nhập|sign in', title_text):
        blocked = True
        warnings.append('challenge_or_login_title')
    for node in parser.nodes:
        if visible(node) and re.search(r'(?:^|[-_ ])(?:paywall|subscription-wall|login-wall|'
                                       r'captcha|cf-challenge)(?:$|[-_ ])', markers(node)):
            blocked = True
            warnings.append('access_restriction_marker')
    if blocked:
        status, parts = 'blocked_content', []
        warnings.append('restricted_content_not_extracted')
    elif not chosen:
        status, parts = 'poor_extraction', []
        warnings.append('no_explicit_article_body')
        if any(n.tag == 'script' for n in parser.nodes):
            warnings.append('javascript_or_nonarticle_page_possible')
    else:
        parts = chosen[3]
        body = '\n\n'.join(p['text'] for p in parts)
        if any(p['kind'] == 'table_row' for p in parts):
            warnings.append('table_rows_preserved_requires_header_context')
        status = 'article_candidate'
        if len(body) < 400 or sum(p['kind'] in {'p', 'li'} for p in parts) < 2 or not selected_title:
            status = 'poor_extraction'
            warnings.append('short_or_incomplete_article')
        if candidates[1:] and candidates[1][0] == chosen[0] and candidates[1][1] > chosen[1] * 0.8:
            warnings.append('multiple_body_candidates')
            status = 'poor_extraction'
    if 'encoding_uncertain' in warnings and status == 'article_candidate':
        status = 'poor_extraction'
    for index, part in enumerate(parts, 1):
        part.update(ordinal=index, text_sha256=hashlib.sha256(part['text'].encode('utf-8')).hexdigest())
    body = '\n\n'.join(p['text'] for p in parts)
    return {'extractor_version': EXTRACTOR_VERSION, 'status': status,
            'title': selected_title, 'metadata': metadata, 'encoding': encoding,
            'body_selector': chosen[2].path() if chosen else None,
            'paragraphs': parts, 'text': body, 'text_sha256': hashlib.sha256(body.encode('utf-8')).hexdigest(),
            'warnings': sorted(set(warnings + ['requires_human_review',
                        'metadata_candidates_not_verified', 'lead_outside_body_not_included']))}
