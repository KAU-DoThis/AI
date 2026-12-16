"""Replay two historical false positives and a grounded positive control on frozen inputs."""
import json
from generate import HERE, read, save
from provider import Provider
from review import _blind


def main():
    config = read(HERE / "config.json")
    root = HERE / "runs" / config["version"]
    provider = Provider(root, config)
    fixtures = {
        "b237a3d7aa2c38f0765b8c557e7aba94ae4ce161570a0bc336894bdd5222d369": ("q6",False),
        "9adc1cec353872868b1c0aa7f304291c23625276650276921d7e6d499321730a": ("q10",False),
        "783b8fb9c0d46a32bc117cf286fdf4030dbe667fd270ee3b18696c024f36efe3": ("q1",True),
    }
    checks = []
    for signature, (key, expected_agreement) in fixtures.items():
        frozen = read(root / "cache" / "responses" / (signature + ".json"))
        packet = json.loads(frozen["request"]["prompt"].splitlines()[-1])
        original = json.loads(frozen["response"])[key]
        item = next(q for q in packet["questions"] if q["key"] == key)
        solution, mismatch = _blind(provider, "pilot-regression", key, packet["as_of"],
                                    packet["available_memories"], [item])[key]
        checks.append({"frozen_source_response": signature, "question": item, "original_verdict": original,
                       "blind_solution": solution, "mismatch": mismatch, "expected_agreement": expected_agreement})
    save(root / "calibration" / "blind_regression.json", checks)
    print([(row["question"]["key"], row["original_verdict"]["status"], row["mismatch"]) for row in checks])
    if not all(row["original_verdict"]["status"] == "pass" and
               (row["mismatch"] is None) == row["expected_agreement"] for row in checks):
        raise SystemExit("blind gate failed a pilot regression")


if __name__ == "__main__":
    main()
