"""Isolated rule-built corruption fixtures. These rows never enter a release."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

try:
    from .compiler import compile_user, memory_snapshot
    from .validate import validate_directory, validate_tables
except ImportError:  # unittest discover from this directory
    from compiler import compile_user, memory_snapshot
    from validate import validate_directory, validate_tables


def persona(uid, split):
    return {"user_id": uid, "persona_id": f"p.{uid}", "scenario_family_id": f"f.{uid}",
            "generation_parent_id": f"g.{uid}", "split": split, "traits": {}}


def sample():
    return {
        "sessions": [
            ["수민이랑 4월에 책 수선 모임을 열기로 했어요.", "어디서 만날 계획이에요?",
             "책방 지하의 긴 작업대를 빌렸어요.", "책방 지하군요."],
            ["지하 대신 동네 공방으로 예약을 바꿨어요.", "왜 바꿨어요?",
             "빛이 잘 들어와서 책등 색을 고르기 편해요.", "밝은 작업대에서 만나겠네요."],
            ["처음 예약한 장소는 기억에서 지워 주세요.", "요청을 확인했어요."],
        ],
        "memories": [
            {"source": ["1.1"], "event_time": "2026-04-01"},
            {"source": ["1.3"]},
            {"source": ["2.1"], "relation": {"kind": "corrects", "target": "m2"}},
            {"source": ["2.3"]},
            {"source": ["3.1"], "relation": {"kind": "deletes", "target": "m2"}},
        ],
        "questions": [
            {"at": "1.4", "recent": [], "type": "direct", "query": "장소가 어디죠?",
             "sets": [["m2"]], "reason": "예약한 장소."},
            {"at": "2.4", "recent": [], "type": "chain", "query": "새 장소와 바꾼 이유가 뭐였죠?",
             "sets": [["m3", "m4"]], "requires": {"m4": ["m3"]}, "reason": "변경한 장소와 이유."},
            {"at": "3.2", "recent": ["3.1"], "type": "empty", "query": "피아노 선생님 이름 기억해요?",
             "sets": [], "stop": "no_useful_memory", "reason": "관련 출처가 없다."},
        ],
    }


def other_user():
    story = {"sessions": [["구운 파프리카를 잘게 썰어 병에 담았어.", "저녁에 쓰려고?"]],
             "memories": [{"source": ["1.1"]}],
             "questions": [{"at": "1.2", "recent": [], "type": "direct", "query": "무얼 병에 담았지?",
                            "sets": [["m1"]], "reason": "요리 재료."}]}
    return compile_user(persona("kitchen", "validation"), story)


def merge(left, right):
    return {key: rows + right[key] for key, rows in left.items()}


class ValidatorTests(unittest.TestCase):
    def setUp(self):
        self.meta = persona("book", "train")
        self.rows = compile_user(self.meta, sample())

    def assert_violation(self, code, rows=None):
        result = validate_tables(self.rows if rows is None else rows)
        self.assertIn(code, [error["code"] for error in result["errors"]], result)

    def test_clean_snapshot_future_event_known_before_occurrence(self):
        self.assertTrue(validate_tables(self.rows)["passed"])
        ms = self.rows["memories"]
        queries = self.rows["queries"]
        before, corrected, erased = [memory_snapshot(ms, "book", q["as_of"]) for q in queries]
        self.assertIn(ms[0]["memory_id"], before)
        self.assertEqual(before[ms[1]["memory_id"]], "active")
        self.assertEqual(corrected[ms[1]["memory_id"]], "corrected")
        self.assertNotIn(ms[1]["memory_id"], erased)

    def test_user_isolation(self):
        complete = merge(self.rows, other_user())
        self.assertTrue(validate_tables(complete)["passed"])
        complete["queries"][0]["available_memory_ids"].append(complete["memories"][-1]["memory_id"])
        self.assert_violation("candidate_snapshot", complete)

    def test_source_roles_and_nonexistent_turn(self):
        self.rows["memories"][1]["source_message_ids"] = [self.rows["messages"][1]["message_id"]]
        self.assert_violation("source_role")
        self.rows["memories"][1]["source_message_ids"] = ["0" * 32]
        self.assert_violation("source_reference")

    def test_foreign_and_future_recent(self):
        complete = merge(self.rows, other_user())
        complete["queries"][0]["recent_message_ids"] = [complete["messages"][-1]["message_id"]]
        self.assert_violation("recent_owner_time", complete)
        self.rows["queries"][0]["recent_message_ids"] = [self.rows["messages"][-1]["message_id"]]
        self.assert_violation("recent_owner_time")

    def test_foreign_source(self):
        complete = merge(self.rows, other_user())
        complete["memories"][0]["source_message_ids"] = [complete["messages"][-2]["message_id"]]
        self.assert_violation("source_owner", complete)

    def test_future_revision_and_erased_memory(self):
        rows = self.rows
        rows["queries"][0]["available_memory_ids"].append(rows["memories"][2]["memory_id"])
        rows["queries"][2]["available_memory_ids"].append(rows["memories"][1]["memory_id"])
        result = validate_tables(rows)
        self.assertEqual(sum(e["code"] == "candidate_snapshot" for e in result["errors"]), 2)

    def test_relation_time_and_conflict(self):
        mem = self.rows["memories"][-1]
        mem["relation"]["effective_at"] = self.rows["memories"][0]["available_at"]
        self.assert_violation("relation_time")
        mem["relation"]["effective_at"] = mem["available_at"]
        mem["relation"]["kind"] = "cancels"
        self.assert_violation("relation_state")

    def test_nested_calendar_time(self):
        self.rows["memories"][-1]["relation"]["effective_at"] = "2026-02-30T18:00:00+09:00"
        self.assert_violation("row_schema")
        self.rows["memories"][-1]["relation"]["effective_at"] = self.rows["memories"][-1]["available_at"]
        self.rows["memories"][-1]["event_time"] = "2026-02-30T18:00:00+09:00"
        self.assert_violation("row_schema")

    def test_gold_reentry(self):
        chain_sid = self.rows["states"][3]["state_id"]
        ans = next(g for g in self.rows["answers"] if g["state_id"] == chain_sid)
        ans["acceptable_next_memory_ids"].append(self.rows["states"][3]["selected_memory_ids"][0])
        self.assert_violation("no_repeated_reads")

    def test_unreachable_path_and_missing_alternative(self):
        story = sample()
        story["questions"][1].pop("requires")
        self.rows = compile_user(self.meta, story)
        self.rows["answers"][2]["acceptable_next_memory_ids"].pop()
        self.assert_violation("gold_next")
        self.rows["states"].pop(3)
        self.assert_violation("trajectory_coverage")

    def test_stop_has_no_target_or_private_payload(self):
        self.rows["answers"][-1]["acceptable_next_memory_ids"] = [self.rows["memories"][0]["memory_id"]]
        self.assert_violation("row_schema")
        self.rows["answers"][-1]["acceptable_next_memory_ids"] = []
        self.rows["queries"][0]["persona"] = {"hidden": True}
        self.assert_violation("row_schema")

    def test_split_and_lineage(self):
        complete = merge(self.rows, other_user())
        complete["personas"][1]["generation_parent_id"] = self.meta["generation_parent_id"]
        self.assert_violation("split_lineage", complete)
        manifest = {"version": "fixture", "users": [dict(self.meta, split="test")]}
        report = validate_tables(self.rows, manifest)
        self.assertIn("manifest_assignment", [e["code"] for e in report["errors"]])

    def test_near_clone_across_splits(self):
        story = sample()
        story["sessions"][0][0] = story["sessions"][0][0].replace("수민", "아린").replace("4월", "11월")
        dup = compile_user(persona("near", "test"), story)
        self.assert_violation("duplicate_history", merge(self.rows, dup))

    def test_digest_and_persisted_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for key, rows in self.rows.items():
                (directory / f"{key}.jsonl").write_text(
                    "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
            (directory / "split_manifest.json").write_text(
                json.dumps({"version": "fixture", "users": [self.meta]}), encoding="utf-8")
            hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.iterdir()}
            (directory / "hashes.json").write_text(json.dumps({"version": "fixture", "sha256": hashes}))
            self.assertTrue(validate_directory(directory)["passed"])
            with (directory / "queries.jsonl").open("a", encoding="utf-8") as file:
                file.write("\n")
            report = validate_directory(directory)
            self.assertIn("file_sha256", [e["code"] for e in report["errors"]])


if __name__ == "__main__":
    unittest.main()
