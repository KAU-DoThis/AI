"""Rebuild the Korean results report from the frozen release and measured artifacts."""
import gzip
import json
from datetime import datetime, timedelta, timezone
from statistics import fmean, median, stdev
from mindmap_fintris.compiler import _id

from .evaluate import HERE, checkpoint, digest, lines, read, read_lock


VERSION = "fintris-recall-ko-v2"
ROOT = HERE.parent
DATA = ROOT/"data"/VERSION
ART = HERE/"artifacts"/VERSION
EVAL = ART/"evaluation"
SHORT = {"sufficient_evidence":"근거 확보", "no_useful_memory":"기억 없음",
         "current_context_sufficient":"현재 대화 충분", "max_steps":"횟수 상한", "empty_candidates":"후보 소진"}


def table(columns, rows):
    def row(values):
        return "| " + " | ".join(str(v).replace("|","∣").replace("\n"," ") for v in values) + " |"
    return "\n".join([row(columns), row(["---"]*len(columns)), *(row(r) for r in rows)])


def values(results, key, *fields):
    output = []
    for seed in results.values():
        data = seed[key]
        for field in fields:
            data = data[field]
        if data is not None:
            output.append(data)
    return output


def rate(results, key, *fields, spread=False, scale=100):
    measured = [v*scale for v in values(results, key, *fields)]
    if not measured:
        return "—"
    avg = fmean(measured)
    if spread and len(measured)>1:
        return f"{avg:.1f} ± {stdev(measured):.1f}"
    return f"{avg:.2f}" if scale == 1 else f"{avg:.1f}"


