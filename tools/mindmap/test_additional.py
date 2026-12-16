"""No gold, hidden author information, or future turns reach the additional blind solver."""
import json
from pathlib import Path
import tempfile
import unittest

try:
    from .additional import additional
    from .audit import source_digest
    from .generate import read, save
    from .test_adjudicate import proof
    from .test_validation import persona, sample
except ImportError:
    from additional import additional
    from audit import source_digest
    from generate import read, save
    from test_adjudicate import proof
    from test_validation import persona, sample


class SolverFixture:
    models = {"adjudicate":"fixture"}

    def __init__(self):
        self.payloads = []

    def call(self, stage, job, prompt, **options):
        self.payloads.append(json.loads(prompt.rsplit("\n",1)[1]))
        return {"x1":dict(proof(),sets=[["m1"]],witnesses=[dict(id="m1",source="1.1",
                             quote="수민이랑",need="함께하는 사람 이름을 명시한다.")])}


class AdditionalTests(unittest.TestCase):
    def test_blind_call_cache_and_tamper_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root/"users"/"book"
            story = sample()
            for index,memory in enumerate(story["memories"],1):
                memory["key"] = f"m{index}"
            story["sessions"].extend([["안녕.", "반가워."] for _ in range(4)])
            story["sessions"].append(["아직 알 수 없는 세션 내용."])
            question = dict(key="x1",query="처음 책 수선 모임을 같이 열기로 한 사람 이름이 뭐였죠?",
                reason="작성자만 아는 정답선정문",sets=[["m1"]],requires={},recent=[],at="7.2",type="direct",stop=None)
            path = root/"additional_questions"/"book.json"
            authored = dict(story_sha256=source_digest(story),author="fixture writer",at="7.2",questions=[question])
            save(path,authored)
            save(folder/"revisions.json",{"proposals":{}})
            save(folder/"accepted.json",{**story,"questions":[]})
            save(folder/"audit.json",dict(story_sha256=source_digest(story),question={},history=[],quarantined=[]))
            provider, meta = SolverFixture(), persona("book","train")
            pending_audit = read(folder/"audit.json")
            additional(provider,meta,story,folder,{})
            # Simulate an interruption after accepted.json was replaced.
            save(folder/"audit.json",pending_audit)
            additional(provider,meta,story,folder,{})
            self.assertEqual(len(provider.payloads),1)
            payload = provider.payloads[0]
            self.assertEqual(payload["questions"],[dict(key="x1",query=question["query"],recent=[])])
            self.assertNotIn(story["sessions"][-1][0],str(payload))
            self.assertNotIn(question["reason"],str(payload))
            self.assertEqual(read(folder/"accepted.json")["questions"],[question])
            self.assertEqual(len(read(folder/"audit.json")["history"]),1)
            authored["questions"][0]["reason"] += " 변경"
            save(path,authored)
            with self.assertRaisesRegex(ValueError,"stale additional review"):
                additional(provider,meta,story,folder,{})
