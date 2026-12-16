import json
import tempfile
import unittest
from unittest.mock import patch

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
OK = json.dumps({"quote": "Bão số 3", "supported": True, "reason": ""})  # one judge verdict per sourced line
BAD = json.dumps({"quote": "", "supported": False, "reason": "sai"})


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

    def assert_local_export(self, mode):
        session, _ = self.session([])
        session.profile.publish.mode = mode
        ws = session.workspace
        ws.write_json("verified.json", {"script": SCRIPT})
        ws.path("video.mp4").write_bytes(b"local test fixture")
        with patch("agentcontent.tools.publish.tiktok_token") as token:
            result = Workflow(session).publish(ws, {})
        self.assertEqual(result["mode"], "export")
        self.assertTrue(ws.exists("export/video.mp4"))
        self.assertNotIn("tiktok", result)
        token.assert_not_called()

    def test_local_export_does_not_refresh_external_token(self):
        self.assert_local_export("export")

    def test_denied_draft_does_not_refresh_external_token(self):
        self.assert_local_export("draft")

    def test_banned_hits(self):
        self.assertEqual(banned_hits("Kèo cá cược bóng đá", ["cá cược"]), ["cá cược"])
        self.assertEqual(banned_hits("Giá vàng", ["cá cược"]), [])

    def test_tidy_script_drops_repeated_hook_and_fixes_hashtags(self):
        script = json.loads(json.dumps(SCRIPT))
        script["body"].insert(0, dict(script["hook"]))
        script["hashtags"] = ["#bao", "bao", "# quang ninh", "#", "#giahong"]
        tidy = tidy_script(script, keep_tags=["#tintuc"])
        self.assertEqual(tidy["body"], SCRIPT["body"])
        self.assertEqual(tidy["hashtags"], ["#tintuc", "#bao", "#quangninh"])
        short = dict(script, body=script["body"][:3])
        self.assertEqual(len(tidy_script(short)["body"]), 3)  # never below the minimum

    def test_research_write_verify(self):
        turns = [call("fetch_url", {"url": URL, "focus": "bão"})]
        turns += [call("save_note", {"claim": claim, "passage_ids": [pid]}) for claim, pid in NOTES]
        turns += [call("finish", {"summary": "Bão số 3 đổ bộ Quảng Ninh, hàng chục nghìn người sơ tán.",
                                  "key_points": ["đổ bộ", "sơ tán"]}),
                  json.dumps(SCRIPT)] + [OK] * 5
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

    def test_rewrite_is_not_pushed_to_pad_length(self):
        short = {**SCRIPT, "hook": {"text": "Bão đổ bộ Quảng Ninh.", "sources": []}, "cta": "",
                 "body": [{"text": "Chuyến bay bị hủy.", "sources": ["S1-P1"]}] * 3}
        session, model = self.session([json.dumps(short)] * 2)
        self._ready_for_write(session)
        from agentcontent.harness import Workspace
        workflow, workspace = Workflow(session, topic="bão"), Workspace(session.workspace.dir, "topic-1")
        _, stats = workflow._write_agent_run(workspace, {"query": "bão", "angle": "bão"}, ["body[0]: sai"], SCRIPT)
        self.assertEqual(stats["status"], "finished", stats["error"])
        self.assertIn("không thêm dữ kiện mới", model.seen[0]["messages"][1]["content"])
        with self.assertRaises(Exception):
            workflow._write_agent_run(workspace, {"query": "bão", "angle": "bão"})  # a first draft must use notes

    def test_static_only_fallback_discloses_unchecked_claims(self):
        from agentcontent.harness import Workspace
        session, model = self.session([])
        topic = self._ready_for_write(session)
        ws = Workspace(session.workspace.dir, "topic-1")
        bad = json.loads(json.dumps(SCRIPT))
        bad["hook"]["text"] = "Bão số 77 vừa đổ bộ vào Quảng Ninh."
        ws.write_json("script.json", bad)
        info = Workflow(session).verify(ws, {"query":"bão","angle":"bão"}, rounds=0)
        self.assertEqual(info["selected_round"], 0)
        self.assertEqual(info["script"]["hook"], SCRIPT["body"][0])
        self.assertTrue(info["judge_incomplete"])
        self.assertEqual(info["unchecked_sourced_lines"], ["hook","body[0]","body[1]","body[2]"])
        self.assertEqual(ws.read_json("judge_trace.json"),[{"round":0,"judge_attempted":False,"verdicts":[]}])
        self.assertEqual(model.seen, [])
        self.assertTrue((topic / "verify_attempts.json").exists())

    def test_approved_duplicate_does_not_mask_missing_verdict(self):
        from agentcontent.harness import Workspace
        session, _ = self.session([OK,OK,"{","{",OK,OK])
        self._ready_for_write(session)
        ws = Workspace(session.workspace.dir, "topic-1")
        copy = json.loads(json.dumps(SCRIPT))
        copy["body"][1] = copy["body"][0]
        ws.write_json("script.json", copy)
        info = Workflow(session).verify(ws, {"query":"bão","angle":"bão"})
        self.assertEqual(info["unchecked_sourced_lines"], ["body[1]"])
        self.assertTrue(info["judge_incomplete"])

    def test_judge_trace_identifies_selected_round(self):
        session, _ = self.session([json.dumps(SCRIPT)] + [OK] * 4 + [BAD] +
                                  [json.dumps(SCRIPT)] + [OK] * 5)
        topic = self._ready_for_write(session)
        Workflow(session, topic="bão").run(start="write", until="verify")
        verified = json.loads((topic / "verified.json").read_text(encoding="utf-8"))
        trace = json.loads((topic / "judge_trace.json").read_text(encoding="utf-8"))
        self.assertEqual(verified["selected_round"], 1)
        self.assertFalse(verified["judge_incomplete"])
        self.assertEqual(verified["unchecked_sourced_lines"], [])
        self.assertEqual([len(row["verdicts"]) for row in trace], [5, 5])
        self.assertEqual(trace[0]["verdicts"][-1]["reason"], "sai")

    def test_explicit_types_only_by_request(self):
        from agentcontent.workflow import SCRIPT_TYPES
        session, model = self.session([json.dumps(SCRIPT)] * 2)
        self._ready_for_write(session)
        flow = Workflow(session, topic="bão")
        flow.run(start="write", until="write")
        self.assertNotIn(SCRIPT_TYPES, model.seen[0]["messages"][0]["content"])
        self.config.harness.explicit_script_types = True
        flow.run(start="write", until="write")
        self.assertTrue(model.seen[1]["messages"][0]["content"].endswith(SCRIPT_TYPES))

    def test_cta_with_unattested_number_is_excluded(self):
        copy = {**SCRIPT, "cta":"Nhấn 122 để cập nhật."}
        self.assertFalse(Workflow._drop_unsupported(copy, [{"part":"cta"}])["cta"])

    def test_judge_retries_truncated_json(self):
        truncated = '{"quote": "Bão số 3", "supp'
        session, model = self.session([json.dumps(SCRIPT), truncated] + [OK] * 5)
        topic = self._ready_for_write(session)
        Workflow(session, topic="bão").run(start="write", until="verify")
        verified = json.loads((topic / "verified.json").read_text(encoding="utf-8"))
        self.assertEqual(verified["checks"], [{"attempt": 0, "problems": []}])
        self.assertEqual(len(model.seen), 7)

    def test_judge_failure_does_not_trigger_rewrites(self):
        session, model = self.session([json.dumps(SCRIPT)] + ["{"] * 10)
        topic = self._ready_for_write(session)
        Workflow(session, topic="bão").run(start="write", until="verify")
        verified = json.loads((topic / "verified.json").read_text(encoding="utf-8"))
        self.assertEqual(len(verified["checks"]), 1)
        self.assertEqual({p["part"] for p in verified["checks"][0]["problems"]}, {"judge"})
        self.assertEqual(len(verified["script"]["body"]), 4)
        self.assertEqual(len(model.seen), 11)  # one write, two judge attempts per line, no rewrite

    def test_verify_keeps_the_round_with_most_verified_speech(self):
        first = [json.dumps(SCRIPT)] + [OK] * 4 + [BAD]
        worse = [json.dumps(SCRIPT)] + [OK] * 3 + [BAD] * 2  # rewrites broke another line
        session, _ = self.session(first + worse * 2)
        topic = self._ready_for_write(session)
        Workflow(session, topic="bão").run(start="write", until="verify")
        verified = json.loads((topic / "verified.json").read_text(encoding="utf-8"))
        self.assertEqual([line["text"] for line in verified["script"]["body"]],
                         [line["text"] for line in SCRIPT["body"][:3]])

    def test_unsupported_lines_are_rewritten_then_dropped(self):
        round_ = [json.dumps(SCRIPT)] + [OK] * 4 + [BAD]  # the last body line is never supported
        session, _ = self.session(round_ * 3)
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
        stats = json.loads((topic / "script.json").read_text(encoding="utf-8"))["stats"]
        self.assertEqual(stats["steps"], 3)  # the draft plus two rewrites


if __name__ == "__main__":
    unittest.main()
