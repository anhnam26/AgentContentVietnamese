import json
import tempfile
import unittest

from agentcontent.config import AgentConfig, CreatorProfile
from agentcontent.session import open_session
from agentcontent.workflow import Workflow, banned_hits, tidy_script
from tests.fakes import ScriptedModel, call
from tests.test_research_tools import ARTICLE_HTML, FakeWeb

URL = "https://vnexpress.net/bao-so-3.html"
NOTES = [
    ("Bão số 3 đổ bộ vào Quảng Ninh lúc 10h sáng nay với sức gió mạnh cấp 12", "S1-P1"),
    ("Hơn 50.000 người dân ven biển đã được sơ tán đến nơi an toàn", "S1-P1"),
    ("Các chuyến bay đến sân bay Vân Đồn bị hủy trong ngày", "S1-P1"),
    ("Nhiều tàu thuyền đã vào nơi tránh trú an toàn", "S1-P1"),
]
SCRIPT = {
    "title": "Bão số 3 đổ bộ Quảng Ninh",
    "hook": {"text": "Bão số 3 vừa đổ bộ vào Quảng Ninh với sức gió mạnh cấp 12.", "sources": ["S1-P1"]},
    "body": [
        {"text": "Bão số 3 đổ bộ vào Quảng Ninh lúc 10h sáng nay, gió giật cấp 14.", "sources": ["S1-P1"]},
        {"text": "Hơn 50.000 người dân ven biển đã được sơ tán đến nơi an toàn trước khi bão vào bờ.",
         "sources": ["S1-P1"]},
        {"text": "Các chuyến bay đến sân bay Vân Đồn bị hủy trong ngày.", "sources": ["S1-P1"]},
        {"text": "Nhiều tàu thuyền đã vào nơi tránh trú an toàn theo báo cáo của tỉnh.", "sources": ["S1-P1"]},
    ],
    "cta": "Theo dõi kênh để cập nhật tin bão mới nhất nhé.",
    "caption": "Bão số 3 đổ bộ Quảng Ninh.",
    "hashtags": ["#bao", "#tintuc"],
}


