import json
import unittest

from agentcontent.sources import SourceStore
from agentcontent.tools.verify import judge, quote_found, static_check
from tests.fakes import ScriptedModel

PASSAGE = ("Hà Nội ghi nhận 1.250 ca mắc sốt xuất huyết trong tuần trước, tăng 12% so với tuần liền kề. "
           "Đà Nẵng có 300 ca.")
LINE = "Theo Sở Y tế, Hà Nội đã ghi nhận 1.250 ca sốt xuất huyết trong tuần trước."


def store():
    result = SourceStore()
    result.sources = {"S1": {"id": "S1", "title": "Sốt xuất huyết tăng", "passages": [{"id": "S1-P1", "text": PASSAGE}]}}
    return result


def script(text):
    return {"hook": {"text": text, "sources": ["S1-P1"]}, "body": [], "cta": ""}


def verdict(quote, supported=True):
    return json.dumps({"quote": quote, "supported": supported, "reason": "" if supported else "sai"})


class NegationCheckTests(unittest.TestCase):
    def test_negation_absent_from_the_source_is_flagged(self):
        problems = static_check(store(), script("Hà Nội không ghi nhận 1.250 ca sốt xuất huyết trong tuần trước."))
        self.assertEqual([p["part"] for p in problems], ["hook"])
        self.assertIn("phủ định", problems[0]["reason"])
        self.assertTrue(static_check(store(), script("Hà Nội chưa ghi nhận 1.250 ca sốt xuất huyết trong tuần trước.")))

    def test_negation_that_the_source_also_uses_passes(self):
        source = SourceStore()
        source.sources = {"S1": {"id": "S1", "title": "Giá xăng", "passages": [
            {"id": "S1-P1", "text": "Giá xăng RON 95 không thay đổi trong kỳ điều hành hôm nay."}]}}
        self.assertEqual(static_check(source, script("Giá xăng RON 95 không thay đổi trong kỳ điều hành hôm nay.")), [])

    def test_air_compounds_are_not_negation(self):
        source = SourceStore()
        source.sources = {"S1": {"id": "S1", "title": "Triển lãm", "passages": [
            {"id": "S1-P1", "text": "Viettel giới thiệu máy bay UAV trinh sát và tổ hợp phòng thủ tầm thấp tại triển lãm."}]}}
        line = "Viettel giới thiệu máy bay không người lái trinh sát và tổ hợp phòng không tầm thấp tại triển lãm."
        self.assertFalse(any("phủ định" in p["reason"] for p in static_check(source, script(line))))


class QuoteCheckTests(unittest.TestCase):
    def test_quote_matching_ignores_case_punctuation_and_spacing(self):
        self.assertTrue(quote_found("hà nội  ghi nhận 1.250 ca", PASSAGE))
        self.assertTrue(quote_found("Đà Nẵng có 300 ca", PASSAGE))
        self.assertTrue(quote_found("Hà Nội ghi nhận … tăng 12%", PASSAGE))
        self.assertFalse(quote_found("Hà Nội ghi nhận ... giảm 12%", PASSAGE))

    def test_quote_must_keep_words_and_diacritics(self):
        self.assertFalse(quote_found("Hà Nội ghi nhận 1.520 ca", PASSAGE))
        self.assertFalse(quote_found("Ha Noi ghi nhan", PASSAGE))
        self.assertFalse(quote_found("", PASSAGE))

    def test_supported_verdict_with_invented_quote_is_rejected(self):
        trace = []
        problems = judge(ScriptedModel([verdict("Hà Nội ghi nhận 2.000 ca mắc")]), store(), script(LINE), trace)
        self.assertEqual([p["part"] for p in problems], ["hook"])
        self.assertIn("không có trong nguồn", problems[0]["reason"])
        self.assertIs(trace[0]["quote_found"], False)

    def test_supported_verdict_with_real_quote_passes(self):
        trace = []
        problems = judge(ScriptedModel([verdict("ghi nhận 1.250 ca mắc sốt xuất huyết")]), store(), script(LINE), trace)
        self.assertEqual(problems, [])
        self.assertIs(trace[0]["quote_found"], True)

    def test_empty_quote_on_supported_line_is_allowed(self):
        trace = []
        self.assertEqual(judge(ScriptedModel([verdict("")]), store(), script(LINE), trace), [])
        self.assertIsNone(trace[0]["quote_found"])

    def test_quote_may_come_from_the_title(self):
        self.assertEqual(judge(ScriptedModel([verdict("Sốt xuất huyết tăng")]), store(), script(LINE)), [])


if __name__ == "__main__":
    unittest.main()