def write_report():
    lock = read_lock(ART, DATA)
    stats, freeze = read(DATA/"dataset_stats.json"), read(DATA/"freeze.json")
    frozen_kst = datetime.fromisoformat(freeze["utc"]).astimezone(timezone(timedelta(hours=9)))
    test, valid = read(EVAL/"test.json"), read(EVAL/"validation.json")
    latency = read(EVAL/"latency.json")
    if set(test)!=set(valid) or set(test)!=set(map(str,read(HERE/"config.json")["seeds"])):
        raise ValueError("incomplete seed coverage")
    if latency["validation_lock_sha256"]!=digest(EVAL/"validation_selection.json"):
        raise ValueError("timings use another validation selection")
    code = lock["selected"]
    flow = lock["best_flow"]
    keys = list(next(iter(test.values())))
    first = next(iter(test.values()))[code]
    rep = lock["representative_seeds"][code]
    seeds = {s:read(ART/f"seed_{s}"/"training.json") for s in test}
    cfg = next(iter(seeds.values()))["config"]
    sample = first["rollout"]
    step = first["step"]
    prefix = f"artifacts/{VERSION}"
    winner = checkpoint(ART/f"seed_{rep}", "D" if code.startswith("D") else code)
    title = ("Flow Matching, Euler "+code[1:]+"회" if code.startswith("D") else
             {"A":"벡터 검색","B":"반복 검색","B_graph":"그래프 반복 검색","C":"직접 예측 신경망"}[code])
    sections = ["# 초불이의 순차 기억 회수 모델 학습 결과",
      f"검증 분할에서 선택한 **{title} ({code})**의 독립 시험 엄격 성공률은 **{rate(test,code,'rollout','strict_success',spread=True)}%**, "
      f"순차 문항 성공률은 **{rate(test,code,'rollout','gated_success',spread=True)}%**였다. "
      f"전체 {sample['queries']}문항 가운데 순차 문항은 {sample['gated_queries']}개였다. "
      f"실행할 대표 체크포인트는 검증에서 고른 seed {rep}이며 선택한 적분 횟수가 저장돼 있다. "
      f"[선정 체크포인트]({prefix}/selected.pt) · [학습 당시 가중치]({winner.relative_to(HERE).as_posix()}) · "
      f"[선정 기록]({prefix}/evaluation/validation_selection.json)",
      "## 데이터와 시험 분할",
      table(["분할","가상 사용자","기억","문항","독립 순차","탐색 상태","동일 깊이 대조 문항"],[
          [s,*[f"{r[k]:,}" for k in ("personas","memories","queries","independent_bridges","states","equal_depth_contrast_queries")]]
          for s,r in [(split,stats["splits"][split]) for split in ("train","validation","test")]+[("합계",stats["total"])]
      ]),
      f"사용자·시나리오 계보별로 분할했다. 각 순차 문항에는 첫 단서, 중간 대상, 다음 출처, 경쟁 후보, 독립 검수 풀이가 있다. "
      f"같은 문항의 여러 탐색 상태는 한 번만 센다. 원안 {stats['proposed']['queries']:,}문항에 대해 출처 검수와 "
      f"익명 ID를 사용한 독립 의미 검수를 거쳤다. 시험 분할 동결 시각은 {frozen_kst:%Y-%m-%d %H:%M:%S} KST이고, "
      f"시험 데이터 지문은 `{freeze['test_sha256']}`이다. [목표·실제 수량과 격리 사유](../data/{VERSION}/REPORT.md) · "
      f"[검증용 순차 근거](../data/{VERSION}/bridge_evidence.jsonl)",
      "v2는 Codex가 작성한 사건과 생활 소재를 결정적 생성기로 한국어 대화에 배치한 통제 데이터다. "
      "질문 원안의 제안과 따로 실시한 판독에서는 질문 당시의 후보·상태와 최근 대화만 제공했다. "
      "보조 블라인드 검수자는 공통 한국어 구문으로 질문을 분류하고 시점별 후보에서 연결 명칭과 원문을 대조했다. "
      "서로 다른 사건도 질문과 정정·종료 표현을 공유한다. 이 자료에서 높은 정확도는 반복되는 표현을 익힌 효과를 포함할 수 있다. "
      "따라서 독립 문항 수와 사용자·계보 수를 따로 보고한다. 새로운 표현과 일상 대화로의 일반화는 아래 시연에서 별도로 확인했다."]
    agreement=stats["agreement"]
    decisions=list(lines(DATA/"review_decisions.jsonl"))
    retained = [d for d in decisions if d["kind"]=="question" and d["status"]=="pass"]
    joint = sum(d["evidence_origin"]=="both" for d in retained)
    jointly_validated={_id(d["user_id"],"query",d["key"]) for d in retained if d["evidence_origin"]=="both"}
    gated_ids={b["query_id"] for b in lines(DATA/"bridge_evidence.jsonl")}
    sections.append(f"출처 검수 뒤 원안 {stats['proposed']['queries']:,}개에서 9B와 보조 판독이 모두 일치한 문항은 "
                    f"{agreement['both']:,}개, 보조 판독만 일치한 문항은 {agreement['peer']:,}개였다. "
                    f"최종 {len(retained):,}문항 중 두 판독이 모두 일치한 문항은 {joint:,}개이며, "
                    f"순차 문항으로 좁히면 {len(jointly_validated & gated_ids)}/{len(gated_ids)}개다. "
                    "처음 8명의 패킷은 개별 판독했고 나머지 100명에는 구문 검색을 보조로 썼다. "
                    "연결 명칭·후속 답·출처를 원문과 대조했으나, 두 검수자가 모든 문항의 의미를 독립적으로 확인했다는 수준의 합의는 확보하지 못했다. "
                    f"[보조 판독 방법과 재생 기록](../runs/{VERSION}/codex_blind/replay.json)")
    bridges = list(lines(DATA/"bridge_evidence.jsonl"))
    released_memories = {m["memory_id"]:m for m in lines(DATA/"memories.jsonl")}
    released_queries = {q["query_id"]:q for q in lines(DATA/"queries.jsonl")}
    earlier = sum(released_memories[b["second_memory_id"]]["available_at"] < released_memories[b["first_memory_id"]]["available_at"] for b in bridges)
    ahead = sum(released_queries[b["query_id"]]["available_memory_ids"].index(b["second_memory_id"]) <
                released_queries[b["query_id"]]["available_memory_ids"].index(b["first_memory_id"]) for b in bridges)
    sections.append(f"공개 순차 문항 {len(bridges)}개 중 두 번째로 읽어야 할 기억이 먼저 대화에 등장한 경우는 "
                    f"{earlier}개이고, 후보 목록에서 첫 단서보다 앞선 경우는 {ahead}개였다. "
                    f"[검수 전 위치 대조 실험](../runs/{VERSION}/bridge_position_audit.json)")
    overlap = read(ROOT/"runs"/VERSION/"session_overlap.json")
    for key, title in (("sessions","세션"),("histories","전체 이력")):
        comp = overlap[key + "_comparison"]
        closest = comp["top_cosine"][0]
        sections.append(f"분할 간 {title} {comp['comparisons']:,}쌍에서 최대 코사인은 {closest['cosine']:.3f} "
                        f"({', '.join(closest['ids'])})였다. 이 쌍의 사용자 원문 4-그램 자카드는 "
                        f"{closest['user_text_4gram_jaccard']:.3f}이고, 전체에서 자카드 0.5 이상인 쌍은 "
                        f"{comp['cross_split_pairs_ge_0_50_lexical']:,}개다. [분할 간 비교](../runs/{VERSION}/session_overlap.json)")

    v1 = HERE/"artifacts"/"fintris-recall-ko-v1"
    smoke = read(v1/"evaluation"/"test.json")
    smoke_run = read(v1/"seed_11"/"training.json")
    sections += ["## v1 실제 학습과 v2 모델 구성",
      f"v1은 seed 11로 {smoke_run['config']['epochs']} epoch 학습했다. 훈련 상태 {smoke_run['metadata']['training_states']}개, "
      f"검증 상태 {smoke_run['metadata']['validation_states']}개, 시험 문항 {smoke['11']['A']['rollout']['queries']}개였다. "
      "검증과 시험에 순차 문항이 0개여서 v1은 학습·저장·로딩·실행 확인에만 사용했다. "
      "[v1 훈련 로그](artifacts/fintris-recall-ko-v1/seed_11/training.json) · "
      "[v1 시험](artifacts/fintris-recall-ko-v1/evaluation/test.json)",
      table(["v1 엄격 성공률 (%)",*keys],[["시험",*[rate(smoke,k,"rollout","strict_success") for k in keys]]]),
      "인코더 Qwen3-Embedding-0.6B를 고정했다. 공통 인코더 파일은 1,191,586,416바이트이며 "
      "safetensors에 저장된 파라미터는 595,776,512개다. 체크포인트에 리비전, 파일 해시, 입력 형식, 임베딩 차원 1,024, "
      "검색 설정과 학습 데이터 지문을 저장했다. 질문·최근 대화·시점별 상태가 반영된 기억을 각각 벡터화한다. "
      "개별 사용자의 원문은 출처 ID와 함께 기억 저장소에 있고 ID 값 자체는 학습 특성이 아니다.",
      table(["방식","검색 상태와 다음 후보"],[
          ["A","최초 질문과 남은 기억의 코사인 순위"],
          ["B","질문·최근 대화·현재 벡터·직전 선택 기억의 가중합을 매번 정규화"],
          ["B_graph","B의 순위를 사용하되, 마지막 기억의 코사인 상위 4개 이웃을 우선 탐색. 당시 사용자 후보로 만든 방향 그래프"],
          ["C","질문·최근 대화·현재 상태·순서 있는 GRU 이력을 이용해 벡터 직접 예측"],
          ["D1 / D2 / D4 / D8","C와 같은 문맥 인코더. 조건부 벡터장을 각각 1·2·4·8회 Euler 적분한 뒤 후보와 코사인 비교"]]),
      "D의 훈련 시작점 x₀는 첫 단계에서 질문과 최근 대화, 다음 단계에서는 마지막으로 읽은 실제 기억의 벡터다. "
      "READ에서 허용된 후보 하나를 매번 균일 표본 추출해 x₁으로 정한다. 균일 시간 t에서 "
      "xₜ=(1−t)x₀+tx₁를 만들고 목표 속도 x₁−x₀와의 제곱 오차를 학습한다. C와 D의 회수 손실은 "
      "허용 후보 전체에 배정한 확률의 합에 음의 로그를 취한다. STOP에는 이진 종료 및 세 가지 사유 손실만 적용한다. "
      "탐색 중에는 정책 출력 벡터를 다음 상태로 넘긴다. 선택한 ID를 마스킹하며 빈 후보와 최대 단계 종료를 별도로 기록한다.",
      f"v2의 은닉 폭 {cfg['width']}, 배치 {cfg['batch_size']}, 학습률 {cfg['learning_rate']}, "
      f"학습 {cfg['epochs']} epoch, 최대 READ {cfg['max_steps']}회이다. FM·회수·STOP 가중치는 각각 "
      f"{cfg['fm_weight']}, {cfg['retrieval_weight']}, {cfg['stop_weight']}이다. 각 epoch에서 검증의 행동/ID 결합 정확도, "
      "행동 macro F1, READ MRR의 평균으로 체크포인트를 골랐다. A·B의 임계값도 검증에서 보정했다. "
      "방식과 적분 횟수는 seed 평균 검증 엄격 성공률, 순차 성공률, STOP F1, 계산량, 파라미터 수 순서로 "
      "선택한 뒤 선택 기록과 모든 체크포인트 해시를 고정했다. [설정](config.json) · [사전 평가 규약](protocol.json)",
      table(["seed","C 채택 epoch","D 채택 epoch","C 학습 초","D 학습 초","로그"],[
         [s,*[r["models"][k]["selected_epoch"] for k in ("C","D")],
          *[f"{r['models'][k]['elapsed_seconds']:.1f}" for k in ("C","D")],f"[epoch별 손실]({prefix}/seed_{s}/training.json)"]
         for s,r in seeds.items()])]
    sections += ["## 독립 시험에서의 전체 탐색",
      "빈 이력으로 시작해 매 단계의 기억과 종료를 모델이 선택했다. 근거 확보율은 양성 문항에서 어느 하나의 충분 집합을 "
      "모두 얻은 비율이다. 엄격 성공은 허용 순서와 충분 집합, 불필요한 READ 0회, 올바른 자발적 종료 사유를 함께 요구한다. "
      "대체 충분 집합과 허용되는 선택 순서를 모두 인정한다. 수치는 백분율이며 ±는 세 seed 간 표본 표준편차다. "
      "비학습 방식은 seed별 결과가 같다.",
      table(["방식","검증 엄격","시험 엄격","시험 근거 확보","순차 엄격","순차 순서 준수·근거 확보","평균 READ"],[
          [k,rate(valid,k,"rollout","strict_success"),rate(test,k,"rollout","strict_success",spread=True),
           rate(test,k,"rollout","evidence_set_success"),rate(test,k,"rollout","gated_success",spread=True),
           rate(test,k,"rollout","gated_ordered_acquisition"),rate(test,k,"rollout","mean_reads",scale=1)] for k in keys]),
      f"조기 종료는 양성 문항에서 충분 집합을 확보하기 전에 자발적으로 멈춘 비율이다. 불필요 READ는 전체 READ, "
      f"근거 확보 뒤 추가 탐색은 전체 문항을 분모로 삼았다. 명시적 정정·취소·대체 관계가 있는 근거를 기대하는 "
      f"시험 문항은 {sample['explicit_correction_cancel_queries']}개다. 반복·강제 종료 횟수는 seed별 산술평균이다.",
      table(["방식","불필요 READ %","조기 종료 %","추가 탐색 %","정정·취소 엄격 %","반복 횟수","최대 단계 횟수","빈 후보 횟수"],[
          [k,*[rate(test,k,"rollout",v) for v in ("unnecessary_read_rate","premature_stop_rate","extra_search_rate","explicit_correction_cancel_accuracy")],
           rate(test,k,"rollout","repeat_attempts",scale=1),*[f"{fmean(s[k]['rollout']['forced'].get(v,0) for s in test.values()):.1f}"
                                                        for v in ("max_steps","empty_candidates")]] for k in keys]),
      "## 단계별 기억·행동·종료 예측",
      f"정답 이력으로 구성한 {step['states']}개 시험 상태 중 READ {step['read_states']}개에서 순위를 측정했다. "
      "Next-memory accuracy와 R@1은 허용된 기억 하나를 1위에 두면 성공이다. "
      "행동 예측은 전체 상태에서 따로 채점했다. MRR은 첫 허용 후보 순위의 역수 평균이다.",
      table(["방식","Next / R@1 %","R@3 %","R@5 %","MRR","행동 정확도 %","READ F1 %","STOP F1 %"],[
          [k,*[rate(test,k,"step","recall_at_k_any",str(i)) for i in (1,3,5)],rate(test,k,"step","mrr",scale=1),
           rate(test,k,"step","action_accuracy"),*[rate(test,k,"step","action",c,"f1") for c in ("READ","STOP")]] for k in keys]),
      "시험에서 교사 경로의 STOP 사유별 상태 수는 "+", ".join(
          f"{SHORT[r]} {step['stop_reason'][r]['support']}개" for r in list(SHORT)[:3])+
      "다. 현재 발화만으로 답할 수 있는 저녁 활동은 분할별로 분리했다. 이 사유의 소수 표본에서는 한 건도 F1을 크게 바꿀 수 있다.",
      table(["방식",*[f"{v} F1 (%)" for v in list(SHORT.values())[:3]],"이력 대조 양쪽 정답 %","동일 깊이 양쪽 정답 %"],[
          [k,*[rate(test,k,"step","stop_reason",r,"f1") for r in list(SHORT)[:3]],
           rate(test,k,"step","history_contrast","both_correct"),rate(test,k,"step","history_contrast","same_depth_both_correct")]
          for k in keys]),
      f"이력 대조는 질문과 후보가 같은 {step['history_contrast']['queries']}문항에서 다음 정답이 달라지는 "
      f"{step['history_contrast']['pairs']}쌍(같은 깊이 {step['history_contrast']['same_depth_pairs']}쌍)을 검사했다. "
      "각 쌍의 두 상태에서 행동과 허용 기억 또는 종료 사유를 모두 맞혀야 성공이다. "
      "아래 내용 교체 검사는 순차 문항의 중간 READ에서 이미 읽은 카드의 벡터만 같은 사용자 후보의 벡터로 바꿨다. "
      "질문·이력 ID·깊이·남은 후보는 동일하다. 외부 이력률은 실제 rollout의 두 번째 판단부터 유효한 교사 경로를 벗어난 비율이다.",
      table(["방식","순차 중간 READ 원본 R@1 %","이력 내용 교체 R@1 %","교사/자체 상태 코사인","교사 경로 밖 이력 %"],[
          [k,rate(test,k,"history_content_probe","actual_next_top1"),rate(test,k,"history_content_probe","replaced_history_next_top1"),
           rate(test,k,"distribution","mean_teacher_self_state_cosine",scale=1),
           f"{fmean(s[k]['distribution']['outside_teacher_prefixes']/max(1,s[k]['distribution']['self_history_states']) for s in test.values())*100:.1f}"]
          for k in keys]),
      f"[모든 seed의 시험 지표와 사유별 정밀도·재현율]({prefix}/evaluation/test.json) · "
      f"[검증 지표]({prefix}/evaluation/validation.json) · "
      f"[대표 정책의 전체 시험 trace]({prefix}/evaluation/trace-test-{rep}-{code}.jsonl.gz)"]
    sections += failure_analysis(code, flow, lock, jointly_validated & gated_ids)
    sections += cost_tables(latency, keys)
    sections += demo_tables(test, code, flow, latency)
    sections += ["## 재실행", "환경 준비와 명령, CPU 추론 예제는 [실행 안내](RUN.ko.md)에 있다. "
                 "인코더와 체크포인트를 분리해 새 사용자의 출처 있는 기억을 추가할 수 있다."]
    path = HERE/"REPORT.ko.md"
    path.write_text("\n\n".join(sections)+"\n",encoding="utf-8")
    print(path)


