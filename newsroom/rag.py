"""Small deterministic retriever for source-grounded newsroom prompts."""
import re
import unicodedata


def _terms(text):
    normalized = unicodedata.normalize('NFC', text or '').casefold()
    return set(re.findall(r"[\wÀ-ỹ]+", normalized, flags=re.UNICODE))


def rank_evidence(query, evidence, limit=5, max_chars=9000):
    """Rank existing source paragraphs without fetching or inventing content."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError('Query khong hop le')
    if not isinstance(evidence, list) or not evidence:
        raise ValueError('Khong co evidence de truy hoi')
    query_terms = _terms(query)
    scored = []
    for index, item in enumerate(evidence):
        if not isinstance(item, dict) or not isinstance(item.get('text'), str):
            continue
        text_terms = _terms(item['text'])
        overlap = len(query_terms & text_terms)
        density = overlap / max(1, len(query_terms))
        scored.append((overlap, density, -index, item))
    if not scored:
        raise ValueError('Evidence khong co doan van hop le')
    scored.sort(reverse=True, key=lambda row: row[:3])
    selected, used = [], 0
    for _, _, _, item in scored:
        if len(selected) >= max(1, int(limit)):
            break
        text = item['text'].strip()
        if not text:
            continue
        remaining = max_chars - used
        if remaining < 80 and selected:
            break
        copy = dict(item)
        copy['text'] = text[:remaining]
        selected.append(copy)
        used += len(copy['text'])
    return selected


def build_context(query, evidence, limit=5, max_chars=9000):
    selected = rank_evidence(query, evidence, limit=limit, max_chars=max_chars)
    return {
        'query': query,
        'evidence': [
            {'id': row.get('id'), 'title': row.get('title', ''), 'url': row.get('url', ''),
             'text': row['text']}
            for row in selected
        ],
    }
