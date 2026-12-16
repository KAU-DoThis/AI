"""The final automatic source screen can remove accepted rows, but never add training rows."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

if __package__:
    from .screen import (MEMORY_PROMPT, PROMPT, REVIEWER, memory_packets, memory_source_screen,
                         packets, read, screen, write)
else:
    from screen import (MEMORY_PROMPT, PROMPT, REVIEWER, memory_packets, memory_source_screen,
                        packets, read, screen, write)


class ScreenTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "users" / "u"
        self.folder.mkdir(parents=True)
        self.meta, self.cfg = {"user_id":"u"}, {"version":"fixture"}
        self.q = {"key":"q","query":"언제?","recent":[],"at":"2.1","type":"direct",
                  "sets":[["m2"]],"stop":None,"requires":{},"reason":"날짜"}
        self.story = {"sessions":[["화요일이야."],["금요일로 정정해."]], "questions":[self.q], "memories":[
            {"key":"m1","text":"화요일이야.","source":["1.1"]},
            {"key":"m2","text":"금요일로 정정해.","source":["2.1"],"relation":{"kind":"corrects","target":"m1"}}]}
        raw = json.dumps(self.story,ensure_ascii=False,separators=(",",":")).encode()
        audit = {"story_sha256":hashlib.sha256(raw).hexdigest(),"question":{"q":{"status":"pass","reason":"original"}},
                 "quarantined":[],"history":[]}
        write(self.folder/"audit.json",audit)
        write(self.folder/"accepted.json",self.story)

    def put(self, area, prompt, row):
        p = self.root / area / "u.json"
        p.parent.mkdir(exist_ok=True)
        write(p,{"user_id":"u","version":"fixture","reviewer":REVIEWER,
                 "prompt_sha256":hashlib.sha256(prompt.read_bytes()).hexdigest(),"items":[row]})

    def row(self, packet, key, status):
        return {"key":key,"status":status,"reason":"검수 이유", "alternative_memory_sets":[],
                **{f:packet[f] for f in ("packet_sha256","snapshot_sha256","record_sha256")},
                "citations":[{"kind":"message","id":"2.1","quote":"금요일"}]}

    def test_exclusion_replay_and_source_change(self):
        p = packets(self.meta,self.story,self.folder)["q"]
        row = self.row(p,"q","uncertain")
        self.put("screened",PROMPT,row)
        for _ in range(2):
            screen(None,self.meta,self.story,self.folder,self.cfg)
        audit = read(self.folder/"audit.json")
        self.assertEqual(audit["history"][0]["previous"]["reason"],"original")
        self.assertEqual(len(audit["history"]),1)
        self.assertEqual(len(audit["quarantined"]),1)
        self.assertFalse(read(self.folder/"accepted.json")["questions"])
        row["snapshot_sha256"] = "changed"
        self.put("screened",PROMPT,row)
        with self.assertRaisesRegex(ValueError,"stale"):
            screen(None,self.meta,self.story,self.folder,self.cfg)

    def test_secondary_memory_pass_does_not_overrule_existing_failure(self):
        p = memory_packets(self.meta,self.story)["m2"]
        row = self.row(p,"m2","pass")
        base = {"m2":{"status":"fail","reason":"already rejected"}}
        self.put("memory_screen",MEMORY_PROMPT,row)
        with self.assertRaisesRegex(ValueError,"both issuing and target"):
            memory_source_screen(self.meta,self.story,self.folder,self.cfg,base)
        row["citations"].append({"kind":"message","id":"1.1","quote":"화요일"})
        self.put("memory_screen",MEMORY_PROMPT,row)
        result,history = memory_source_screen(self.meta,self.story,self.folder,self.cfg,base)
        self.assertEqual(result["m2"]["status"],"fail")
        self.assertEqual(history[0]["previous"],base["m2"])

    def test_frozen_memory_exclusion_preserves_evidence_and_refuses_selected_ids(self):
        uid, key = "u07", "m39"
        folder = self.root / "users" / uid
        folder.mkdir()
        cfg = {"version":"fintris-recall-ko-v1"}
        write(self.root/"split_manifest.json", cfg)
        card = {"key":key, "source":["6.7"], "text":"이제 진짜 시작이야.", "event_time":None}
        sessions = [["일상"] for _ in range(5)] + [["다음"] * 6 + [card["text"]], ["잘 지내"]]
        q = {**self.q, "at":"7.1", "sets":[], "stop":"no_useful_memory", "type":"no_useful_memory"}
        story = {"sessions":sessions, "memories":[card], "questions":[q]}
        raw = json.dumps(story,ensure_ascii=False,separators=(",",":")).encode()
        original = {"status":"pass", "reason":"기존 판정"}
        audit = {"story_sha256":hashlib.sha256(raw).hexdigest(),"question":{"q":dict(original)},
                 "memory":{key:dict(original)},"quarantined":[],"history":[]}
        write(folder/"audit.json", audit)
        write(folder/"accepted.json", story)
        meta = {"user_id":uid}
        self.assertEqual(packets(meta,story,folder)["q"]["available_memories"],[])
        with self.subTest("a named distractor is an actual dependency"):
            audit["question"]["q"]["proof"] = {"distractor_id":key}
            write(folder/"audit.json",audit)
            with self.assertRaisesRegex(ValueError,"refers"):
                screen(None,meta,story,folder,cfg)
            self.assertEqual(read(folder/"accepted.json")["memories"],[card])
            del audit["question"]["q"]["proof"]
            write(folder/"audit.json",audit)
        for _ in range(2):
            screen(None,meta,story,folder,cfg)
        saved = read(folder/"audit.json")
        self.assertEqual(saved["history"][0]["previous"],original)
        self.assertEqual(saved["history"][0]["result"]["citations"][0]["quote"], card["text"])
        self.assertEqual(saved["quarantined"][0]["record"],card)
        self.assertEqual(len(saved["history"]),1)
        self.assertEqual(read(folder/"accepted.json")["memories"],[])
