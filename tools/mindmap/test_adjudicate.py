"""Third-opinion adjudicator fixtures; no model calls or release data."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

try:
    from .adjudicate import _original_disputes, _proof, adjudicate
    from .release import dump, read
    from .review import _Story
    from .test_validation import persona, sample
except ImportError:
    from adjudicate import _original_disputes, _proof, adjudicate
    from release import dump, read
    from review import _Story
    from test_validation import persona, sample


def proof():
    return {"verdict": "PASS", "decision": "READ", "sets": [["m2"]],
            "witnesses": [{"id": "m2", "source": "1.3", "quote": "책방 지하의 긴 작업대",
                           "need": "예약한 장소를 특정하는 유일한 근거다."}],
            "gates": [], "checks": dict.fromkeys(("clear_intent", "type_matches", "minimal", "all_alternatives"), True),
            "context_ref": "", "context_quote": "", "distractor_id": "", "distractor_quote": "",
            "reason": "다른 풀이가 고른 1.1은 일정만 말하며 장소를 특정하는 근거는 m2다."}


class Fake:
    models = {"annotation": "draft", "review": "source", "adjudicate": "third"}

    def __init__(self):
        self.calls = []

    def call(self, stage, key, prompt, **kwargs):
        self.calls.append((stage, prompt))
        return {"q1": proof()}


class ThirdTests(unittest.TestCase):
    def setUp(self):
        self.meta = persona("book", "train")
        self.story = sample()
        for i, q in enumerate(self.story["questions"], 1):
            q["key"] = f"q{i}"
        self.view = _Story(self.meta, self.story)
        self.snapshot = {m["key"]: m for m in self.view.snapshot(self.view.source["1.4"]["timestamp"])}

    def test_pass_requires_node_proofs_and_all_minimal_sets(self):
        q = self.story["questions"][0]
        self.assertEqual(_proof(proof(), q, self.snapshot, self.view), "pass")
        additional = dict(proof(), context_ref="query", context_quote="장소",
                          distractor_id="m1", distractor_quote="수선 모임")
        self.assertEqual(_proof(additional, q, self.snapshot, self.view), "pass")
        with self.assertRaises(ValueError):
            _proof(dict(additional, distractor_id="m2", distractor_quote="긴 작업대"), q, self.snapshot, self.view)
        bad = proof()
        bad["witnesses"][0]["source"] = "1.1"
        with self.assertRaises(ValueError):
            _proof(bad, q, self.snapshot, self.view)
        with self.assertRaises(ValueError):
            _proof(proof(), dict(q, sets=[["m1"], ["m2"]]), self.snapshot, self.view)

    def test_no_memory_stop_requires_exact_intent_and_nearest_candidate(self):
        q = self.story["questions"][2]
        value = dict(proof(), decision="no_useful_memory", sets=[], witnesses=[],
                     context_ref="query", context_quote="피아노", distractor_id="m1",
                     distractor_quote="책 수선 모임")
        self.assertEqual(_proof(value, q, self.snapshot, self.view), "pass")
        for bad in (dict(value, context_quote="출처에 없는 문구"), dict(value, distractor_id="unknown")):
            with self.assertRaises(ValueError):
                _proof(bad, q, self.snapshot, self.view)

    def test_unrevised_original_needs_explicit_decline_and_affirmative_independent_evidence(self):
        declined = {"proposals": {}, "history": [{"key": "q1", "outcome": "no_candidate"},
                                                {"key": "q2", "outcome": "no_candidate"}]}
        verdicts = {"q1": {"status": "uncertain", "source_verdict": {"status": "pass"}},
                    "q2": {"status": "excluded_structural"}, "q3": {"status": "uncertain"}}
        self.assertEqual(set(_original_disputes(self.story, declined, verdicts, self.view)), {"q1"})
        verdicts["q1"]["source_verdict"]["status"] = "fail"
        self.assertFalse(_original_disputes(self.story, declined, verdicts, self.view))

    def test_one_disputed_revised_question_and_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder, provider = Path(tmp), Fake()
            q = self.story["questions"][0]
            previous = {"status": "uncertain", "reason": "독립 풀이가 다르다.",
                        "source_verdict": {"status": "fail"}, "blind_solution": {"sets": [["m1"]]}}
            digest = hashlib.sha256(json.dumps(self.story, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
            audit = {"story_sha256": digest, "history": [{"key": "q1", "step": "recheck", "result": previous}],
                     "question": {k["key"]: dict(previous) for k in self.story["questions"]},
                     "quarantined": [{"kind": "question", "key": "q1"}]}
            dump(folder / "audit.json", audit)
            dump(folder / "revisions.json", {"story_sha256": digest, "proposals": {"q1": q}})
            dump(folder / "accepted.json", {**self.story, "questions": []})
            adjudicate(provider, self.meta, self.story, folder, {})
            adjudicate(provider, self.meta, self.story, folder, {})
            self.assertEqual(len(provider.calls), 1)
            self.assertEqual(provider.calls[0][0], "adjudicate")
            self.assertNotIn(self.story["sessions"][2][0], provider.calls[0][1])
            self.assertEqual(read(folder / "accepted.json")["questions"], [q])
            final = read(folder / "audit.json")
            self.assertEqual(final["history"][-1]["previous"], previous)
            self.assertEqual(final["question"]["q1"]["status"], "pass")
            self.assertEqual({v["key"] for v in final["quarantined"]}, {"q2", "q3"})


if __name__ == "__main__":
    unittest.main()
