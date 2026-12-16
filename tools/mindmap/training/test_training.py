import json
from pathlib import Path
import tempfile
import unittest

import torch
from torch.nn import functional as F

from .encoding import DIM, EncodedInput, EmbeddingCache, _texts
from .policy import Policy, load_policy
from .train import Sample, _copy_allowed, collate, losses, positive_set_loss


class PolicyTests(unittest.TestCase):
    def setUp(self):
        torch.manual_seed(71)
        self.cfg = json.loads(Path(__file__).with_name("config.json").read_text("utf-8"))
        m = F.normalize(torch.randn(5,DIM),dim=-1)
        self.bank = EncodedInput(["a","b","c","d","e"],m[0],m[1],m)

    def test_no_retrieval_or_velocity_target_on_stop(self):
        policy = Policy("D",self.cfg)
        values = collate([Sample(self.bank,[0],[],2)],"cpu")
        loss,(fm,retrieval,stop) = losses(policy.network,values,self.cfg)
        self.assertEqual(fm.item(),0.0)
        self.assertEqual(retrieval.item(),0.0)
        self.assertAlmostEqual(loss.item(),self.cfg["stop_weight"]*stop.item(),places=6)

    def test_union_loss_masks_chosen_and_rewards_every_positive(self):
        scores = torch.zeros(1,4,requires_grad=True)
        keep = torch.tensor([[False,True,True,True]])
        positive = torch.tensor([[False,True,True,False]])
        loss = positive_set_loss(scores,keep,positive,1.)
        loss.backward()
        self.assertAlmostEqual(loss.item(),float(torch.log(torch.tensor(1.5))),places=6)
        self.assertEqual(scores.grad[0,0].item(),0)
        self.assertTrue((scores.grad[0,1:3]<0).all())
        self.assertGreater(scores.grad[0,3].item(),0)

    def test_order_survives_shared_history_encoder_and_vectors_use_real_ids(self):
        for kind in ("C","D"):
            p = Policy(kind,self.cfg)
            values = collate([Sample(self.bank,[0,1,2],[3],-1),Sample(self.bank,[1,0,2],[3],-1)],"cpu")
            q,r,x,history,length = values[:5]
            h,_ = p.network.encode(q,r,x,history,length)
            self.assertTrue(torch.equal(x[0],x[1]))
            self.assertFalse(torch.allclose(h[0],h[1]))
            prediction = p.step(self.bank,["c","b"],p.initial(self.bank))
            self.assertEqual({k for k,_ in prediction.ranking},{"a","d","e"})
            with self.assertRaises(ValueError):
                p.step(self.bank,["a","a"])

    def test_safety_stop_and_checkpoint_roundtrip(self):
        for kind in "ABCD":
            p = Policy(kind,{**self.cfg,"max_steps":1})
            with tempfile.TemporaryDirectory() as td:
                path = Path(td)/"checkpoint.pt"
                p.save(path,{"data_version":"test"})
                loaded = load_policy(path)
                for selected,forced in [(["a"],"max_steps"),(self.bank.ids,"empty_candidates")]:
                    result = loaded.step(self.bank,selected)
                    self.assertEqual((result.action,result.forced,result.stop_reason),("STOP",forced,forced))
                a = p.step(self.bank,[])
                b = loaded.step(self.bank,[])
                self.assertEqual(a.ranking,b.ranking)
                self.assertEqual(a.stop_prob,b.stop_prob)
                self.assertTrue(torch.equal(a.next_state,b.next_state))

    def test_cached_candidate_status_must_match_the_new_query_snapshot(self):
        raw = {"query":"어디?", "recent_turns":[], "available_memory_ids":["m"],
               "memories":[{"memory_id":"m","text":"수요일에 가기로 했다.","status":"active"}]}
        ids,q,r,docs = _texts(raw)
        bank = EmbeddingCache._bank(ids,q,r,docs,{q:self.bank.query,docs[0]:self.bank.memories[0]})
        with tempfile.TemporaryDirectory() as td:
            cache = EmbeddingCache(Path(td)/"cache.sqlite")
            raw["memories"][0]["status"] = "cancelled"
            with self.assertRaisesRegex(ValueError,"status changed"):
                cache.encode_query_uncached(raw,bank)
            cache.close()

    def test_training_projection_does_not_decode_held_out_rows(self):
        with tempfile.TemporaryDirectory() as td:
            source, dest = Path(td)/"source",Path(td)/"subset"
            keep = b'{"query_id":"train","state_id":"good"}\n'
            source.write_bytes(keep+b'{"query_id":"test","state_id": inaccessible payload}\n')
            self.assertEqual(_copy_allowed(source,dest,"query_id",{"train"},"state_id"),{"good"})
            self.assertEqual(dest.read_bytes(),keep)


if __name__ == "__main__":
    unittest.main()