def profile():
    value = CreatorProfile()
    value.content.min_sources = 1
    value.content.min_domains = 1
    value.content.min_seconds = 10
    value.content.max_seconds = 40
    value.content.banned_topics = ["cá cược"]
    return value


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = AgentConfig()
        self.config.paths.runs = self.tmp.name

    def session(self, turns):
        model = ScriptedModel(turns)
        session = open_session("r1", interactive=False, verbose=False, model=model, config=self.config,
                               profile=profile(), services={"web": FakeWeb({URL: ARTICLE_HTML})})
        return session, model

    def test_banned_hits(self):
        self.assertEqual(banned_hits("Kèo cá cược bóng đá", ["cá cược"]), ["cá cược"])
        self.assertEqual(banned_hits("Giá vàng", ["cá cược"]), [])

    def test_tidy_script_drops_repeated_hook_and_fixes_hashtags(self):
        script = json.loads(json.dumps(SCRIPT))
        script["body"].insert(0, dict(script["hook"]))
        script["hashtags"] = ["#bao", "bao", "# tin tuc", "#"]
        tidy = tidy_script(script)
        self.assertEqual(tidy["body"], SCRIPT["body"])
        self.assertEqual(tidy["hashtags"], ["#bao", "#tintuc"])
        short = dict(script, body=script["body"][:3])
        self.assertEqual(len(tidy_script(short)["body"]), 3)  # never below the minimum

    def test_research_write_verify(self):
        turns = [call("fetch_url", {"url": URL, "focus": "bão"})]
        turns += [call("save_note", {"claim": claim, "passage_ids": [pid]}) for claim, pid in NOTES]
        turns += [call("finish", {"summary": "Bão số 3 đổ bộ Quảng Ninh, hàng chục nghìn người sơ tán.",
                                  "key_points": ["đổ bộ", "sơ tán"]}),
                  json.dumps(SCRIPT),
                  json.dumps({"supported": [1, 2, 3, 4, 5], "problems": []})]
        session, model = self.session(turns)
        results = Workflow(session, topic="bão số 3").run(until="verify")
        self.assertEqual(results[0]["status"], "ok", results)
        topic = session.workspace.dir / "topic-1"
        self.assertTrue((topic / "research.json").exists())
        verified = json.loads((topic / "verified.json").read_text(encoding="utf-8"))
        self.assertEqual(len(verified["script"]["body"]), 4)
        self.assertGreater(verified["estimated_seconds"], 10)
        self.assertIsNotNone(model.seen[-1]["schema"])  # judge call used JSON schema

    def test_research_gate_rejects_too_few_notes(self):
        turns = [call("fetch_url", {"url": URL}), call("finish", {"summary": "Bão số 3 đổ bộ Quảng Ninh hôm nay.",
                                                                    "key_points": ["a", "b"]})]
        session, model = self.session(turns)
        results = Workflow(session, topic="bão số 3").run(until="verify")
        self.assertEqual(results[0]["status"], "failed")
        self.assertIn("ghi chú", model.seen[2]["messages"][-1]["content"])

    def test_research_out_of_steps_with_enough_notes_builds_summary(self):
        turns = [call("fetch_url", {"url": URL})]
        turns += [call("save_note", {"claim": claim, "passage_ids": [pid]}) for claim, pid in NOTES]
        turns += [call("read_notes")] * 40  # never calls finish
        session, _ = self.session(turns)
        self.config.harness.max_steps = 6
        workflow = Workflow(session, topic="bão số 3")
        from agentcontent.harness import Workspace
        output = workflow.research(Workspace(session.workspace.dir, "topic-1"), {"query": "bão số 3", "angle": "bão"})
        self.assertTrue(output["auto_summary"])
        self.assertEqual(len(output["key_points"]), 4)

    def test_write_passes_line_problems_on_to_verify(self):
        bad = json.loads(json.dumps(SCRIPT))
        bad["body"][1]["text"] = "Hơn 99.000 người dân ven biển đã được sơ tán đến nơi an toàn trước khi bão vào bờ."
        session, _ = self.session([json.dumps(bad)] * 3)
        topic = session.workspace.dir / "topic-1"
        topic.mkdir(parents=True)
        (topic / "research.json").write_text('{"summary": "s", "key_points": []}', encoding="utf-8")
        from agentcontent.harness import Workspace
        from agentcontent.tools.research import fetch_url
        fetch_url(session.context(Workspace(session.workspace.dir, "topic-1")), URL)
        output = Workflow(session, topic="bão").write(Workspace(session.workspace.dir, "topic-1"), {"query": "bão",
                                                                                                  "angle": "bão"})
        self.assertEqual(output["stats"]["status"], "finished_with_issues")
        self.assertIn("99.000", output["stats"]["error"])

    def test_resume_skips_finished_phases(self):
        session, _ = self.session([])
        topic = session.workspace.dir / "topic-1"
        topic.mkdir(parents=True)
        for name in ("research.json", "script.json", "verified.json"):
            (topic / name).write_text("{}", encoding="utf-8")
        (session.workspace.dir / "topics.json").write_text(json.dumps({"topics": [
            {"query": "x", "angle": "x"}]}), encoding="utf-8")
        results = Workflow(session).run(until="verify")
        self.assertEqual(results[0]["status"], "ok")

    def _ready_for_write(self, session):
        topic = session.workspace.dir / "topic-1"
        topic.mkdir(parents=True)
        (topic / "research.json").write_text('{"summary": "s", "key_points": []}', encoding="utf-8")
        from agentcontent.harness import Workspace
        from agentcontent.tools.research import fetch_url
        fetch_url(session.context(Workspace(session.workspace.dir, "topic-1")), URL)
        return topic

    def test_judge_retries_truncated_json(self):
        truncated = '{"supported": [1, 2], "problems": [{"number": 3, "reas'
        session, model = self.session([json.dumps(SCRIPT), truncated, json.dumps({"supported": [1, 2, 3, 4, 5],
                                                                                   "problems": []})])
        topic = self._ready_for_write(session)
        Workflow(session, topic="bão").run(start="write", until="verify")
        verified = json.loads((topic / "verified.json").read_text(encoding="utf-8"))
        self.assertEqual(verified["checks"], [{"attempt": 0, "problems": []}])
        self.assertEqual(len(model.seen), 3)

    def test_judge_failure_does_not_trigger_rewrites(self):
        session, model = self.session([json.dumps(SCRIPT), "{", "{"])
        topic = self._ready_for_write(session)
        Workflow(session, topic="bão").run(start="write", until="verify")
        verified = json.loads((topic / "verified.json").read_text(encoding="utf-8"))
        self.assertEqual(len(verified["checks"]), 1)
        self.assertEqual(verified["checks"][0]["problems"][0]["part"], "judge")
        self.assertEqual(len(verified["script"]["body"]), 4)
        self.assertEqual(len(model.seen), 3)  # one write, two judge attempts, no rewrite

    def test_unsupported_lines_are_rewritten_then_dropped(self):
        bad = json.dumps({"supported": [1, 2, 3, 4], "problems": [{"number": 5, "reason": "sai"}]})
        session, _ = self.session([json.dumps(SCRIPT), bad, json.dumps(SCRIPT), bad, json.dumps(SCRIPT), bad])
        topic = session.workspace.dir / "topic-1"
        topic.mkdir(parents=True)
        (topic / "research.json").write_text('{"summary": "s", "key_points": []}', encoding="utf-8")
        session.services["web"].pages[URL] = ARTICLE_HTML
        from agentcontent.harness import Workspace
        from agentcontent.tools.research import fetch_url
        ctx = session.context(Workspace(session.workspace.dir, "topic-1"))
        fetch_url(ctx, URL)
        workflow = Workflow(session, topic="bão")
        workflow.run(start="write", until="verify")
        verified = json.loads((topic / "verified.json").read_text(encoding="utf-8"))
        self.assertEqual(len(verified["script"]["body"]), 3)
        self.assertEqual(len(verified["checks"]), 3)


if __name__ == "__main__":
    unittest.main()
