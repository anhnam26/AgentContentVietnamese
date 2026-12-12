import random
import unittest

from agentcontent import adversarial
from agentcontent.tools.verify import static_check
from tests.fakes import ScriptedModel
from tests.test_verify import LINE, PASSAGE, script, store, verdict


class AdversarialTests(unittest.TestCase):
    def setUp(self):
        self.variants = adversarial.perturb(LINE, PASSAGE, ["Đà Nẵng", "Hà Nội"], random.Random(0))

    def test_every_category_alters_the_sentence(self):
        self.assertEqual(set(self.variants), set(adversarial.CATEGORIES))
        for category, text in self.variants.items():
            if category != "control":
                self.assertNotEqual(text, LINE, category)

    def test_specific_alterations(self):
        self.assertIn("đã không", adversarial.negate("Bộ Y tế đã ghi nhận ca bệnh."))
        self.assertIn("Đà Nẵng", self.variants["entity"])
        self.assertRegex(self.variants["number_swap"], r"ghi nhận (12|300) ca")  # another number of the passage
        self.assertIn("tuần sau", self.variants["time"])
        self.assertEqual(adversarial.entities("Theo Bộ Y tế, Hà Nội có mưa."), ["Bộ Y", "Hà Nội"])

    def test_static_check_catches_new_numbers_and_negation(self):
        """The deterministic layer sees numbers and negation words absent from the source; it is blind to a
        swapped name or a number that occurs elsewhere in the same passage, which is why the judge layer exists."""
        caught = {k: bool(static_check(store(), script(v))) for k, v in self.variants.items()}
        self.assertEqual(caught, {"control": False, "negation": True, "entity": False, "number": True,
                                  "number_swap": False, "time": False})

    def test_run_counts_layers_per_category(self):
        rows = [{"task": "t", "final_script": script(LINE)}]
        task = {"name": "t", "sources": list(store().sources.values())}
        judge_turns = [verdict("ghi nhận 1.250 ca mắc sốt xuất huyết")] + [verdict("", False)] * 5
        cases = adversarial.run(rows, [task], ScriptedModel(judge_turns), log=lambda _: None)
        summary = {row["category"]: row for row in adversarial.summarize(cases)}
        self.assertEqual(summary["control"]["either"], 0)
        self.assertEqual(summary["number"]["static"], 1)
        self.assertEqual(sum(row["judge"] for row in summary.values()), 5)
        self.assertIn("| Sai phủ định | 1 |", adversarial.markdown(list(summary.values()), "judge"))


if __name__ == "__main__":
    unittest.main()