def failure_analysis(selected, flow, lock, dual):
    queries = {r["query_id"]:r for r in lines(DATA/"queries.jsonl")}
    evidence = {r["query_id"]:r for r in lines(DATA/"bridge_evidence.jsonl")}
    def load_traces(k):
        seed = lock["representative_seeds"][k]
        with gzip.open(EVAL/f"trace-test-{seed}-{k}.jsonl.gz","rt",encoding="utf-8") as stream:
            return {r["query_id"]:r for r in map(json.loads,stream)}
    sections = ["## 순차 탐색이 끊긴 위치",
       "검증에서 고른 각 방식의 대표 seed로 독립 순차 문항을 한 번씩 다시 집계했다. 첫 단서를 회수하고 다음 판단에서 "
       "다른 후보를 읽은 경우와 그 자리에서 멈춘 경우를 구분했다. 표의 다섯 열은 중복 없는 문항 수다."]
    rows, agreement_rows = [], []
    for k in dict.fromkeys(["A","B","C",flow,selected]):
        items = load_traces(k)
        tallies = [0]*5
        for qid, case in items.items():
            if not case["scoring"]["gated"]:
                continue
            witness = evidence[qid]
            path = case["selected"]
            if not path or path[0]!=witness["first_memory_id"]:
                ix = 0
            elif len(path)==1:
                ix = 1
            elif path[1]!=witness["second_memory_id"]:
                ix = 2
            else:
                ix = 4 if case["scoring"]["strict"] else 3
            tallies[ix] += 1
        rows.append([k,*tallies])
        joint = [s for q,s in items.items() if q in dual]
        agreement_rows.append([k,len(joint),sum(s["scoring"]["strict"] for s in joint)])
    sections.append(table(["방식","첫 단서 누락","첫 READ 후 종료","두 번째 후보 오선택","두 근거 후 종료 오류·추가 READ","엄격 성공"],rows))
    sections.append("검수자 두 쪽이 모두 원문·행동·연결·답까지 맞힌 시험 순차 문항만 따로 확인했다. "
                    "이 표는 같은 시험의 소집단을 사후 기술한 결과로, 검증의 모델 선정에는 사용하지 않았다.")
    sections.append(table(["방식","양쪽 검수 일치 시험 순차 문항","엄격 성공 문항"],agreement_rows))
    items = load_traces(selected)
    misses = sorted(qid for qid,case in items.items() if case["scoring"]["gated"] and not case["scoring"]["strict"])
    if misses:
        qid = misses[0]
        w = evidence[qid]
        memories = {m["memory_id"]:m["text"] for m in lines(DATA/"memories.jsonl")}
        actual = [memories[mid] for mid in items[qid]["selected"]]
        cause = items[qid]["steps"][-1]["reason"]
        sections.append(f"실제 실패 문항「{queries[qid]['query']}」의 첫 근거는「{w['first_text']}」, 후속 근거는 "
                        f"「{w['second_text']}」이다. {selected}의 실제 경로는 " +
                        " → ".join([*['「'+s+'」' for s in actual],f"STOP({cause})"])+"였다.")
    return sections


