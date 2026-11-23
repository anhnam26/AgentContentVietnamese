"""Per-run workspace: every artifact of a run lives under runs/agent/<run_id>/."""

from datetime import datetime
import hashlib
import json
from pathlib import Path
from uuid import uuid4


def new_run_id():
    return datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:6]


class Workspace:
    def __init__(self, root, run_id=None):
        self.run_id = run_id or new_run_id()
        self.dir = Path(root) / self.run_id
        self.dir.mkdir(parents=True, exist_ok=True)

    def path(self, relative):
        """Resolve a path inside the run directory; reject escapes such as ../../."""
        target = (self.dir / relative).resolve()
        if not target.is_relative_to(self.dir.resolve()):
            raise ValueError(f"Đường dẫn nằm ngoài thư mục run: {relative}")
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def write_json(self, relative, data):
        path = self.path(relative)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
        return path

    def read_json(self, relative, default=None):
        path = self.path(relative)
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))

    def write_text(self, relative, text):
        path = self.path(relative)
        path.write_text(text, encoding="utf-8")
        return path

    def exists(self, relative):
        return self.path(relative).exists()

    def save_blob(self, text):
        """Store a full tool output that was too long for the context; return its id."""
        blob_id = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
        path = self.path(f"blobs/{blob_id}.txt")
        if not path.exists():
            path.write_text(text, encoding="utf-8")
        return blob_id
