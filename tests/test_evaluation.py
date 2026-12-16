import json
from pathlib import Path
import tempfile
import unittest

from agentcontent import evaluation
from agentcontent.config import AgentConfig
from agentcontent.harness import ToolContext, Workspace
from agentcontent.tools.research import fetch_url
from tests.fakes import ScriptedModel
from tests.test_research_tools import ARTICLE_HTML, FakeWeb
from tests.test_workflow import NOTES, OK, SCRIPT, URL, profile

ALL_SUPPORTED = [OK] * 5


class EvaluationFixture:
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


class EvaluationTests(EvaluationFixture, unittest.TestCase):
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
        model = ScriptedModel([json.dumps(SCRIPT)] + ALL_SUPPORTED)
        rows = evaluation.run_model("fake", tasks, config, profile(), self.root / "eval", log=lambda _: None,
                                    model=model)
        self.assertTrue(rows[0]["completed"], rows[0])
        self.assertEqual(rows[0]["draft_problems"], 0)
        judge = ScriptedModel(ALL_SUPPORTED)
        evaluation.add_scores(rows, tasks, judge, log=lambda _: None)
        self.assertEqual((rows[0]["lines"], rows[0]["judged_supported"]), (5, 1.0))
        summary = evaluation.summarize(rows)
        self.assertEqual(summary[0]["completed"], 1)
        self.assertIn("| fake | 1/1 |", evaluation.markdown(summary, "judge"))

    def test_write_only_ablation_scores_the_draft_without_verify(self):
        evaluation.snapshot(self.root / "runs" / "run1", self.root / "tasks")
        tasks = evaluation.load_tasks(self.root / "tasks")
        model = ScriptedModel([json.dumps(SCRIPT)])  # one Write call, no judge call during the run
        rows = evaluation.run_model("fake", tasks, AgentConfig(), profile(), self.root / "eval",
                                    log=lambda _: None, model=model, verify=False)
        self.assertEqual(rows[0]["model"], "fake" + evaluation.WRITE_ONLY)
        self.assertTrue(rows[0]["completed"])
        self.assertNotIn("draft_problems", rows[0])
        self.assertEqual(rows[0]["final_script"]["title"], SCRIPT["title"])
        self.assertEqual(len(model.seen), 1)

    def test_shared_gate_and_supported_lines_per_task(self):
        evaluation.snapshot(self.root / "runs" / "run1", self.root / "tasks")
        tasks = evaluation.load_tasks(self.root / "tasks")
        rows = [{"model": "m", "task": tasks[0]["name"], "completed": True, "final_script": SCRIPT},
                {"model": "m", "task": tasks[0]["name"], "completed": False}]
        bad = json.dumps({"quote": "", "supported": False, "reason": "sai"})
        evaluation.add_scores(rows, tasks, ScriptedModel([OK] * 4 + [bad]), log=lambda _: None)
        summary = evaluation.summarize(rows)[0]
        self.assertEqual((rows[0]["supported_lines"], rows[0]["all_supported"]), (4, False))
        self.assertEqual((summary["gate_passed"], summary["supported_per_task"]), (0, 2.0))
        self.assertEqual(summary["quote_found"], 1.0)

    def test_failed_write_keeps_stats_from_transcript(self):
        evaluation.snapshot(self.root / "runs" / "run1", self.root / "tasks")
        tasks = evaluation.load_tasks(self.root / "tasks")
        model = ScriptedModel(["không phải JSON"] * 3)
        rows = evaluation.run_model("fake", tasks, AgentConfig(), profile(), self.root / "eval",
                                    log=lambda _: None, model=model)
        self.assertFalse(rows[0]["completed"])
        self.assertEqual((rows[0]["write_steps"], rows[0]["invalid_tool_calls"], rows[0]["tokens"]), (3, 3, 45))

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