def cost_tables(latency, keys):
    chosen = set(latency["cached_query_ids"])
    sizes = [len(q["available_memory_ids"]) for q in lines(DATA/"queries.jsonl") if q["query_id"] in chosen]
    result = ["## 파라미터와 지연시간",
      f"시험 질문 {len(latency['cached_query_ids'])}개를 고정해 {latency['repetitions']}회씩 검색했다. "
      f"질문당 접근 가능 후보는 최소 {min(sizes)}개, 중앙값 {median(sizes):g}개, 최대 {max(sizes)}개다. "
      f"그중 {len(latency['encoding_query_ids'])}개로 신규 질문·최근 대화와 전체 후보 재인코딩을 측정했다. "
      "각 조건에서 실제 인코딩 시간을 같은 벡터로 실행한 각 검색 시간에 더했다. "
      "모델은 메모리에 올려 두었고 CUDA 측정 전후에 동기화했다. 캐시 조건은 벡터와 그래프가 준비된 시점부터 잰다. "
      "단위는 밀리초이며 각 셀은 평균 / p95다. 체크포인트 크기와 학습 파라미터는 공통 고정 인코더를 제외한 검색 정책 값이다."]
    for device, rec in latency["devices"].items():
        hardware = latency["hardware"]["gpu" if device.startswith("cuda") else "cpu"]
        result.append(f"**{device}** · {hardware} · CPU 스레드 {latency['cpu_threads']}개 · "
                      f"인코더 최초 로드 {rec['encoder']['resident_model_load_ms']/1000:.2f}초")
        rows = []
        for k in keys:
            item = rec["variants"][k]
            rows.append([k,f"{item['parameters']:,}",f"{item['checkpoint_bytes']/1024:.1f}",
                         *[f"{item[c]['mean_ms']:.2f} / {item[c]['p95_ms']:.2f}"
                           for c in ("cached","query_uncached","all_uncached")]])
        result.append(table(["방식","학습 파라미터","파일 KiB","캐시","신규 질문","질문·모든 기억 신규"],rows))
    result.append(f"[개별 인코딩 시간과 표본 ID](artifacts/{VERSION}/evaluation/latency.json)")
    return result


