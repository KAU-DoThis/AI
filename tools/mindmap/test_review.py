"""Isolation fixtures for the semantic review packet assembler."""
import json
import unittest

if __package__:
    from .review import _check_solution, review_memories, review_questions
else:
    from review import _check_solution, review_memories, review_questions


class Recorder:
    cfg = {"review_memory_batch_size": 1}

    def __init__(self):
        self.packets = []

    def call(self, stage, job, prompt, *, schema, max_tokens):
        self.packets.append(json.loads(prompt.splitlines()[-1]))
        return {}  # An incomplete/unavailable decision must never grant a pass.


class ReviewIsolationTest(unittest.TestCase):
    def setUp(self):
        self.meta = {"user_id": "fixture"}
        self.story = {
            "sessions": [["연습은 수요일에 해.", "잘 다녀와."], ["토요일로 바꿨어.", "알았어."]],
            "memories": [
                {"key": "m1", "source": ["1.1"], "text": "연습은 수요일로 계획했다."},
                {"key": "m2", "source": ["2.1"], "text": "연습을 토요일로 옮겼다.",
                 "relation": {"kind": "supersedes", "target": "m1"}},
            ],
            "questions": [
                {"key": "q8", "at": "1.2", "recent": [], "query": "연습 날짜가 언제였지?",
                 "sets": [["m1"]], "reason": "원래 날짜가 필요하다."},
                {"key": "q10", "at": "2.2", "recent": [], "query": "바뀐 날짜는?",
                 "sets": [["m2"]], "reason": "변경된 날짜가 필요하다."},
            ],
        }

    def test_separated_question_cutoffs_and_incomplete_judgments(self):
        provider = Recorder()
        results = review_questions(provider, self.meta, self.story)
        self.assertEqual(set(results), {"q8", "q10"})
        self.assertTrue(all(row["status"] == "uncertain" for row in results.values()))
        early_blind, early, late_blind, late = provider.packets
        for packet in (early_blind, late_blind):
            self.assertNotIn("original_dialogue", packet)
            self.assertFalse(any("source" in card for card in packet["available_memories"]))
            self.assertFalse(any("gold" in q for q in packet["questions"]))
        self.assertNotIn("토요일", json.dumps(early, ensure_ascii=False))
        self.assertEqual([("m1", "active")], [(m["key"], m["status"]) for m in early["available_memories"]])
        self.assertEqual(["superseded", "active"], [m["status"] for m in late["available_memories"]])

    def test_update_is_not_prior_evidence(self):
        provider = Recorder()
        review_memories(provider, self.meta, self.story)
        early, late = provider.packets
        self.assertNotIn("토요일", json.dumps(early, ensure_ascii=False))
        self.assertEqual("active", late["cards"][0]["known_before"][0][2])

    def test_future_recent_turn_rejected_before_review(self):
        self.story["questions"][0]["recent"] = ["2.1"]
        provider = Recorder()
        with self.assertRaisesRegex(ValueError, "future"):
            review_questions(provider, self.meta, self.story)
        self.assertFalse(provider.packets)

    def test_blind_witness_is_checked_against_its_own_node(self):
        item = {"query":"무슨 요일?", "recent":[], "gold":{"sufficient_sets":[["m1"]], "requires":{}, "empty_stop_reason":None}}
        pred = {"action":"READ", "stop":"none", "sets":[[{"id":"m1","quote":"화요일"}]],
                "gates":[], "context_quote":"", "reason":"원문 일정"}
        bank = {"m1":{"text":"금요일에 가."}, "m2":{"text":"화요일"}}
        self.assertIn("실제 기억", _check_solution(pred, bank, item))
        pred["sets"][0][0]["quote"] = "금요일"
        self.assertIsNone(_check_solution(pred, bank, item))
