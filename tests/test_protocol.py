"""Check experimental interfaces without a network, a model download or torch."""
from contextlib import redirect_stdout
import io
import json
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agentcontent import baseline, cli, evaluation
from agentcontent.__main__ import main
from agentcontent.config import AgentConfig
from agentcontent.sources import SourceStore
from agentcontent.web import WebError
from research.research_gate import Frozen, measure
from tests.fakes import ScriptedModel
from tests.test_evaluation import EvaluationFixture
from tests.test_workflow import SCRIPT, OK, profile


class GateTests(unittest.TestCase):
    def setUp(self):
        self.sources = [{"url":f"https://{n}.invalid/a", "title":"Học bổng",
                         "paragraphs":["Cơ hội học bổng dành cho sinh viên năm cuối tại Hà Nội."]}
                        for n in ["a","b","c"]]
        self.cache = Frozen({x["url"]:x for x in self.sources})

    def test_frozen_sources_match_only(self):
        self.assertEqual(self.cache.article("https://b.invalid/a"),self.sources[1])
        self.assertEqual(self.cache.search(None,"bất kỳ").content.count("https://"),3)
        with self.assertRaises(WebError):
            self.cache.article("https://z.invalid/")
        with self.assertRaises(WebError):
            self.cache.get("https://z.invalid/")

    def test_adequate_notes_and_source_diversity(self):
        store=SourceStore()
        for item in self.sources:
            store.add(item)
        notes=[{"claim":claim,"passage_ids":[pid]} for claim,pid in [
            ("Cơ hội học bổng dành cho sinh viên","S1-P1"),
            ("Sinh viên năm cuối tại Hà Nội","S1-P1"),
            ("Cơ hội học bổng dành cho sinh viên năm cuối","S2-P1"),
            ("Học bổng dành cho sinh viên năm cuối tại Hà Nội","S3-P1")]]
        self.assertFalse(measure(notes[:-1],store)["pass"])
        self.assertTrue(measure(notes,store)["pass"])
        self.assertEqual(measure(notes,store)["exact_substrings"],4)
        notes[3]["passage_ids"]=["S1-P1"]
        self.assertFalse(measure(notes,store)["pass"])


class BaselineTests(unittest.TestCase):
    def test_first_four_notes_only(self):
        notes=[{"claim":"Dữ kiện "+str(i)+"."} for i in range(6)]
        self.assertEqual(baseline.news_prompt({"query":"Tin"}, notes),
                         "Tin\nDữ kiện 0. Dữ kiện 1. Dữ kiện 2. Dữ kiện 3.\n")

    def test_missing_weights_are_explicit(self):
        with tempfile.TemporaryDirectory() as d, self.assertRaises(baseline.BaselineError):
            baseline.BaselineModel(d)

    def test_adapter_call_is_seeded_and_counts_only_generated_tokens(self):
        model=baseline.BaselineModel.__new__(baseline.BaselineModel)
        model.model=object()
        model.tokenizer=SimpleNamespace(encode=lambda text,out_type:[7,8,9])
        model.precision="fp32"
        captured=[]
        def generate(*args):
            captured.append(args)
            return {"text":"Một bản tin."}
        model._generate=generate
        out=model.complete("Hôm nay")
        self.assertEqual(out["tokens"],3)
        self.assertEqual(captured[0][2:],("Hôm nay",220,0.7,50,0.9,20261123,"fp32"))


class PairedCLITests(EvaluationFixture,unittest.TestCase):
    def test_with_real_cli_and_fake_model(self):
        cfg=AgentConfig()
        cfg.paths.eval_tasks=str(self.root/"task")
        cfg.paths.eval_runs=str(self.root/"results")
        evaluation.snapshot(self.root/"runs"/"run1",self.root/"task")

        class Local(ScriptedModel):
            def ensure_ready(self):
                pass

            def unload(self):
                pass
        writer=Local([json.dumps(SCRIPT)]+[OK]*5)
        judge=Local([OK]*10)
        with (patch.object(cli,"load_agent_config",return_value=cfg),
              patch("agentcontent.config.load_profile",return_value=profile()),
              patch("agentcontent.paired.create_model",return_value=writer),
              patch("agentcontent.llm.create_model",return_value=judge),
              redirect_stdout(io.StringIO())):
            code=main(["eval","--models","fake","--ablation"])
        self.assertEqual(code,0)
        result=json.loads(next((self.root/"results").glob("*/report.json")).read_text(encoding="utf-8"))
        self.assertTrue(result["paired"])
        self.assertEqual([r["tokens"] for r in result["rows"]],[15,90])
        self.assertEqual(len(judge.seen),10)
        for side in result["rows"]:
            self.assertEqual(side["draft_sha256"],result["rows"][0]["draft_sha256"])
            self.assertTrue(side["all_supported"])
            self.assertEqual(side["supported_lines"],5)

    def test_110m_completion_can_have_no_citations(self):
        script=evaluation.cite_sentences("Một câu ngoài dữ liệu không có nguồn phù hợp.",SourceStore())
        report=evaluation.score(script,SourceStore(),ScriptedModel([]))
        self.assertEqual(report["lines"],0)
        self.assertFalse(report["all_supported"])
