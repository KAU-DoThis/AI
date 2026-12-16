"""Small source and history fixtures that never enter any training split."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

try:
    from .compiler import compile_user
    from .review import _Story
    from .test_validation import persona
    from .v2_release import contrasts, normalized_case, split_data
    from .v2_review import assess, opaque
    from .v2_reconstruct import reconstruct, span
    from .v2_alternatives import alternative_witnesses, stated_reason_status
    from .v2_syntax_recovery import closed_response
    from .v2_review import digest
except ImportError:
    from compiler import compile_user
    from review import _Story
    from test_validation import persona
    from v2_release import contrasts, normalized_case, split_data
    from v2_review import assess, opaque
    from v2_reconstruct import reconstruct, span
    from v2_alternatives import alternative_witnesses, stated_reason_status
    from v2_syntax_recovery import closed_response
    from v2_review import digest


class V2SemanticTests(unittest.TestCase):
    def setUp(self):
        self.meta = persona("qa-test", "test")
        self.story = {"sessions":[["소리통을 고친 사람은 동진이야.", "기록했어.", "봉투를 묶은 사람은 은수야."],
                                  ["동진이 맡긴 물건은 청동 북이야.", "기록했어.", "은수가 맡긴 물건은 흰 팔찌야."]],
                      "memories":[{"key":k,"source":[s]} for k,s in [("m1","1.1"),("m2","1.3"),("m3","2.1"),("m4","2.3")]],
                      "questions":[]}
        self.q = {"key":"q","at":"2.3","query":"소리통을 고친 사람이 맡긴 게 뭐였지?","recent":[],
                  "type":"bridge", "reason":"수리공을 구분해야 물건을 찾을 수 있다.",
                  "sets":[["m1","m3"]],"requires":{"m3":["m1"]},
                  "witness":{"episode_id":"unique-example","clue":"소리통을 고친 사람","entity":"동진",
                             "answer":"청동 북","first":"m1","second":"m3","competing_seconds":["m4"],
                             "why":"소리통을 고친 사람이 누구인지 알아야 맡긴 물건을 고른다."}}
        self.story["questions"] = [self.q]
        self.view = _Story(self.meta, self.story)
        self.bank = {m["key"]:m for m in self.view.snapshot(self.view.source["2.3"]["timestamp"])}
        self.ids = {"C1":"m1","C2":"m2","C3":"m3","C4":"m4"}
        self.proof = {"decision":"READ","sets":[[{"id":"C1","quote":"동진이야"},{"id":"C3","quote":"청동 북"}]],
                      "links":[{"first":"C1","next":"C3","clue":"동진"}],"answer":"청동 북","context_quote":""}

    def decide(self):
        return assess(self.q,self.proof,self.ids,self.bank,self.view)

    def test_good_bridge_and_wrong_intermediate_even_with_correct_ids(self):
        self.assertEqual(self.decide()["status"], "pass")
        self.proof["links"][0]["clue"]="은수"
        self.assertEqual(self.decide()["category"], "의미불일치")

    def test_quote_error_has_separate_category(self):
        self.proof["sets"][0][1]["quote"]="청동 드럼"
        self.assertEqual(self.decide()["category"], "인용형식")

    def test_correct_node_ids_cannot_mask_an_incorrect_answer(self):
        self.proof["answer"]="흰 팔찌"
        self.assertEqual(self.decide()["category"], "답내용미확정")

    def test_query_already_reveals_intermediate(self):
        self.q["query"]="소리통을 고친 사람 동진이 맡긴 게 뭐였지?"
        self.assertEqual(self.decide()["category"], "순서필요성")

    def test_typographic_quotes_map_to_source_but_wrong_particle_does_not(self):
        text="‘두 손’이라는 말을 썼어."
        self.assertEqual(span(text,"'두손'이라는"),"‘두 손’이라는")
        self.assertIsNone(span(text,"‘두 손’으로"))

    def test_empty_cue_requires_the_named_first_card_and_an_actual_bridge(self):
        raw={"op":"CHAIN","first":"C1","who":"동진","cue":"","facts":[{"id":"C3","value":"청동 북"}],
             "answer":"청동 북","local":""}
        proof,_,_=reconstruct(raw,self.q,self.ids,self.bank,[])
        self.assertEqual(proof["gates"],[["m1","m3"]])
        raw["who"]="은수"
        self.assertIsNone(reconstruct(raw,self.q,self.ids,self.bank,[])[0])

    def test_other_card_with_same_connector_and_result_is_a_counterexample(self):
        self.assertEqual(alternative_witnesses(self.q,self.story,self.bank,self.view),[])
        self.bank["m4"]["text"]="다시 적어 둘게. 동진이도 청동 북을 맡겼어."
        self.assertEqual(alternative_witnesses(self.q,self.story,self.bank,self.view)[0]["witness"],"m4")
        self.q["recent"]=["2.1"]
        self.assertTrue(any(c["witness"]=="recent/2.1" for c in
                            alternative_witnesses(self.q,self.story,self.bank,self.view)))

    def test_distinguishes_wrong_reason_from_unverified_quote(self):
        self.q["answer_text"]="청동 북"
        raw={"op":"CHAIN","first":"C1","who":"동진","facts":[{"id":"C3","value":"북"}],"answer":"청동 북"}
        record={"category":"인용형식","status":"uncertain","aliases":self.ids,"blind_result":raw}
        self.assertIn("엄격 인용",stated_reason_status(self.q,record))
        raw["who"]="은수"
        self.assertIn("연결 대상",stated_reason_status(self.q,record))
        raw["who"]="동진"
        raw["answer"]="다른 물건"
        self.assertIn("최종 내용",stated_reason_status(self.q,record))

    def test_closure_does_not_supply_any_missing_verdict_or_value(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            directory=root/"cache"/"responses"
            directory.mkdir(parents=True)
            schema={"type":"object","required":["P1","P2"],"properties":{
                    "P1":{"type":"string"},"P2":{"type":"string"}}}
            cfg={"models":{"review":"fixture"},"model_digests":{"fixture":"test-model"},"seed":1,
                 "temperatures":{"review":0},"context_window":100}
            request={"model":"fixture","prompt":"test","stream":False,"think":False,"format":schema,
                     "options":{"seed":1,"temperature":0,"num_ctx":100,"num_predict":65}}
            sig=digest(["review","uid","test-model",request])
            file=directory/f"{sig}.failed-1.json"
            failed={"request":request,"response":{"model":"fixture","done":True,"done_reason":"length","eval_count":65}}
            def write(broken):
                failed["response"]["response"]=broken
                file.write_text(json.dumps(failed),encoding="utf8")
            def recover(register):
                return closed_response(root,"review","uid","test",schema,65,cfg,register=register)
            write('{"P1":"first"')
            self.assertIsNone(recover(True))
            write('{"P1":"first","P2":"second"')
            self.assertEqual(recover(True)[0],{"P1":"first","P2":"second"})
            self.assertEqual(recover(False)[0],{"P1":"first","P2":"second"})

    def test_mask_rejects_only_swapping_name_and_answer(self):
        first,second=self.bank["m1"]["text"],self.bank["m3"]["text"]
        val=normalized_case(self.q,first,second)
        altered=copy.deepcopy(self.q)
        altered["witness"].update(entity="혜린",answer="상자")
        self.assertEqual(val,normalized_case(altered,first.replace("동진","혜린"),
                         second.replace("동진","혜린").replace("청동 북","상자")))

    def test_same_question_same_bank_counterfactuals(self):
        independent={**self.q,"key":"q2","type":"multi","query":"소리통 수리공과 봉투를 묶은 사람은?",
                     "sets":[["m1","m2"]],"requires":{}}
        t=compile_user(self.meta,{**self.story,"questions":[self.q,independent]})
        contrast=next(p for p in contrasts(t) if p["kind"]=="equal_depth")
        left,right=contrast["states"]
        self.assertNotEqual(left["acceptable_next_memory_ids"],right["acceptable_next_memory_ids"])
        self.assertEqual(len(left["selected_memory_ids"]),len(right["selected_memory_ids"]))
        self.assertEqual(t,split_data(t,[self.meta],"test"))
        self.assertTrue(all(not r for r in split_data(t,[self.meta],"train").values()))
        self.assertEqual(opaque(["m1","m2","m3"],"fixture","C"),opaque(["m3","m2","m1"],"fixture","C"))


if __name__=="__main__":
    unittest.main()
