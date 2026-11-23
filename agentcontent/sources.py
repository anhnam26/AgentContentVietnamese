"""Source store: every page the agent reads gets a stable id (S1, S2…) and passage ids (S1-P3).

Notes and scripts cite passage ids, so claims can be checked against the exact original text.
The store is persisted to sources.json in the run workspace.
"""

from urllib.parse import urlsplit

from agentcontent.text import NUMBER, chunk


def domain(url):
    host = urlsplit(url or "").hostname or ""
    return host.removeprefix("www.")


class SourceStore:
    FILE = "sources.json"

    def __init__(self, workspace=None):
        self.workspace = workspace
        self.sources = {}
        if workspace is not None:
            for item in workspace.read_json(self.FILE, []) or []:
                self.sources[item["id"]] = item

    def save(self):
        if self.workspace is not None:
            self.workspace.write_json(self.FILE, list(self.sources.values()))

    def by_url(self, url):
        return next((s for s in self.sources.values() if s["url"] == url), None)

    def add(self, article, origin="web"):
        """Register a fetched article (dict from web.extract_article) and return its record."""
        existing = self.by_url(article["url"])
        if existing:
            return existing
        source_id = f"S{len(self.sources) + 1}"
        passages = [{"id": f"{source_id}-P{index}", "text": text}
                    for index, text in enumerate(chunk(article["paragraphs"]), 1)]
        record = {"id": source_id, "url": article["url"], "title": article.get("title", ""),
                  "domain": domain(article["url"]) or origin, "published": article.get("published"),
                  "image": article.get("image"), "origin": origin, "passages": passages}
        self.sources[source_id] = record
        self.save()
        return record

    def passage(self, passage_id):
        source_id = passage_id.split("-", 1)[0]
        source = self.sources.get(source_id)
        if not source:
            return None, None
        return source, next((p for p in source["passages"] if p["id"] == passage_id), None)

    def attested_numbers(self, passage_ids):
        """Numbers a claim citing these passages may use: those in the passages, the headline of their
        source, and the publication year (articles say "năm nay" where a summary writes "2026")."""
        numbers = set()
        for passage_id in passage_ids:
            source, passage = self.passage(passage_id)
            if passage is None:
                continue
            numbers |= set(NUMBER.findall(passage["text"])) | set(NUMBER.findall(source.get("title") or ""))
            if source.get("published"):
                numbers.add(str(source["published"])[:4])
        return numbers

    def passages_with(self, number, source_ids):
        """Passage ids in the given sources whose text contains `number` (hint for the model)."""
        return [p["id"] for sid in source_ids for p in self.sources.get(sid, {}).get("passages", [])
                if number in NUMBER.findall(p["text"])]

    def all(self):
        return list(self.sources.values())
