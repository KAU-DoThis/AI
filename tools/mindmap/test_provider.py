"""Provider regressions for safe diagnostics and bounded retries without a server."""
import json
import tempfile
import unittest
from pathlib import Path

if __package__:
    from .provider import OllamaHTTPError, Provider
else:
    from provider import OllamaHTTPError, Provider


class DiagnosticsTest(unittest.TestCase):
    def test_server_text_is_redacted(self):
        raw = json.dumps({"error": "runner process crashed: exit status 0xc0000409; private prompt string"}).encode()
        msg = str(OllamaHTTPError(500, raw))
        self.assertIn("category=runner_crash", msg)
        self.assertIn("exit=0xc0000409", msg)
        self.assertNotIn("private prompt", msg)
        self.assertFalse(OllamaHTTPError(500, b'{"error":"invalid json schema"}').retryable)

    def test_exhaustion_reports_classified_root_cause(self):
        with tempfile.TemporaryDirectory() as root:
            provider = Provider(root, {"retries": 1, "retry_backoff_seconds": 0})
            def crash(route, payload=None):
                raise OllamaHTTPError(500, b'{"error":"runner process terminated"}')
            provider._http = crash
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError, "runner_crash"):
                    provider.call("review", "fixture", "fixture")
            self.assertEqual(provider.usage()["requests"][0]["requests"], 2)

    def test_exhausted_job_gets_one_lower_batch_then_replays_offline(self):
        with tempfile.TemporaryDirectory() as root:
            config = {"retries": 1, "retry_backoff_seconds": 0}
            old = Provider(root, config)
            old._identity = lambda _: "digest"
            def crash(route, payload=None):
                raise OllamaHTTPError(500, b'{"error":"runner process terminated"}')
            old._http = crash
            with self.assertRaises(RuntimeError):
                old.call("dialogue", "exhausted", "same")
            config["runner_recovery"] = {"version":"cuda-batch32-v1", "num_batch":32}
            new = Provider(root, config)
            new._identity = lambda _: "digest"
            options = []
            def succeed(route, payload=None):
                options.append(payload["options"])
                return {"model":"gemma4:12b","done":True,"done_reason":"stop","response":"{}","eval_count":3}
            new._http = succeed
            self.assertEqual({}, new.call("dialogue", "exhausted", "same"))
            self.assertEqual(options[0]["num_batch"], 32)
            record = json.loads(next((Path(root)/"cache"/"responses").glob("*.json")).read_text("utf8"))
            self.assertEqual(record["effective_options"], options[0])
            new._http = crash
            self.assertEqual({}, new.call("dialogue", "exhausted", "same"))
            self.assertEqual(3, sum(row["requests"] for row in new.usage()["requests"]))

    def test_no_repeated_recovery_after_restart(self):
        with tempfile.TemporaryDirectory() as root:
            config = {"retries":3, "retry_backoff_seconds":0, "runner_recovery":{"version":"smaller","num_batch":32}}
            def crash(route, payload=None):
                raise OllamaHTTPError(500, b'{"error":"runner process terminated"}')
            for _ in range(2):
                p = Provider(root, config)
                p._http = crash
                with self.assertRaisesRegex(RuntimeError,"runner_crash"):
                    p.call("dialogue","fixture","same")
            self.assertEqual(2,p.usage()["requests"][0]["requests"])

    def test_cpu_only_after_smaller_gpu_still_reports_illegal_access(self):
        with tempfile.TemporaryDirectory() as root:
            config = {"retries":1, "retry_backoff_seconds":0, "runner_recovery":{"version":"small","num_batch":32},
                      "cpu_runner_recovery":{"version":"cpu-once","num_batch":64,"timeout_seconds":1000}}
            seen = []
            def crash(route, payload, **kwargs):
                seen.append((payload["options"], kwargs))
                raise OllamaHTTPError(500, b'{"error":"CUDA error: an illegal memory access was encountered"}')
            for _ in range(2):
                p = Provider(root, config)
                p._identity = lambda _: "digest"
                p._http = crash
                with self.assertRaisesRegex(RuntimeError, "gpu_memory_access"):
                    p.call("dialogue","fixture","same")
            self.assertEqual([None,32,64],[opt.get("num_batch") for opt,_ in seen])
            self.assertEqual(0,seen[-1][0]["num_gpu"])
            self.assertEqual(1000,seen[-1][1]["timeout"])
            self.assertEqual(3,p.usage()["requests"][0]["requests"])
