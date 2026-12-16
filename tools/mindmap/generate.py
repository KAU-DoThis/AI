"""Generate and audit a frozen, user-partitioned Korean recall corpus."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random

if __package__:
    from .provider import Provider
else:
    from provider import Provider

HERE = Path(__file__).resolve().parent
AXES = {
    "생활": ["대학생", "취업 준비", "사무직", "교대 근무", "프리랜서", "직장·학업 병행"],
    "수지 리듬": ["고정 월급", "프로젝트 단위 수입", "분기별 큰 지출", "주 단위 생활비", "계절별 수입", "불규칙한 공동생활비 정산"],
    "관심": ["러닝", "게임", "독서", "기차 여행", "요리", "공연", "악기", "식물"],
    "환경": ["혼자 생활", "가족과 동거", "친구와 합가", "주말마다 친구를 만남", "본가와 거처를 오감", "이웃과 자주 왕래"],
    "목표": ["구매 준비", "휴가 준비", "생활비 관리", "특별한 목표 없음", "작은 작품 완성", "규칙적으로 쉬기"],
    "말투": ["짧게 대답", "자세한 설명", "맥락을 종종 생략", "농담을 섞음", "생각하며 계획을 바꿈", "사물에 별명을 붙임"],
    "기대": ["공감", "가벼운 잡담", "예전에 한 이야기 이어가기", "구체적인 도움"]
}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def plan(config):
    scenarios = read(HERE / "scenarios.json")
    splits = [s for s, count in config["split_sizes"].items() for _ in range(count)]
    if len(splits) > len(scenarios) or len(splits) < 1:
        raise ValueError("설정 인원에 맞는 독립 시나리오를 scenarios.json에 준비하세요.")
    rng = random.Random(config["seed"])
    columns = {}
    for axis, values in AXES.items():
        column = (values * ((len(splits) + len(values) - 1) // len(values)))[:len(splits)]
        rng.shuffle(column)
        columns[axis] = column
    users, assigned = [], {}
    for i, split in enumerate(splits):
        family, outline = scenarios[i]
        if assigned.setdefault(family, split) != split:
            raise ValueError("동일 이야기의 변형을 한 split에 배정하세요.")
        fid = hashlib.sha256(family.encode()).hexdigest()[:12]
        users.append(dict(user_id=f"u{i+1:02}", persona_id=f"p{i+1:02}",
                          scenario_family_id="f"+fid, generation_parent_id="g"+fid, split=split,
                          traits={a:c[i] for a,c in columns.items()}, outline=outline))
    return users


def manifest(config, users):
    return {"version":config["version"], "users":[{k:v for k,v in u.items() if k not in {"traits","outline"}} for u in users]}


def prompt(name):
    return (HERE / "prompts" / f"{name}.txt").read_text(encoding="utf-8").strip()


def array(items, **kw):
    return {"type":"array","items":items,**kw}


def obj(**fields):
    return {"type":"object","properties":fields,"required":list(fields),"additionalProperties":False}


STR = {"type":"string"}


def dialogue(provider, user, config):
    n = config["sessions_per_user"]
    lo, hi = config["messages_per_session"]
    pilot_format = user["user_id"] in config["pilot_dialogue_format_users"]
    if pilot_format:
        schema = obj(sessions=array(array(STR,minItems=lo,maxItems=hi),minItems=n,maxItems=n))
        template = "dialogue"
    else:
        rng = random.Random(f'{config["seed"]}/{user["user_id"]}/lengths')
        session_fields = {}
        for s in range(1,n+1):
            length = round(rng.triangular(lo,hi,min(hi,max(lo,6))))
            fields = {"exchanges":array(obj(a_user=STR,b_assistant=STR),minItems=length//2,maxItems=length//2)}
            if length % 2:
                fields["last_user"] = STR
            session_fields[f"s{s}"] = obj(**fields)
        schema = obj(**session_fields)
        template = "dialogue_roles"
    instructions = prompt(template) + "\n" + compact({"세션 수":n,"세션당 발화 수 범위":[lo,hi],
                                   "페르소나":user["traits"],"사건 계획":user["outline"]})
    value = provider.call("dialogue",user["user_id"],instructions,schema=schema,max_tokens=5600)
    if pilot_format:
        sessions = value["sessions"]
    else:
        sessions = []
        for s in range(1,n+1):
            row = value[f"s{s}"]
            turns = [p[k] for p in row["exchanges"] for k in ("a_user","b_assistant")]
            if "last_user" in row:
                turns.append(row["last_user"])
            sessions.append(turns)
    if len(sessions)!=n or any(not lo<=len(s)<=hi or any(not t.strip() for t in s) for s in sessions):
        raise ValueError("대화의 세션·발화 수 또는 빈 발화")
    return sessions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["dialogue","annotation","audit","repair","reaudit","adjudicate","additional","screen","release","all"])
    parser.add_argument("--config",type=Path,default=HERE/"config.json")
    parser.add_argument("--pilot",action="store_true")
    parser.add_argument("--users", nargs="+", help="선택한 사용자 단계만 재개 (예: u16 u17)")
    args = parser.parse_args()
    config = read(args.config)
    users = plan(config)
    root = HERE / "runs" / config["version"]
    # The pilot was frozen before the complete run. Its two users also appear
    # in the full corpus, with additional questions and new final reviews.
    if args.pilot and args.stage=="all" and not args.users and (root/"pilot").is_dir():
        from validate import validate_directory
        report = validate_directory(root/"pilot")
        if not report["passed"]:
            raise ValueError(f"기존 파일럿 검증 실패: {report['errors'][:3]}")
        print("기존 파일럿 파일과 해시 검증 완료:", root/"pilot")
        return
    fixed = manifest(config, users)
    manifest_file = root / "split_manifest.json"
    if manifest_file.exists() and read(manifest_file)!=fixed:
        raise ValueError("기존 분할이 달라졌습니다. 새 데이터 버전을 지정하세요.")
    save(manifest_file, fixed)
    provider = Provider(root, config)
    selected = users[:config["pilot_users"]] if args.pilot else users
    if args.users:
        requested = set(args.users)
        if args.stage in {"all","release"} or not requested <= {u["user_id"] for u in selected}:
            parser.error("--users는 유효한 사용자에 대한 개별 생성·검수 단계에서 사용하세요.")
        selected = [u for u in selected if u["user_id"] in requested]
    stages = ["dialogue","annotation","audit","repair","reaudit","adjudicate","additional","screen","release"] if args.stage=="all" else [args.stage]
    for stage in stages:
        if stage=="release":
            from release import release
            release(root, selected, config, pilot=args.pilot)
            continue
        for u in selected:
            uid = u["user_id"]
            folder = root/"users"/uid
            print(stage, uid, flush=True)
            if stage=="dialogue":
                save(folder/"dialogue.json", dialogue(provider,u,config))
            elif stage=="annotation":
                from annotate import annotate
                save(folder/"story.json", annotate(provider,u,read(folder/"dialogue.json"),config))
            elif stage=="adjudicate":
                from adjudicate import adjudicate
                adjudicate(provider,u,read(folder/"story.json"),folder,config)
            elif stage=="screen":
                from screen import screen
                screen(provider,u,read(folder/"story.json"),folder,config)
            elif stage=="additional" and not args.pilot:
                from additional import additional
                additional(provider,u,read(folder/"story.json"),folder,config)
            elif stage=="additional":
                continue
            else:
                from audit import audit, repair, reaudit
                {"audit":audit,"repair":repair,"reaudit":reaudit}[stage](
                    provider,u,read(folder/"story.json"),folder,config)


if __name__=="__main__":
    main()