def demo_tables(test, selected, flow, latency):
    cases = read(EVAL/"new_user_demo.json")
    fm = read(EVAL/"new_user_demo_fm.json")
    direct = read(EVAL/"new_user_demo_direct.json")
    pairs = list(zip(cases["cases"],fm["cases"],strict=True))
    for doc in (cases,fm,direct):
        assert doc["sha256_before"] == doc["sha256_after"]
    def trace(r):
        return " → ".join(s.get("selected_text") or SHORT.get(s["reason"],s["reason"]) for s in r["trace"])
    def mark(r):
        return "성공" if r["score"]["strict"] else "실패"
    result = ["## 학습 이후 추가한 사용자 2명",
       "서로 다른 가상 사용자의 이력을 시점별로 늘려 같은 가중치로 다시 검색했다. 정답은 실행 후 채점에만 썼다. "
       "각 READ의 원문, 출처 발화 ID와 점수, 각 STOP의 사유와 확률은 trace에 보관했다. "
       f"대표 정책의 실행 전후 체크포인트 지문은 모두 `{cases['sha256_before']}`이다.",
       table(["사례","질문",f"{selected} 실제 선택과 종료",f"{selected} 엄격","C 엄격"],
             [[a["case"],a["query"],trace(a),mark(a),mark(c)] for (a,b),c in zip(pairs,direct["cases"],strict=True)]),
       f"[선정 정책의 시연 원문·점수](artifacts/{VERSION}/evaluation/new_user_demo.json) · "
       f"[FM의 시연 원문·점수](artifacts/{VERSION}/evaluation/new_user_demo_fm.json) · "
       f"[직접 예측의 시연 원문·점수](artifacts/{VERSION}/evaluation/new_user_demo_direct.json)",
       "## 실용성 판단"]
    f = fmean(values(test,flow,"rollout","gated_success"))
    direct_rate = fmean(values(test,"C","rollout","gated_success"))
    result.append(f"순차 탐색에서는 {flow}가 {100*f:.1f}%, 직접 예측 C가 {100*direct_rate:.1f}%를 달성했다. "
                  "시험에서 두 방식의 차이는 세 seed 간 변동보다 작았다.")
    costs = latency["devices"]["cpu"]["variants"]
    overall = fmean(values(test,flow,"rollout","strict_success"))-fmean(values(test,"C","rollout","strict_success"))
    extra = fmean(values(test,"C","rollout","extra_search_rate"))-fmean(values(test,flow,"rollout","extra_search_rate"))
    result.append(f"전체 문항에서 {flow}의 엄격 성공률은 C보다 {overall*100:.1f}%p 높았고, "
                  f"충분한 근거를 확보하고도 더 읽은 문항 비율이 {extra*100:.1f}%p 낮았다. "
                  "A와 B의 검증 보정 종료 규칙은 시험 순차 문항에서 "
                  "한 번 읽거나 그 전에 멈췄다. 이 때문에 두 기준선의 독립 순차 성공률이 0이었다.")
    result += [f"캐시된 한 질문의 CPU 평균 전체 검색 시간은 {flow} {costs[flow]['cached']['mean_ms']:.2f}ms, "
               f"C {costs['C']['cached']['mean_ms']:.2f}ms였다. FM의 벡터장 평가는 READ/STOP 판단당 "
               f"{flow[1:]}회이며, 직접 예측 C는 검색 벡터를 한 번 계산한다.",
               f"종합 성능을 우선하는 후속 실험에는 검증에서 선정한 {selected}를 권한다. 순차 탐색과 CPU 비용만 고려하면 "
               f"C도 경쟁력이 있다. 별도 가상 사용자 시연에서 {selected}가 "
               f"엄격 성공한 사례는 {sum(a['score']['strict'] for a,b in pairs)}/{len(pairs)}개였다. "
               "새 경험으로 저장한 ‘파란 기와집’은 첫 READ에 찾았지만 무관한 기억을 더 읽었다. "
               "무대 열쇠를 의상실 서랍으로 옮긴 뒤에는 정정된 옛 장소인 매표소 바구니를 선택했다. "
               "같은 질문에서 두 사용자의 서로 다른 소품은 각각 첫 READ에 찾았고, 한 사용자에게는 무관한 READ가 추가됐다. "
               "별도 시연은 두 사용자와 한 순차 문항에 한정된다. "
               "실사용 한국어 대화와 장기간 누적된 대형 기억 저장소에서의 신뢰도는 측정하지 않았다. "
               "현재 근거로는 실제 서비스에 자동 적용할 준비가 확인되지 않았다."]
    return result


if __name__ == "__main__":
    write_report()
