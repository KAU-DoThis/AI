"""Local Ollama JSON calls with content-addressed responses and a durable usage ledger."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path
from urllib.parse import urlparse


DEFAULT_MODELS = {"dialogue": "gemma4:12b", "annotation": "gemma4:12b", "review": "qwen3.5:9b"}
LOCAL_DIGESTS = {"gemma4:12b": "6114515d63c1", "qwen3.5:9b": "6488c96fa5fa"}


class OllamaHTTPError(RuntimeError):
    def __init__(self, status, response):
        # The server may echo part of a request. Keep only allowlisted diagnostic categories.
        try:
            detail = json.loads(response).get("error", "")
            detail = detail if isinstance(detail, str) else ""
        except (AttributeError, UnicodeDecodeError, json.JSONDecodeError):
            detail = ""
        classes = [
            ("gpu_memory_access", r"illegal memory access|misaligned address|unspecified launch failure"),
            ("out_of_memory", r"out of memory|failed to allocate|unable to allocate|requires more .*memory|cudaMalloc"),
            ("context_limit", r"context (?:window|length).*(?:exceed|limit)|(?:too long|exceed).*context|prompt too long"),
            ("schema_or_grammar", r"grammar|json schema|invalid schema|invalid format|invalid.*schema"),
            ("runner_crash", r"runner.*(?:exit|terminat|crash)|exit status|cuda error|signal:|unexpected EOF"),
            ("runner_disconnected", r"connection.*(?:reset|refused|closed)|\bEOF\b|broken pipe"),
            ("missing_model", r"model.*not found|no such model"),
            ("busy", r"overload|queue.*full|too many requests"),
        ]
        category = next((label for label, pattern in classes if re.search(pattern, detail, re.I)), "unclassified")
        exit_code = re.search(r"exit status (0x[0-9a-f]{1,8}|\d{1,5})\b", detail, re.I)
        suffix = f", exit={exit_code.group(1)}" if exit_code else ""
        super().__init__(f"Ollama HTTP {status}, category={category}{suffix}, inspected_response_bytes={len(response)}")
        self.retryable = (status in {408, 429} or status >= 500) and category not in {"schema_or_grammar","context_limit","missing_model"}


def _runner_failure(problem):
    return any(fragment in (problem or "") for fragment in (
        "category=gpu_memory_access", "category=out_of_memory", "category=runner_crash",
        "category=runner_disconnected", "HTTPError: HTTP Error 500: Internal Server Error",
    ))


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _atomic_json(path, value):
    tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(canonical(value) + "\n", encoding="utf-8")
    os.replace(tmp, path)


class Provider:
    """Pass a run directory and provider settings. A cache hit works completely offline."""

    def __init__(self, root, config):
        self.root = Path(root)
        self.cfg = config.get("provider", config)
        cfg = self.cfg
        self.models = {**DEFAULT_MODELS, **cfg.get("models", {})}
        self.pins = {**LOCAL_DIGESTS, **cfg.get("model_digests", {})}
        self.cache = self.root / "cache" / "responses"
        self.cache.mkdir(parents=True, exist_ok=True)
        (self.root / "runs").mkdir(parents=True, exist_ok=True)
        self.database = self.root / "runs" / "provider.sqlite3"
        self.timeout = int(cfg.get("timeout_seconds", 300))
        self.limit = int(cfg.get("max_requests", 420))
        self.cap = int(cfg.get("max_output_tokens", 8000))
        self.total = int(cfg.get("max_total_output_tokens", 1_500_000))
        self.slots = int(cfg.get("concurrency", 1))
        self.retries = int(cfg.get("retries", 1))
        self.backoff = float(cfg.get("retry_backoff_seconds", 2))
        self.recovery = cfg.get("runner_recovery", {})
        self.cpu_recovery = cfg.get("cpu_runner_recovery", {})
        if self.recovery:
            if not self.recovery.get("version") or int(self.recovery.get("num_batch", 0)) < 1:
                raise ValueError("runner_recovery requires version and a positive num_batch")
            if set(self.recovery) - {"version", "num_batch"}:
                raise ValueError("runner_recovery accepts only version and num_batch")
        if self.cpu_recovery:
            cpu = self.cpu_recovery
            if (not self.recovery or not cpu.get("version") or cpu["version"] == self.recovery["version"]
                    or int(cpu.get("num_batch", 0)) < 1 or int(cpu.get("timeout_seconds", 0)) < 1
                    or set(cpu) - {"version", "num_batch", "timeout_seconds"}):
                raise ValueError("CPU retry needs a distinct version, num_batch, timeout_seconds and GPU retry")
        if min(self.timeout, self.limit, self.cap, self.total, self.slots) < 1 or self.retries < 0 or self.backoff < 0:
            raise ValueError("provider budgets must be positive and retries nonnegative")
        self.url = cfg.get("base_url", "http://127.0.0.1:11434").rstrip("/")
        parsed = urlparse(self.url)
        if (parsed.scheme != "http" or parsed.hostname not in ("localhost", "127.0.0.1", "::1")
                or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment):
            raise ValueError("base_url must be a loopback Ollama HTTP origin")
        self.tags = {}
        self.version = None
        self.model_lock = threading.Lock()
        with closing(self._db()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS requests (
                id INTEGER PRIMARY KEY, signature TEXT, stage TEXT, job TEXT, model TEXT,
                started REAL, finished REAL, status TEXT, cap INTEGER, input_tokens INTEGER,
                output_tokens INTEGER, duration_ns INTEGER, error TEXT)""")
            db.execute("CREATE INDEX IF NOT EXISTS by_signature ON requests(signature)")
            db.execute("""CREATE TABLE IF NOT EXISTS cache_hits
                (signature TEXT PRIMARY KEY, stage TEXT, hits INTEGER DEFAULT 0)""")
            columns = {c[1] for c in db.execute("PRAGMA table_info(requests)")}
            for name, typ in (("recovery_version", "TEXT"), ("effective_options", "TEXT"), ("retryable", "INTEGER"),
                              ("expires_at", "REAL")):
                if name not in columns:
                    db.execute(f"ALTER TABLE requests ADD COLUMN {name} {typ}")
            db.commit()

    def _db(self):
        return sqlite3.connect(self.database, timeout=60, isolation_level=None)

    def _http(self, route, payload=None, *, timeout=None):
        data = None if payload is None else canonical(payload).encode("utf-8")
        request = urllib.request.Request(self.url + route, data=data, headers={"Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=timeout or self.timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                raise OllamaHTTPError(error.code, error.read(8192)) from None

    def _identity(self, model):
        with self.model_lock:
            if not self.tags:
                self.tags = {m["name"]: m["digest"] for m in self._http("/api/tags")["models"]}
                self.version = self._http("/api/version")["version"]
            digest = self.tags.get(model)
            if not digest or not digest.startswith(self.pins.get(model, "")):
                raise RuntimeError(f"installed Ollama model missing or digest changed: {model}")
            return digest

    def _reserve(self, signature, stage, key, model, cap, path, options):
        with closing(self._db()) as db:
            db.execute("BEGIN IMMEDIATE")
            # A dead worker may have consumed its whole reservation on the server.
            now = time.time()
            db.execute("""UPDATE requests SET status='interrupted',finished=? WHERE
                       status='running' AND COALESCE(expires_at, started+?)<?""", (now, self.timeout + 60, now))
            if path.exists():
                db.execute("""INSERT INTO cache_hits VALUES (?,?,1) ON CONFLICT(signature)
                           DO UPDATE SET hits=hits+1""", (signature, stage))
                db.commit()
                return "cached"
            running = db.execute("SELECT signature FROM requests WHERE status='running'").fetchall()
            if len(running) >= self.slots or (signature,) in running:
                db.commit()
                return "waiting"
            past = db.execute("""SELECT error,recovery_version,retryable FROM requests
                              WHERE signature=? ORDER BY id""", (signature,)).fetchall()
            last_error, last_version, retryable = past[-1] if past else (None, None, None)
            version = self.recovery.get("version")
            recover = (version and _runner_failure(last_error) and
                       all(previous_version != version for _, previous_version, _ in past))
            cpu = self.cpu_recovery
            use_cpu = (cpu and last_version == version and "category=gpu_memory_access" in (last_error or "")
                       and all(v != cpu["version"] for _, v, _ in past))
            if retryable == 0 or (not recover and not use_cpu and (len(past) > self.retries or last_version)):
                raise RuntimeError(f"retry limit reached for {stage}/{key}: {last_error or 'interrupted request'}")
            used, tokens = db.execute("SELECT COUNT(*),COALESCE(SUM(COALESCE(output_tokens,cap)),0) FROM requests").fetchone()
            if used >= self.limit or tokens + cap > self.total:
                raise RuntimeError("provider run budget exhausted")
            effective = dict(options)
            timeout = self.timeout
            recovery = None
            if recover:
                effective["num_batch"] = int(self.recovery["num_batch"])
                recovery = version
            if use_cpu:
                effective.update(num_batch=int(cpu["num_batch"]), num_gpu=0)
                timeout, recovery = int(cpu["timeout_seconds"]), cpu["version"]
            row = db.execute("""INSERT INTO requests(signature,stage,job,model,started,status,cap,recovery_version,effective_options,expires_at)
                          VALUES(?,?,?,?,?,'running',?,?,?,?)""",
                          (signature,stage,key,model,now,cap,recovery,canonical(effective),now + timeout + 60)).lastrowid
            db.commit()
            return row, effective, recovery, len(past) + 1, timeout

    def call(self, stage, key, prompt, *, schema=None, max_tokens=None):
        model = self.models[stage]
        cap = self.cap if max_tokens is None else min(int(max_tokens), self.cap)
        if cap < 1 or not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("a positive output token cap and a nonempty prompt are required")
        cfg = self.cfg
        temperatures = cfg.get("temperatures", {"review": 0.0, "annotation": 0.1, "dialogue": 0.75})
        payload = {
            "model": model, "prompt": prompt, "stream": False, "think": False, "format": schema or "json",
            "options": {"seed": int(cfg.get("seed", 1701)), "temperature": temperatures.get(stage, 0.1),
                        "num_ctx": int(cfg.get("context_window", 24576)), "num_predict": cap},
        }
        signature = hashlib.sha256(canonical([stage, key, self.pins.get(model), payload]).encode()).hexdigest()
        path = self.cache / f"{signature}.json"
        while True:
            ticket = self._reserve(signature, stage, key, model, cap, path, payload["options"])
            if ticket == "cached":
                record = json.loads(path.read_text(encoding="utf-8"))
                if record["signature"] != signature or record["request"] != payload:
                    raise ValueError("response cache does not match request")
                return json.loads(record["response"])
            if ticket == "waiting":
                time.sleep(0.3)
                continue
            ticket, effective, recovery_version, attempts, timeout = ticket
            actual_request = {**payload, "options": effective}
            reply = {}
            status, problem = "failed", None
            retryable = True
            try:
                digest = self._identity(model)
                reply = (self._http("/api/generate", actual_request, timeout=timeout)
                         if timeout != self.timeout else self._http("/api/generate", actual_request))
                result = json.loads(reply["response"])
                if reply.get("done_reason") != "stop" or not reply.get("done"):
                    raise ValueError(f"incomplete response ({reply.get('done_reason')})")
                record = {k: v for k, v in reply.items() if k not in ("context", "thinking")}
                record.update(signature=signature, stage=stage, key=key, request=payload,
                              effective_options=effective, recovery_version=recovery_version, timeout_seconds=timeout,
                              model_digest=digest, ollama_version=self.version)
                _atomic_json(path, record)
                status = "ok"
            except (ValueError, KeyError, OSError, RuntimeError) as exc:
                problem = f"{type(exc).__name__}: {exc}"
                retryable = not isinstance(exc, OllamaHTTPError) or exc.retryable
                if reply:
                    failed = {k: v for k, v in reply.items() if k not in ("context", "thinking")}
                    _atomic_json(self.cache / f"{signature}.failed-{ticket}.json",
                                 {"request": actual_request, "error": problem, "response": failed})
            finally:
                with closing(self._db()) as db:
                    db.execute("""UPDATE requests SET finished=?,status=?,input_tokens=?,output_tokens=?,
                            duration_ns=?,error=?,retryable=? WHERE id=?""",
                               (time.time(), status, reply.get("prompt_eval_count"), reply.get("eval_count"),
                                reply.get("total_duration"), problem, int(retryable), ticket))
            if status == "ok":
                return result
            can_recover = self.recovery and not recovery_version and _runner_failure(problem)
            allow_cpu = (self.cpu_recovery and recovery_version == self.recovery["version"]
                         and "category=gpu_memory_access" in problem)
            if not retryable or (not allow_cpu and (recovery_version or (not can_recover and attempts > self.retries))):
                raise RuntimeError(f"{stage}/{key}: {problem}")
            time.sleep(min(20, self.backoff * 2 ** (attempts - 1)))

    def usage(self):
        with closing(self._db()) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""SELECT stage,model,status,COUNT(*) AS requests,
                SUM(input_tokens) AS input_tokens,SUM(output_tokens) AS output_tokens,
                SUM(output_tokens IS NULL) AS unmetered_requests FROM requests GROUP BY stage,model,status""")
            return {"requests": [dict(row) for row in rows],
                    "cache_hits": dict(db.execute("SELECT stage,SUM(hits) FROM cache_hits GROUP BY stage"))}
