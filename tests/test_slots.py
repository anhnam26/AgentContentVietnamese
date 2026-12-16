"""Controlled tests contain no model answers. All methods run without GPU or news database."""
import unittest

from agentcontent.paired import sourced
from research.slot_results import classify, compare
from research.slots import TYPES, construct, design, inputs


class InterventionTests(unittest.TestCase):
    def test_only_one_slot_changes(self):
        for row in inputs():
            task, ref = construct(row,"value")
            for kind in TYPES[1:]:
                alt, script = construct(row,kind)
                self.assertEqual(task,alt)
                self.assertEqual([i for i,(x,y) in enumerate(zip(sourced(script),sourced(ref))) if x!=y],
                                 [row["target"]])

    def test_full_plan_no_duplicate_draws(self):
        trials=design()["order"]
        self.assertEqual(len(trials),72)
        self.assertEqual(len({c["name"] for c in trials}),72)
        self.assertEqual(len({c["draft"] for c in trials}),72)
        self.assertEqual(len({c["task"] for c in trials}),24)

    def test_repaired_dropped_and_blocked(self):
        row=inputs()[0]
        _, ref=construct(row,"value")
        _, bad=construct(row,"swap")
        changed=bad["hook"]["text"]
        self.assertEqual(classify(None,ref,0,changed)["outcome"],"blocked")
        self.assertEqual(classify(bad,ref,0,changed)["outcome"],"unchanged_error")
        self.assertEqual(classify(ref,ref,0,changed)["outcome"],"exact_reference")
        kept={**ref,"hook":ref["body"][0],"body":ref["body"][1:]}
        self.assertEqual(classify(kept,ref,0,changed)["outcome"],"other")
        self.assertEqual(classify(kept,ref,0,changed)["untouched"],4)

    def test_wrong_passage_does_not_count_as_repair(self):
        _, ref=construct(inputs()[0],"value")
        rec={**ref,"hook":dict(ref["hook"],sources=["S2-P8"])}
        self.assertEqual(classify(rec,ref,0,"x")["outcome"],"other")
        self.assertEqual(classify(dict(ref,cta="x"),ref,0,"x")["outcome"],"both")

    def test_conditional_exact_probability(self):
        rows=[{"case":j,"kind":k} for j in range(6) for k in TYPES]
        self.assertEqual(compare(rows,lambda r:r["kind"]=="novel")["p_two_sided"],2/64)
        self.assertEqual(compare(rows,lambda r:False)["p_two_sided"],1)
