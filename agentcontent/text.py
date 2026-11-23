"""Vietnamese-aware text helpers: accent-folded tokens, passage chunking and lexical ranking."""

from collections import Counter
from math import ceil, log
import re
from textwrap import wrap
import unicodedata

NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
SENTENCE_SPLIT = re.compile(r"(?<=[.!?…])\s+(?=[A-ZÀ-ỸĐ\"“0-9])")


def clean(value):
    return " ".join(unicodedata.normalize("NFC", value or "").split())


def tokens(value):
    """Lowercase, strip diacritics (đ→d) and split into words of length ≥ 2."""
    folded = unicodedata.normalize("NFD", (value or "").casefold().replace("đ", "d"))
    return [word for word in re.findall(r"[^\W_]+", "".join(
        char for char in folded if not unicodedata.combining(char)
    )) if len(word) >= 2]


STOPWORDS = frozenset(tokens(
    "a an and are at by for from have in is of on or the to with "
    "bị cho có các đã đến được là một này những ở sau sẽ theo trong từ và về với khi người không cũng"
))


def sentences(text):
    return [part.strip() for part in SENTENCE_SPLIT.split(clean(text)) if part.strip()]


def chunk(paragraphs, size=650):
    """Group sentences into passages of about `size` characters without splitting sentences."""
    current = ""
    for paragraph in paragraphs:
        for sentence in sentences(paragraph):
            if current and len(current) + len(sentence) > size:
                yield current
                current = ""
            if len(sentence) > size * 1.3:
                yield from wrap(sentence, width=size)
            else:
                current = f"{current} {sentence}".strip()
    if current:
        yield current


def rank(texts, query, limit=5, lead_bonus=None):
    """BM25-like ranking of texts against a query. Returns indexes, best first.

    lead_bonus: optional list of booleans to favour lead passages (journalism puts key facts first).
    """
    terms = Counter(term for term in tokens(query) if term not in STOPWORDS) or Counter(tokens(query))
    if not texts:
        return []
    frequencies = [Counter(tokens(text)) for text in texts]
    lengths = [sum(freq.values()) or 1 for freq in frequencies]
    average = sum(lengths) / len(lengths)
    idf = {term: log(1 + (len(texts) + 0.5) / (1 + sum(term in freq for freq in frequencies))) for term in terms}
    scores = []
    for index, freq in enumerate(frequencies):
        score = 0.0
        for term, weight in terms.items():
            tf = freq[term]
            score += weight * idf[term] * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * lengths[index] / average))
        if lead_bonus and lead_bonus[index]:
            score *= 1.25
        scores.append(score)
    order = sorted(range(len(texts)), key=lambda i: -scores[i])
    return [i for i in order if scores[i] > 0][:limit] or order[: min(limit, 2)]


def overlap(a, b):
    """Share of content words of `a` that also appear in `b` (0..1)."""
    left = {t for t in tokens(a) if t not in STOPWORDS}
    if not left:
        return 0.0
    return len(left & set(tokens(b))) / len(left)


def shares_keywords(query, text):
    """True when `text` contains enough of the query's content words (at least 2, or 40% of a long query).
    Search engines and BM25 pad weak queries with pages that share one common word."""
    terms = set(tokens(query)) - STOPWORDS
    if not terms:
        return True
    need = max(min(2, len(terms)), ceil(0.4 * len(terms)))
    return len(terms & set(tokens(text))) >= need
