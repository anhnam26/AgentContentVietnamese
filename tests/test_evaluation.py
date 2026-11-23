import json
from pathlib import Path
import tempfile
import unittest

from agentcontent import evaluation
from agentcontent.config import AgentConfig
from agentcontent.harness import ToolContext, Workspace
from agentcontent.tools.research import fetch_url
from tests.fakes import ScriptedModel, call
from tests.test_research_tools import ARTICLE_HTML, FakeWeb
from tests.test_workflow import NOTES, SCRIPT, URL, profile

ALL_SUPPORTED = json.dumps({"supported": [1, 2, 3, 4, 5], "problems": []})


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        # A finished research phase, as a real run leaves it.
        topic = Workspace(root / "runs" / "run1", "topic-1")
        ctx = ToolContext(workspace=topic, services={"web": FakeWeb({URL: ARTICLE_HTML})})
        fetch_url(ctx, URL)
        topic.write_json("topic.json", {"query": "bão số 3", "angle": "bão đổ bộ"})
        topic.write_json("research.json", {"summary": "Bão số 3 đổ bộ.", "key_points": []})
        topic.write_json("notes.json", [{"id": f"N{i}", "claim": c, "passage_ids": [p], "kind": "fact"}
                                        for i, (c, p) in enumerate(NOTES, 1)])
        self.root = root

    def test_snapshot_round_trip(self):
        written = evaluation.snapshot(self.root / "runs" / "run1", self.root / "tasks")
        self.assertEqual([p.name for p in written], ["run1-topic-1.json"])
        task = evaluation.load_tasks(self.root / "tasks")[0]
        self.assertEqual(task["topic"]["query"], "bão số 3")
        self.assertEqual(len(task["notes"]), 4)

    def test_model_run_scores_and_summary(self):
        evaluation.snapshot(self.root / "runs" / "run1", self.root / "tasks")
        tasks = evaluation.load_tasks(self.root / "tasks")
        config = AgentConfig()
        model = ScriptedModel([call("finish", SCRIPT), ALL_SUPPORTED])
        rows = evaluation.run_model("fake", tasks, config, profile(), self.root / "eval", log=lambda _: None,
                                    model=model)
        self.assertTrue(rows[0]["completed"], rows[0])
        self.assertEqual(rows[0]["draft_problems"], 0)
        judge = ScriptedModel([ALL_SUPPORTED])
        evaluation.add_scores(rows, tasks, judge, log=lambda _: None)
        self.assertEqual((rows[0]["lines"], rows[0]["judged_supported"]), (5, 1.0))
        summary = evaluation.summarize(rows)
        self.assertEqual(summary[0]["completed"], 1)
        self.assertIn("| fake | 1/1 |", evaluation.markdown(summary, "judge"))

    def test_offline_web_blocks_new_pages(self):
        with self.assertRaises(Exception):
            evaluation.OfflineWeb().article("https://example.com")

    def test_baseline_text_is_cited_to_best_passage_and_scored(self):
        evaluation.snapshot(self.root / "runs" / "run1", self.root / "tasks")
        task = evaluation.load_tasks(self.root / "tasks")[0]
        store = evaluation.store_for(task)
        text = ("Hơn 50.000 người dân ven biển đã được sơ tán đến nơi an toàn. "
                "Ca sĩ nổi tiếng vừa ra mắt album mới với 12 bài hát tại Hà Nội. Ngắn.")
        script = evaluation.cite_sentences(text, store)
        self.assertEqual(len(script["body"]), 1)  # the 1-word sentence is skipped
        self.assertEqual(script["hook"]["sources"], ["S1-P1"])
        scores = evaluation.score(script, store)
        self.assertEqual(scores["lines"], 2)
        self.assertEqual(scores["static_supported"], 0.5)


if __name__ == "__main__":
    unittest.main()
