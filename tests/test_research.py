"""Measurement regressions. Offline, no weights or archived news required."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from agentcontent.config import load_agent_config
from agentcontent.paired import fingerprint
from agentcontent.tools.verify import strip_citation_echo, static_check
from research.corpus import check_offsets, split_for
from research.design import corrupt
from research.experiment import initial_script
from research.results import edits, paired_interval, rejection_flags, drop_only, descriptive
from research.retention import hit, compare
from research.review import agreement, evaluate_submissions, render
from research.score import blinded
from research.training import count_parameters, chart, log_rows
from tests.fakes import ScriptedModel
from tests.test_verify import script, store, LINE
from tests.test_workflow import SCRIPT, profile


class CitationTests(unittest.TestCase):
    def test_remove_only_structured_resolved_echo(self):
        given = script(LINE + " (S1-P1)")
        changed, parts = strip_citation_echo(store(), given)
        self.assertEqual(parts, ["hook"])
        self.assertEqual(changed, script(LINE))
        self.assertEqual(strip_citation_echo(store(), changed), (changed, []))
        self.assertTrue(given["hook"]["text"].endswith("(S1-P1)"))

    def test_keep_unmatched_citation_or_genuine_parenthesis(self):
        for value in [LINE + " (S2-P1)", LINE + " (S1-P1, S1-P1)", LINE + " (12%)", LINE + " (S1-P1) cuối", "(S1-P1)"]:
            self.assertEqual(strip_citation_echo(store(), script(value)), (script(value), []))
        invalid = script(LINE + " (S1-P5)")
        invalid["hook"]["sources"] = ["S1-P5"]
        self.assertEqual(strip_citation_echo(store(), invalid), (invalid, []))

    def test_preserve_numeric_error(self):
        changed, _ = strip_citation_echo(store(), script(LINE.replace("1.250", "2.555") + " (S1-P1)"))
        self.assertIn("2.555", static_check(store(), changed)[0]["reason"])

    def test_opt_in_requires_boolean(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "a.toml"
            p.write_text('[harness]\nstrip_citation_echo="false"',encoding="utf-8")
            with self.assertRaises(ValueError):
                load_agent_config(p)
            p.write_text('[harness]\nstrip_citation_echo=true',encoding="utf-8")
            self.assertTrue(load_agent_config(p).harness.strip_citation_echo)
            p.write_text('[harness]\nexplicit_script_types=1', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_agent_config(p)


class DataAuditTests(unittest.TestCase):
    def test_contiguous_offsets_count_eos(self):
        off = {"id":["a","b"],"start":[0,5],"end":[5,9]}
        self.assertEqual(check_offsets(["a","b"], off, 9), [5,4])
        for broken in [{"start":[1,5]},{"start":[0,4]},{"start":[0,6]},{"end":[5,8]},
                       {"id":["b","a"]},{"end":[5,5]},{"start":[0]}]:
            with self.assertRaises(ValueError):
                check_offsets(["a","b"],{**off,**broken},9)

    def test_split_by_id_is_order_invariant(self):
        ids = list(map(str,range(3000)))
        self.assertEqual([split_for(k) for k in ids],list(reversed([split_for(k) for k in reversed(ids)])))
        self.assertEqual(set(map(split_for,ids)),{"train","validation"})

    def test_corruption_modifies_one_note_only(self):
        row = {"name":"archive-00","sources":[{"passages":[{"text":"Đến năm 2020 có 123 bàn."}]}],
               "topic":{"query":"Sân bóng"},"notes":[{"id":"N1","claim":"Năm 2020 có 123 bàn.","passage_ids":["S1-P1"]}]}
        before = deepcopy(row)
        new = corrupt(row)
        self.assertEqual(new["intervention"]["from"],"123")
        self.assertEqual(row,before)
        self.assertEqual(new["sources"],row["sources"])
        self.assertIn("2020",new["notes"][0]["claim"])

    def test_param_count_tied_only(self):
        conf = {"num_layers":12,"hidden_size":768,"intermediate_size":2048,"vocab_size":32000,"tie_word_embeddings":True}
        self.assertEqual(count_parameters(conf),109529856)
        with self.assertRaises(ValueError):
            count_parameters({**conf,"tie_word_embeddings":False})

    def test_log_chart_does_not_invent_series(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t)/"sample"
            p.write_text('{"event":"train","global_step":4,"loss":2.7}\n{"event":"checkpoint"}',encoding="utf-8")
            self.assertEqual(chart(p,Path(t)),{"train":1})
            self.assertEqual((Path(t)/"loss.svg").read_text(encoding="utf-8").count("<circle"),1)
            p.write_text('{"event":"train","global_step":-4,"loss":2.5}',encoding="utf-8")
            with self.assertRaises(ValueError):
                log_rows(p)


class RatingTests(unittest.TestCase):
    def setUp(self):
        self.pool={"x":{"text":"A"},"y":{"text":"B"}}
        self.mapping={"T1-W-00":"x","T1-W-01":"y","T1-V-00":"x"}
        self.a={"batch":fingerprint(self.pool),"form":"A","answers":{"x":{"label":"F","note":"đủ"},
                                                                    "y":{"label":"U","note":"thiếu"}}}
        self.b=deepcopy(self.a)
        self.b["form"]="B"
        self.b["answers"]["y"]["label"]="C"

    def test_nominal_agreement(self):
        stats=agreement(dict(enumerate("FFPU")),dict(enumerate("FPCU")))
        self.assertAlmostEqual(stats["agreement"],.5)
        self.assertAlmostEqual(stats["expected"],.25)
        self.assertAlmostEqual(stats["cohen_kappa"],1/3)
        self.assertEqual(stats["disagreements"],[1,2])
        self.assertEqual(sum(map(sum,stats["matrix"])),4)

    def test_all_one_class_undefined(self):
        self.assertIsNone(agreement({"a":"F"},{"a":"F"})["cohen_kappa"])

    def test_disputes_preserve_pre_consensus(self):
        result=evaluate_submissions(self.b,self.a,self.pool,self.mapping)
        self.assertAlmostEqual(result["unique"]["agreement"],.5)
        self.assertEqual(result["by_condition"]["V"]["agreement"],1)
        self.assertEqual(result["dispute_log"][0]["unit"],"y")
        self.assertIsNone(result["dispute_log"][0]["consensus"])

    def test_invalid_submissions(self):
        for key,wrong in [("form","A"),("batch","bad"),("answers",{})]:
            with self.assertRaises(ValueError):
                evaluate_submissions(self.a,{**self.b,key:wrong},self.pool,self.mapping)
        self.b["answers"]["y"]["note"]=" "
        with self.assertRaises(ValueError):
            evaluate_submissions(self.a,self.b,self.pool,self.mapping)

    def test_escape_embedded_html(self):
        self.pool["x"]["text"]="</script><img>"
        with tempfile.TemporaryDirectory() as t:
            render(Path(t),self.pool,self.mapping)
            for name in ["Phieu_A.html","Phieu_B.html","Doi_chieu.html"]:
                page=(Path(t)/name).read_text(encoding="utf-8")
                self.assertNotIn("</script><img>",page)
                self.assertNotIn("@REVIEW@",page)

    def test_blind_judge_retries_malformed_response(self):
        model=ScriptedModel(["{}",json.dumps({"label":"P","reason":"thiếu mốc"})])
        self.assertEqual(blinded(model,{"câu":"abc"})["label"],"P")
        self.assertEqual(len(model.seen),2)

    def test_blind_judge_abstention(self):
        self.assertIsNone(blinded(ScriptedModel(["invalid","{}"]),{})["label"])

    def test_missing_judge_and_static_rejection(self):
        data={"id":"id","static":True}
        stats=rejection_flags(data,{}, {})
        self.assertIsNone(stats["guard"])
        self.assertIsNone(stats["llama"])
        self.assertTrue(stats["combined"])

    def test_nonempty_bad_quote_distinct_from_raw(self):
        qwen={"id":{"label":"reject","raw":True}}
        stats=rejection_flags({"id":"id","static":False},qwen,{"id":{"label":"F"}})
        self.assertFalse(stats["raw"])
        self.assertTrue(stats["guard"])
        self.assertTrue(stats["combined"])
        self.assertFalse(stats["llama"])


class ComparisonTests(unittest.TestCase):
    def test_descriptive_missing_versus_zero(self):
        self.assertEqual(descriptive([1,None,3,0])["n"],3)
        self.assertIsNone(descriptive([None])["sum"])

    def test_bootstrap_clusters_tasks(self):
        rows=[{"task":"a","gain":1},{"task":"a","gain":1},{"task":"b","gain":-1}]
        result=paired_interval(rows,lambda r:r["gain"],2000)
        self.assertEqual(result["tasks"],2)
        self.assertEqual(result["task_mean_delta"],0)
        self.assertEqual(result["percentile_95"],[-1,1])

    def test_schema_error_is_not_a_draft(self):
        self.assertIsNone(initial_script('{"hook":"just a string"}',profile()))
        self.assertTrue(initial_script(json.dumps(SCRIPT),profile()))

    def test_blocked_not_deletion(self):
        self.assertIsNone(edits(SCRIPT,None))
        changed={**SCRIPT,"body":SCRIPT["body"][:-1]}
        self.assertEqual(edits(SCRIPT,changed)["removed"],["body[3]"])

    def test_revision_distinct_from_new_line(self):
        result=edits(script("Có 12 người đến chợ."),script("Có 10 người đến chợ."))
        self.assertEqual(len(result["revised"]),1)
        self.assertEqual(edits(script("Câu cũ."),script("Thông tin khác."))["added"],["hook"])

    def test_anchor_boundaries_citations_and_losses(self):
        self.assertFalse(hit("1.500 đồng","500 đồng"))
        self.assertTrue(hit("Năm nay có 10 đội nữ.","năm nay|10 đội~mười đội"))
        w=script("Năm nay có 10 đội nữ.")
        log=compare(w,None,{"a":{"passage":"S1-P4","terms":"10 đội"}})
        self.assertEqual(log["changes"]["spoken"]["lost"],["a"])
        self.assertEqual(log["changes"]["cited"]["W"],0)

    def test_drop_does_not_rewrite_or_count_wrong_duration(self):
        result=drop_only(SCRIPT,[{"problems":[{"part":"body[1]"}]}],"+5%",10)
        self.assertEqual(len(result["body"]),len(SCRIPT["body"])-1)
        self.assertIsNone(drop_only(SCRIPT,[{"problems":[]}],"+5%",600))
        with self.assertRaises(ValueError):
            drop_only(SCRIPT,[{"problems":[{"part":"judge"}]}],"+5%",10)
