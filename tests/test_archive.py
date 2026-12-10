import importlib.util
from pathlib import Path
import tempfile
import unittest

from agentcontent.archive import Archive, ArchiveError, build_index, iter_parquet_rows, match_query, split_title
from agentcontent.config import AgentConfig
from agentcontent.harness import ToolContext, ToolError, Workspace
from agentcontent.tools import build_registry
from agentcontent.tools.archive import search_archive

ROWS = [
    {"id": "a" * 64, "source": "tuoitre", "category": "Thể thao", "source_path": "x/1.txt",
     "text": "Đội tuyển Việt Nam vô địch AFF Cup 2018\nĐội tuyển Việt Nam đánh bại Malaysia trong trận chung kết "
             "lượt về tại sân Mỹ Đình, giành chức vô địch sau 10 năm chờ đợi."},
    {"id": "b" * 64, "source": "vov", "category": "Kinh tế", "source_path": "x/2.txt",
     "text": "Giá xăng giảm mạnh\nLiên Bộ Công Thương - Tài chính điều chỉnh giá xăng giảm 500 đồng mỗi lít."},
]


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "archive.sqlite"

    def test_split_title_and_query_are_safe(self):
        self.assertEqual(split_title("Tiêu đề\nNội dung")[0], "Tiêu đề")
        self.assertEqual(match_query('giá "xăng" OR (NEAR'), '"giá" OR "xăng" OR "OR" OR "NEAR"')
        with self.assertRaises(ArchiveError):
            match_query("!!")

    def test_index_and_search_ignores_diacritics(self):
        self.assertEqual(build_index(iter(ROWS), self.db, limit=10), 2)
        archive = Archive(self.db)
        self.assertEqual(archive.count(), 2)
        hits = archive.search("vo dich", 5)  # typed without accents, and "đ" folded to "d"
        self.assertEqual([h["source"] for h in hits], ["tuoitre"])
        self.assertIn("Malaysia", hits[0]["text"])
        self.assertEqual(archive.search("đánh bại Malaysia", 5)[0]["title"], "Đội tuyển Việt Nam vô địch AFF Cup 2018")
        archive.close()
        self.assertEqual(build_index(iter(ROWS), self.db, limit=1), 1)  # rebuild replaces the old index

    @unittest.skipUnless(importlib.util.find_spec("pyarrow"), "pyarrow is optional (requirements-optional.txt)")
    def test_reads_parquet_and_skips_short_texts(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        path = Path(self.tmp.name) / "part.parquet"
        pq.write_table(pa.Table.from_pylist(ROWS + [{**ROWS[0], "id": "c", "text": "ngắn"}]), path)
        self.assertEqual([r["id"] for r in iter_parquet_rows([path], min_chars=50)], ["a" * 64, "b" * 64])

    def test_tool_adds_citable_sources_and_registry_gating(self):
        build_index(iter(ROWS), self.db, limit=10)
        config = AgentConfig()
        config.paths.archive_db = str(self.db)
        ctx = ToolContext(workspace=Workspace(self.tmp.name, "run"), config=config)
        result = search_archive(ctx, "giá xăng")
        self.assertTrue(result.ok)
        self.assertIn("(S1-P1)", result.content)
        source = ctx.services["sources"].sources["S1"]
        self.assertEqual(source["domain"], "archive:vov")
        self.assertIn("search_archive", build_registry(self.db).names())
        self.assertNotIn("search_archive", build_registry(Path(self.tmp.name) / "none.sqlite").names())
        ctx.services.pop("archive").close()
        config.paths.archive_db = str(Path(self.tmp.name) / "none.sqlite")
        with self.assertRaises(ToolError):
            search_archive(ToolContext(workspace=ctx.workspace, config=config), "xăng")


if __name__ == "__main__":
    unittest.main()
