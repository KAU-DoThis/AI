"""Exercise a complete disposable fixture release, including its rejection and replay."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

try:
    from .release import dump, read, release
    from .test_validation import persona, sample
    from .screen import PROMPT, REVIEWER, packets, screen
except ImportError:
    from release import dump, read, release
    from test_validation import persona, sample
    from screen import PROMPT, REVIEWER, packets, screen


class ReleaseTests(unittest.TestCase):
    def test_immutable_release_with_separate_review_attempts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            user = persona("book", "train")
            folder = root / "users" / "book"
            folder.mkdir(parents=True)
            config = {"version": "fixture", "sessions_per_user": 3, "messages_per_session": [2, 4],
                      "memories_per_user": [4, 6], "questions_per_user": 3,
                      "provider": {"concurrency": 1, "max_requests": 2, "max_output_tokens": 1000,
                                   "max_total_output_tokens": 2000, "retries": 0}}
            dump(root / "split_manifest.json", {"version": "fixture", "users": [user]})
            story = sample()
            story["questions"][1]["type"] = "bridge"
            for items, prefix in (("memories", "m"), ("questions", "q")):
                for i, row in enumerate(story[items], 1):
                    row["key"] = f"{prefix}{i}"
            dump(folder / "story.json", story)
            story = read(folder / "story.json")
            approved = dict(story, questions=story["questions"][:2])
            dump(folder / "accepted.json", approved)
            verdict = {"status": "pass", "reason": "근거 일치"}
            q3 = {"status": "uncertain", "reason": "질문 의미 불명확"}
            initial = {"memory": {m["key"]: verdict for m in story["memories"]},
                       "question": {"q1": verdict, "q2": {"status": "excluded_structural", "reason": "후보 누락"},
                                    "q3": q3}}
            dump(folder / "initial_audit.json", initial)
            digest = hashlib.sha256(json.dumps(story, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
            audit = dict(initial, story_sha256=digest, question={"q1": verdict, "q2": verdict, "q3": q3},
                         history=[{"kind": "question", "key": "q2", "step": "recheck", "result": verdict}],
                         quarantined=[{"key": "q3", "kind": "question", "reason": q3["reason"],
                                       "record": story["questions"][-1]}])
            dump(folder / "audit.json", audit)
            with self.assertRaisesRegex(ValueError, "final evidence screen"):
                release(root, [user], config, pilot=True)
            (root / "screened").mkdir()
            decisions = []
            for key, packet in packets(user, story, folder).items():
                row = dict(key=key, status="pass", reason="fixture 근거 일치", alternative_memory_sets=[],
                           citations=[dict(kind="message", id="1.1", quote="책 수선 모임")])
                row.update({name: packet[name] for name in ("packet_sha256", "snapshot_sha256", "record_sha256")})
                decisions.append(row)
            dump(root / "screened" / "book.json", {"version": "fixture", "user_id": "book", "reviewer": REVIEWER,
                 "prompt_sha256": hashlib.sha256(PROMPT.read_bytes()).hexdigest(), "items": decisions})
            screen(None, user, story, folder, config)
            path = release(root, [user], config, pilot=True)
            stats = read(path / "dataset_stats.json")
            self.assertEqual(stats["reviews"]["question"], {"pass": 2, "uncertain": 1})
            self.assertEqual(stats["quarantine_count"], 1)
            example = stats["bridge_example"]
            self.assertEqual(example["key"], "q2")
            self.assertEqual([s["action"] for s in example["steps"]], ["READ", "READ", "STOP"])
            self.assertEqual(example["steps"][-1]["stop_reason"], "sufficient_evidence")
            self.assertEqual(len(example["sources"]), 2)
            self.assertTrue(read(root / "pilot.verification.json")["passed"])
            self.assertEqual(release(root, [user], config, pilot=True), path)
            dump(folder / "accepted.json", story)
            with self.assertRaisesRegex(ValueError, "frozen inputs changed"):
                release(root, [user], config, pilot=True)


if __name__ == "__main__":
    unittest.main()
