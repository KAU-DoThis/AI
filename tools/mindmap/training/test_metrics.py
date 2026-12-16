import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from .metrics import aggregate_steps, next_gold, score_step, score_trajectory


def ann(groups, gates=None):
    return dict(type="bridge",sufficient_evidence_sets=groups,requires=gates or {},empty_stop_reason=None)


class EvaluationTests(unittest.TestCase):
    def test_verification_rejects_edited_data_with_stale_manifest(self):
        from .evaluate import verified_manifest
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/"queries.jsonl"
            source.write_bytes(b"frozen")
            (root/"hashes.json").write_text(json.dumps({"sha256":{source.name:hashlib.sha256(b"frozen").hexdigest()}}))
            self.assertEqual(len(verified_manifest(root)),64)
            source.write_bytes(b"edited")
            with self.assertRaisesRegex(ValueError,"queries.jsonl"):
                verified_manifest(root)

    def test_unseen_user_new_memory_and_correction_as_of(self):
        from .demo import demo_cases
        cases={case:obs for uid,case,obs,label,cites in demo_cases(Path(__file__).with_name("demo_users.json"))}
        before=set(cases["before_new_experience"]["available_memory_ids"])
        after=set(cases["after_new_experience"]["available_memory_ids"])
        self.assertTrue(before<after)
        old=next(m for m in cases["before_correction"]["memories"] if "매표소 바구니" in m["text"])
        current={m["memory_id"]:m for m in cases["after_correction"]["memories"]}
        self.assertEqual((old["status"],current[old["memory_id"]]["status"]),("active","corrected"))
        self.assertTrue(set(cases["personalized_a"]["available_memory_ids"]).isdisjoint(cases["personalized_b"]["available_memory_ids"]))

    def test_alternative_and_extraneous_read(self):
        label=ann([["A","C"],["B","C"]])
        self.assertEqual(next_gold(label,["A"]),{"C"})
        self.assertTrue(score_trajectory(label,["C","B"],"sufficient_evidence",None)["strict"])
        result=score_trajectory(label,["A","D","C"],"sufficient_evidence",None)
        self.assertTrue(result["acquired"])
        self.assertFalse(result["strict"])
        self.assertEqual(result["unnecessary_reads"],1)

    def test_gate_order_and_forced_stop(self):
        label=ann([["A","B"]],{"B":["A"]})
        result=score_trajectory(label,["B","A"],"sufficient_evidence",None)
        self.assertTrue(result["acquired"])
        self.assertFalse(result["ordered"])
        self.assertEqual(result["order_violations"],1)
        self.assertFalse(score_trajectory(label,["A","B"],"max_steps","max_steps")["strict"])

    def test_history_conditioned_scores(self):
        read=dict(action="READ",acceptable_next_memory_ids=["B","C"],stop_reason=None)
        stop=dict(action="STOP",acceptable_next_memory_ids=[],stop_reason="sufficient_evidence")
        left=score_step(read,"READ",None,["C","D","B"])
        right=score_step(stop,"STOP","sufficient_evidence",[])
        result=aggregate_steps([dict(left,query_id="q",selected=[]),dict(right,query_id="q",selected=["C"])])
        self.assertEqual(result["next_accuracy"],1)
        self.assertEqual(result["recall_at_k_set"]["1"],0.5)
        self.assertEqual(result["history_contrast"]["both_correct"],1)


if __name__=="__main__":
    unittest.main()
