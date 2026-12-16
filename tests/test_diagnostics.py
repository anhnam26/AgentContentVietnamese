"""Isolated diagnostic checks. No corpus, Ollama, Internet or trial data required."""
import json
import unittest

from agentcontent.paired import fingerprint
from research.binding import record, payload, decode
from research.gate_results import usage
from research.research_gate import measure
from tests.test_verify import store


class BindingTests(unittest.TestCase):
    def setUp(self):
        self.source = "Báo cáo ghi nhận 12 xe đỏ và 10 xe xanh."
        self.sample = record("sample", "Có 12 xe đỏ.", "12", "10", self.source)

    def test_question_reveals_no_reference_position_or_kind(self):
        request = payload(self.sample, False)
        turn = json.loads(request["messages"][1]["content"])
        self.assertEqual(turn, {"đoạn nguồn":self.source, "câu hỏi":"Có [SỐ] xe đỏ.",
                                "lựa chọn":["12", "10", "?"]})
        self.assertEqual(request, payload({**self.sample, "id":"other", "ref":"10", "swap":"12"},False))

    def test_reversed_candidates_with_constant_abstention(self):
        first = payload(self.sample,False)
        second = payload(self.sample,True)
        self.assertEqual(second["schema"]["properties"]["value"]["enum"],["10","12","?"])
        self.assertNotEqual(fingerprint(first),fingerprint(second))
        self.assertEqual(first, payload(self.sample,False))

    def test_decimal_number_stays_one_unit(self):
        result = record("d","Giá tăng 1,9%.","1,9","1,2","Trước tăng 1,2%, nay tăng 1,9%.")
        self.assertEqual(result["question"],"Giá tăng [SỐ]%.")
        self.assertEqual(result["options"],["1,2","1,9"])

    def test_ambiguous_or_missing_is_rejected(self):
        for text, ref, other in [("12 xe 12 chỗ","12","10"), ("12 xe đỏ","12","15"),
                                  ("12 xe đỏ","12","12"), ("12 xe","10","12")]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                record("test",text,ref,other,self.source)

    def test_decoder_only_accepts_listed_strings(self):
        for text in ("{}", "incomplete", "true", '{"value":"20"}', '{"value":12}', '{"value":"?"}'):
            self.assertEqual(decode(text,self.sample["options"]),"?")
        self.assertEqual(decode('{"value":"10"}',self.sample["options"]),"10")


class FinishGateTests(unittest.TestCase):
    def test_incomplete_token_usage_is_unknown(self):
        call={"prompt_eval_count":10,"eval_count":7}
        self.assertEqual(usage([call,call]),34)
        self.assertIsNone(usage([call,{}]))
        self.assertIsNone(usage([call,dict(call,eval_count=None)]))

    def test_empty_notebook_cannot_pass(self):
        values=measure([],store())
        self.assertFalse(values["pass"])
        self.assertEqual(values["sources"],0)

    def test_repeating_one_passage_cannot_satisfy_diversity(self):
        evidence=store()
        evidence.sources["S1"]["domain"]="example.invalid"
        claim=evidence.passage("S1-P1")[1]["text"]
        values=measure([{"claim":claim,"passage_ids":["S1-P1"]}]*4,evidence)
        self.assertEqual(values["n"],4)
        self.assertEqual(values["passages"],1)
        self.assertFalse(values["pass"])
