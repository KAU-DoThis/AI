"""Generate traceable, split-frozen Korean compositional retrieval stories (CPU only)."""
import argparse
import hashlib
import json
import random
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCES = HERE / "v2_sources"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def dump(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    if path.exists():
        if path.read_text(encoding="utf-8") != payload:
            raise ValueError(f"frozen content differs: {path}")
        return
    temp = path.with_suffix(".v2.tmp")
    temp.write_text(payload, encoding="utf-8")
    temp.replace(path)


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def lines(path):
    return [s for s in path.read_text(encoding="utf-8-sig").splitlines() if s.strip() and not s.startswith("#")]


def load_inputs(config):
    labels = dict(line.split("~") for line in lines(SOURCES / "details.txt"))
    cases = []
    for split, paths in config["materials"].items():
        for name in paths:
            material = lines(SOURCES / name)
            headers = labels[name].split("|")
            if len(material) != len(headers):
                raise ValueError(f"case count and attribute mismatch: {name}")
            for row, label in zip(material, headers):
                title, kind, ask, pair_list = row.split("~")
                pairs = [p.split(">") for p in pair_list.split("|")]
                if len(pairs) != 5 or any(len(p) != 2 for p in pairs):
                    raise ValueError(title)
                cases.append(dict(title=title, kind=kind, ask=ask, pairs=pairs, attribute=label,
                                  split=split, source=name, lineage=sha(row)[:16]))
    books = {split: [] for split in config["materials"]}
    for line in lines(SOURCES / "daybooks.txt"):
        split, name, facts = line.split("~")
        data = facts.split("|")
        if len(data) != 6:
            raise ValueError(name)
        books[split].append((name, data))
    return cases, books


def prepare(config, cases, books):
    manifest = {"version": config["version"], "seed": config["seed"], "users": [],
                "source_sha256": {f.name:hashlib.sha256(f.read_bytes()).hexdigest()
                                  for f in sorted(SOURCES.iterdir()) if f.is_file()}}
    occupations = ["대학생", "교대 근무", "사무직", "프리랜서", "취업 준비", "일과 학업 병행", "자영업"]
    homes = ["혼자 생활", "친구와 거주", "가족과 생활", "형제와 함께 생활"]
    incomes = ["월급 중심", "불규칙한 수입", "주별 정산", "학기마다 큰 지출"]
    voices = ["간결한 반말", "자세한 반말", "해요체"]
    for i, case in enumerate(cases, start=1):
        stem = case["lineage"]
        rng = random.Random(config["seed"] + i * 8309)
        selected = rng.sample([n for n,_ in books[case["split"]]], 2)
        manifest["users"].append(dict(user_id=f"v2u{i:03}", persona_id=f"v2p{i:03}",
            scenario_family_id="family-"+stem, generation_parent_id="origin-"+stem, split=case["split"],
            traits=dict(situation=rng.choice(occupations), home=rng.choice(homes), income=rng.choice(incomes),
                        register=rng.choice(voices), interest=case["title"], daybooks=selected),
            shared_daybook_origins=[case["split"]+"/"+n for n in selected],
            episode_origins=[sha(case["title"]+"\n"+cue+"\n"+answer)[:24] for cue,answer in case["pairs"]]))
    folds = {s:sum(c["split"] == s for c in cases) for s in config["materials"]}
    if folds != config["split_targets"] or len({c["lineage"] for c in cases}) != len(cases):
        raise ValueError(f"frozen lineage size mismatch: {folds}")
    return manifest


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage", choices=["freeze", "generate"])
    p.add_argument("--users", nargs="+")
    p.add_argument("--config", type=Path, default=SOURCES / "config.json")
    args = p.parse_args()
    config = read(args.config)
    cases, books = load_inputs(config)
    root = HERE / config["root"]
    manifest = prepare(config, cases, books)
    dump(root / "split_manifest.json", manifest)
    if args.stage == "freeze":
        print(f"Frozen {len(cases)} independent user story premises, {sum(len(c['pairs']) for c in cases)} authored events.")
        return
    from v2_story import build
    from compiler import compile_user
    counts = {}
    for case, meta in zip(cases, manifest["users"]):
        if args.users and meta["user_id"] not in args.users:
            continue
        story = build(config, case, meta, dict(books[case["split"]]))
        tables = compile_user(meta, story)
        for name, rows in tables.items():
            counts[name] = counts.get(name, 0) + len(rows)
        dump(root / "users" / meta["user_id"] / "story.json", story)
    print(json.dumps(counts, ensure_ascii=False))


if __name__ == "__main__":
    main()
