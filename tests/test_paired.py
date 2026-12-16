"""Regression tests for paired ablations, failure handling and accounting."""

import json
from pathlib import Path
import unittest

from agentcontent import adversarial, evaluation, paired
from agentcontent.config import AgentConfig
from agentcontent.llm.base import ModelError
from agentcontent.tools.verify import judge
from agentcontent.workflow import Workflow
from tests.fakes import ScriptedModel
from tests.test_evaluation import EvaluationFixture
from tests.test_verify import LINE, script, store, verdict
from tests.test_workflow import BAD, OK, SCRIPT, profile


class PairedTests(EvaluationFixture, unittest.TestCase):
    def setUp(self):
        # Use the same real snapshot plumbing as the ordinary evaluation.
        super().setUp()
        evaluation.snapshot(self.root / "runs" / "run1", self.root / "tasks")
        self.tasks = evaluation.load_tasks(self.root / "tasks")
        self.dest = self.root / "evaluation"

    def run_pair(self, turns):
        self.model = ScriptedModel(turns)
        return paired.run_paired("fake", self.tasks, AgentConfig(), profile(), self.dest, log=lambda _: None,
                                 model=self.model)

    def test_shared_draft_and_one_writer_call(self):
        first, last = self.run_pair([json.dumps(SCRIPT)] + [OK] * 5)
        self.assertEqual(first["draft_sha256"], paired.fingerprint(last["final_script"]))
        self.assertEqual(first["draft_sha256"], last["draft_sha256"])
        self.assertEqual((first["tokens"], last["tokens"]), (15, 90))
        self.assertEqual(len(self.model.seen), 6)
        self.assertEqual(len(last["edits"]["identical"]), 5)
        with self.assertRaises(FileExistsError):
            self.run_pair([])

    def test_preserve_draft_after_rewrite_and_count_all_retries(self):
        changed = {**SCRIPT, "body": SCRIPT["body"][:-1]}
        turns = [json.dumps(SCRIPT)] + [OK] * 4 + [BAD, "invalid", json.dumps(changed)] + [OK] * 4
        first, last = self.run_pair(turns)
        topic = Path(first["workspace"]) / "topic-1"
        self.assertEqual(len(json.loads((topic / "draft.json").read_text("utf-8"))["body"]), 4)
        self.assertEqual(len(last["final_script"]["body"]), 3)
        self.assertEqual(last["edits"]["unmatched_before"], ["body[3]"])
        self.assertEqual((last["tokens"], last["write_steps"], last["invalid_tool_calls"]), (180, 3, 1))
        self.assertGreaterEqual(last["seconds"], first["seconds"])
        self.assertEqual(last["draft_problems"], 1)

    def test_failed_writer_counts_both_arms_without_inventing_edits(self):
        a, b = self.run_pair(["{}"] * 3)
        self.assertFalse(a["completed"] or b["completed"])
        self.assertEqual((a["tokens"], b["tokens"]), (45, 45))
        self.assertIsNone(b["edits"])
        self.assertIsNone(b["draft_sha256"])

    def test_failed_verification_keeps_history_and_draft(self):
        a, b = self.run_pair(([json.dumps(SCRIPT)] + [BAD] * 5) * 3)
        self.assertTrue(a["completed"])
        self.assertFalse(b["completed"])
        self.assertEqual(b["output_lines"], 0)
        self.assertEqual(b["verify_rounds"], 3)
        self.assertNotIn("final_script", b)

    def test_unmeasured_call_is_not_zero(self):
        def broken(*args):
            raise ModelError("error")
        a, b = self.run_pair([broken])
        self.assertIsNone(a["tokens"])
        self.assertIsNone(b["tokens"])
        self.assertFalse(a["calls"][0]["ok"])

    def test_bad_task_id(self):
        self.tasks[0]["name"] = "../other"
        with self.assertRaises(ValueError):
            self.run_pair([])


class GuardTests(unittest.TestCase):
    def test_missing_citation_is_not_a_judge_pass(self):
        result = evaluation.score(script(LINE), evaluation.store_for({"sources": []}), ScriptedModel([]))
        self.assertIsNone(result["judged_supported"])
        self.assertEqual(result["missing_verdicts"], 1)
        summary = evaluation.summarize([{"model": "m", "completed": True, **result}])[0]
        self.assertIsNone(summary["gate_passed"])
        self.assertIsNone(summary["supported_per_task"])

    def test_quote_must_appear_in_visible_excerpt(self):
        src = store()
        src.sources["S1"]["passages"][0]["text"] = "nội dung " * 200 + "cụm cuối"
        issues = judge(ScriptedModel([verdict("cụm cuối")]), src, script(LINE))
        self.assertEqual(issues[0]["part"], "hook")

    def test_bad_hook_cannot_survive_as_sole_claim(self):
        self.assertIsNone(Workflow._drop_unsupported(script(LINE), [{"part": "hook"}]))

    def test_missing_judge_is_unknown_in_adversarial_counts(self):
        case = {"category": "negation", "static_caught": False, "judge_caught": None}
        row = adversarial.summarize([case, {**case, "static_caught": True}])[0]
        self.assertEqual((row["judged"], row["either_observed"], row["either"]), (0, 1, 1))

    def test_edits_are_one_to_one_and_citation_sensitive(self):
        a = script(LINE)
        b = {**a, "body": [a["hook"], {**a["hook"], "sources": ["S2-P1"]}]}
        delta = paired.match_lines(b, a)
        self.assertEqual(delta["identical"], [["hook", "hook"]])
        self.assertEqual(delta["unmatched_before"], ["body[0]", "body[1]"])
