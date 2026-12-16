"""Regression checks for the handoff, controlled notes and reviewer summaries."""
from copy import deepcopy
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agentcontent.paired import fingerprint, sourced
from research import check_release, device, note_control, note_results, recompute, review, slots
from research.qualified_retention import qualified


class ManifestTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.model = self.base / check_release.WEIGHTS
        self.model.parent.mkdir(parents=True)
        self.model.write_bytes(b"test model only")
        self.rev = self.base / "REVISION.json"
        self.rev.write_text(json.dumps({"commit": "a" * 40, "tree": "b" * 40,
                            "weight_sha256": check_release.digest(self.model), "payload_files": 1}), encoding="utf-8")
        self.index = self.base / check_release.INDEX
        self.index.write_text("".join(f"{check_release.digest(p)}  {p.relative_to(self.base).as_posix()}\n"
                                      for p in (self.model, self.rev)), encoding="utf-8")

    def test_manifest_accepts_clean_extraction(self):
        self.assertEqual(check_release.check(self.base, True), (2, "a" * 40))

    def test_manifest_detects_modified_file(self):
        self.model.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            check_release.check(self.base)

    def test_missing_file(self):
        index = self.index.read_text(encoding="utf-8")
        self.index.write_text(index.replace("REVISION.json", "absent"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Missing"):
            check_release.check(self.base)

    def test_strict_rejects_extra_outputs(self):
        (self.base / "new-run.txt").write_text("extra", encoding="utf-8")
        self.assertEqual(check_release.check(self.base)[0], 2)
        with self.assertRaisesRegex(ValueError, "Unlisted"):
            check_release.check(self.base, True)

    def test_no_duplicate_or_ambiguous_inventory(self):
        prefix = "0" * 64 + "  "
        for name in ("../other", "a//b", "C:/folder", "//server", "a\\b", "a:file", ".",
                     "sub/./path", "folder./file", "file "):
            with self.subTest(name=name), self.assertRaises(ValueError):
                check_release.parse([prefix + name])
        for lines in ([], ["missing checksum"], [prefix + "ab", prefix + "AB"]):
            with self.assertRaises(ValueError):
                check_release.parse(lines)

    def test_dataset_comparison_normalizes_json_only(self):
        with TemporaryDirectory() as target:
            out = Path(target)
            (out / "REVISION.json").write_text(json.dumps(json.loads(self.rev.read_text()), indent=2))
            self.assertEqual(recompute.comparison(out, self.base)[0]["status"], "equal JSON")
            (out / "REVISION.json").write_text('{"key":12}', encoding="utf-8")
            self.assertEqual(recompute.comparison(out, self.base)[0]["status"], "different")


class ExperimentalControlTests(unittest.TestCase):
    def test_single_note_changed_and_inputs_identical(self):
        r = slots.inputs()[1]
        for kind in ("swap", "novel"):
            base, old = slots.construct(r, kind)
            for note in ("passage", "copied_error"):
                task, draft = note_control.alternate(r, {"kind": kind, "note": note})
                self.assertEqual(old, draft)
                self.assertEqual(task["sources"], base["sources"])
                ref = task["notes"][r["target"]]
                self.assertNotEqual(ref["claim"], r["control"])
                expected = r["excerpts"][r["target"]]["text"] if note == "passage" else sourced(draft)[1]["text"]
                self.assertEqual(ref["claim"], expected)
                ref["claim"] = r["control"]
                self.assertEqual(base, task)

    def test_frozen_followup(self):
        protocol = note_control.design()
        self.assertEqual(len({r["name"] for r in protocol["order"]}), 120)
        self.assertEqual(fingerprint(protocol), "27cc1cc572e141c8c2497d2761d3a2fe13a96747990df39272c2163eeffc6b5f")
        with self.assertRaises(ValueError):
            note_control.alternate(slots.inputs()[0], {"kind": "value", "note": "copied_error"})

    def test_normalized_alternative_requires_same_pid(self):
        r = slots.inputs()[1]
        ref = slots.construct(r, "value")[1]
        bad = slots.construct(r, "swap")[1]
        claim = sourced(ref)[1]
        mutated = sourced(bad)[1]["text"]
        excerpt = r["excerpts"][1]["text"]

        def grade(script):
            return note_results.normalized_outcome(script, claim, excerpt, mutated)
        self.assertTrue(grade(ref)["only_normalized_good"])
        self.assertTrue(grade(bad)["normalized_wrong"])
        self.assertFalse(grade(None)["reference_or_passage"])
        ref["body"][0]["text"] = excerpt.rstrip(".")
        self.assertTrue(grade(ref)["only_normalized_good"])
        conflict = deepcopy(ref)
        conflict["body"].append(bad["body"][0])
        self.assertFalse(grade(conflict)["only_normalized_good"])
        ref["body"][0]["sources"] = ["S1-P5"]
        self.assertFalse(grade(ref)["reference_or_passage"])

    def test_same_line_agreement(self):
        scope = {"spoken": {"a": [], "b": [], "c": []}, "cited": {"a": ["x", "y"], "c": ["z"]}}
        groups = qualified(scope, {"x": ("F", "C"), "y": ("U", "F"), "z": ("F", "F")})
        self.assertEqual(groups["audit"], {"a", "c"})
        self.assertEqual(groups["llama"], {"a", "c"})
        self.assertEqual(groups["both"], {"c"})
        self.assertEqual(groups["spoken"], {"a", "b", "c"})

    def test_paired_review_excludes_blocked_cases_and_reuses_items(self):
        labels = {"good": "F", "bad": "C", "partial": "P"}
        keys = {"T1-W-00": "bad", "T1-V-00": "good", "T2-W-00": "good", "T2-V-00": "good",
                "T3-W-00": "partial"}
        result = review.paired_counts(labels, keys)
        self.assertEqual(result["pairs"], 2)
        self.assertEqual(result["W"]["n"], 2)
        self.assertEqual(result["V"]["counts"]["F"], 2)
        self.assertEqual(result["delta_points"], 50)
        self.assertIsNone(review.paired_counts(labels, {"T3-W-00": "bad"})["delta_points"])

    def test_reject_non_text_notes(self):
        pool = {"a": {"text": "test"}}
        left = {"form": "A", "batch": fingerprint(pool), "answers": {"a": {"label": "F", "note": 3}}}
        for right in (None, [], {"form": []}, {**left, "form": "B"}):
            with self.assertRaises(ValueError):
                review.evaluate_submissions(left, right, pool, {"T1-W-00": "a", "T1-V-00": "a"})

    def test_device_scope(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "test.csv"
            with path.open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(device.COLUMNS)
                w.writerows([["a", 8192, 7000, 54, 5], ["b", 8192, 7111, 80, 10], ["c", 8192, 6001, 11, 15]])
            result = device.summary(path)
            self.assertEqual(result["maximum_observed_mib"], 7111)
            self.assertEqual(result["minimum_used_mib"], 6001)
            self.assertEqual(result["completed_at_start"], 5)
            self.assertEqual(result["completed_at_end"], 15)
