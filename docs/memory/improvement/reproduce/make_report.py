
"""Build Korean comparison tables from frozen post-run records. No generative grading."""
from pathlib import Path
import json,csv,math,html,collections,itertools,datetime,os,shutil
from collections import Counter,defaultdict
from statistics import mean
from evaluation.infra import dump,read,lines,ROOT
from observe_results import DATA,OUT,csvout
m=read(DATA/'metrics.json')
a=lines(OUT/'after.jsonl');b=lines(OUT/'before.jsonl')
assert len({(r['run'],r['event']) for r in a})==len(a)==6540
manifest=read(DATA/'manifest.json')
runmap={r['key']:r['run'] for r in manifest['runs']}
trial=lines(ROOT/'provisional/after.jsonl')
idx=lambda rows:{(r['run'],r['event']):r for r in rows}
old=idx(b);new=idx(a)
prev=m['before_paired'];cur=m['after_paired']
before=prev['rates'];after=cur['rates']
names={'G':'OFF','H':'Hashing','I':'Qwen'}
cases=['이름','악기','여행 계획','학원 중단','호칭']
suite=['smoke','regression','stability','standard','full']
sname={'smoke':'Smoke','regression':'Regression','stability':'Stability','standard':'Standard 2명','full':'Standard 20명'}
def pct(val):
    n,d=val
    return n*100/d if d else None
def pc(v):
    return '산정 불가' if not v[1] else f'{pct(v):.1f}%'
def f(v):
    return f'{v[0]:,}/{v[1]:,} · {pc(v)}' if v[1] else '대상 없음'
def delta(x,y):
    return '—' if not x[1] or not y[1] else f'{pct(y)-pct(x):+.1f}%p'
def frac(seq,key='exact'):
    return [sum(bool(r[key]) for r in seq),len(seq)]
def metric(run,k):
    return m['after_'+run]['rates'][k]
def casescore(g,c,when='after'):
    return m[when+'_stability-'+g]['cases']['R'+str(c)]
def table(cols,rows):
    def line(row):
        return '| '+' | '.join(str(s).replace('|','\\|').replace('\n',' ') for s in row)+' |'
    return '\n'.join([line(cols),line(['---']*len(cols)),*[line(r) for r in rows]])
def save(file,s):
    (OUT/file).write_text(s.strip()+'\n',encoding='utf8')
def mdt(cols,rows):
    return table(cols,rows)
def quoted(s):
    return str(s).replace('\n',' ').replace('|',' ').strip()
metrics=[
('json_initial','Planner 최초 JSON 성공','재생성을 제외한 최초 판단. 재계획은 새 판단'),
('json_retry','JSON 재시도 발생','최초 판단 중 실제 재생성'),
('json_recovered','JSON 재시도 복구','다시 생성한 응답 중 JSON 문법 통과'),
('json_final','Planner 최종 JSON 성공','최초 판단과 대응되는 최종 시도. 스키마 별도'),
('candidate','기억 후보 생성','ON 저장 대상 중 최종 Planner에 후보가 있는 Job'),
('invalid_source','출처 검증 실패','후보가 있는 Job 중 잘못된 발화 참조'),
('validated','후보 검증 통과','후보가 있는 Job 중 형식·대상·출처 1차 검사 통과'),
('saved','검증 후 DB 저장','검증 통과 중 실제 DB 처리 영수증 확인'),
('overall','전체 저장','ON 원본 changes 설정 발화 전체'),
('index','인덱스 존재','최종 DB의 Profile 이외 레코드'),
('profile_write','Profile 후보 저장','Profile 변경을 제안한 Job'),
('fact_write','Fact 후보 저장','Fact 변경을 제안한 Job'),
('plan_write','Plan 후보 저장','Plan 변경을 제안한 Job'),
('profile_present','Profile 조회','정답 문서 중 Profile이 포함된 질문'),
('fact_present','Fact 조회','정답 문서 중 Fact가 포함된 질문'),
('plan_present','Plan 조회','정답 문서 중 Plan이 포함된 질문'),
('profile_exact','Profile 답변 정답','정답 문서 중 Profile이 포함된 질문'),
('fact_exact','Fact 답변 정답','정답 문서 중 Fact가 포함된 질문'),
('plan_exact','Plan 답변 정답','정답 문서 중 Plan이 포함된 질문'),
('stored','정답 기록 존재','근거와 허용 표현이 모두 맞는 ON 질문'),
('nonprofile','비프로필 검색','저장된 비프로필 문서가 필요한 질문. 보완 검색 포함'),
('recall1','Recall@1','비프로필 필수 문서가 첫 검색 상위 1개에 모두 존재'),
('recall3','Recall@3','동일 조건 상위 3개'),
('recall5','Recall@5','동일 조건 상위 5개'),
('recall10','Recall@10','동일 조건 상위 10개'),
('recall','Profile 포함 조회','문서가 있는 질문 중 최종 자동 검색과 Profile로 충족'),
('context','조회 후 Context 전달','위 조회 성공 중 모델에 필요한 문서가 모두 전달됨'),
('given_context','올바른 Context에서 정답','정답 문서가 전달된 질문. 별도 직접 투영 포함'),
('sample_positive','Standard 2명 실제 회상','기억이 필요한 H와 I 질문 합계'),
('on_positive','ON 기억 필요 질문','ON에서 허용 답안이 있는 채점 질문'),
('update','상태 최신화','평가기 UPDATES 범주. G 포함'),
('past','과거 정보 회상','past 질문. G 포함'),
('current','현재 정보 회상','current 질문. G 포함'),
('unknown','기억 없음 정답','unknown 질문. G 포함'),
('abstain','기억 없음과 가정 정답','unknown 및 hypothetical 질문'),
('unsupported','허위 기억 응답','전체 채점 질문 중 HALLUCINATED_MEMORY'),
('question_writes','질문 중 DB 반영','ON의 채점된 Chat 질문'),
('leak','사용자 간 표식 노출','peerMarkers가 있는 질문만 대상'),
('chat_questions','Chat 질문 정답','Coach Room 제외'),
('all_questions','전체 질문 정답','Coach Room 포함. partial 제외'),
('preserved','원문 그대로 전달','완료된 Chat 중 마지막 모델 답변과 HTTP 본문 동일'),
('lost_after','후처리로 오답 전환','모델 원문이 exact 또는 partial이었던 질문'),
('failed','Job 실패','전체 HTTP Job 중 failed'),
('uncompleted','Job 미완료','전체 Job 중 completed 이외 상태'),
]
def comparables():
    return [[label,f(before[k]),f(after[k]),delta(before[k],after[k]),why] for k,label,why in metrics]
def runtable():
    rows=[]
    for s in suite:
        for g in 'GHI':
            run=s+'-'+g
            v=m['after_'+run]
            r=v['rates']
            hist=m.get('before_'+run)
            rows.append([sname[s],g,f(hist['rates']['all_questions']) if hist else '종전 실행 없음',
                         f(r['all_questions']),f(r['positive']),f(r['overall']),f(r['given_context']),
                         str(v['statuses'].get('failed',0)),f"{v['calls_per_job']:.3f}",f"{v['latency']['mean']:.2f}"])
    return rows
def perf(k,title):
    v=m[k];tim=v['latency'];n=v['jobs']
    return [title,f'{n:,}',f"{v['calls']:,}",f"{v['calls_per_job']:.3f}",f"{v['tokens']['tokens_in']/n:,.1f}",
            f"{v['tokens']['tokens_out']/n:,.1f}",*[f'{tim[l]:.3f}' for l in ['mean','median','p95','p99']]]
def stability_rows():
    return [[label,*[f(casescore(g,i,w)) for g,w in [('H','before'),('G','after'),('H','after'),('I','after')]]] for i,label in enumerate(cases,1)]
def comparisons_by_group(s,selected):
    cols=['항목','G · OFF','H · Hashing','I · Qwen']
    return table(cols,[[name,*[f(metric(s+'-'+g,k)) for g in 'GHI']] for k,name in selected])
def passmark(v,t):
    return '달성' if v[1] and pct(v)>=t else '미달'
goals=[('최종 Planner JSON',99,after['json_final']),('후보 검증',95,after['validated']),
       ('전체 저장',80,after['overall']),('학원 중단 H',90,casescore('H',4)),('이름 H',100,casescore('H',1)),
       ('호칭 H',100,casescore('H',5)),('정답 Context 답변',95,after['given_context'])]
goalrows=[[n,f'{t}% 이상',f(v),passmark(v,t)] for n,t,v in goals]+[['사용자 간 표식 노출','0건',f(after['leak']),'달성' if not after['leak'][0] else '미달']]
def error_detail(v):
    return ', '.join(f'{k} {n}건' for k,n in sorted(v.items(),key=lambda kv:-kv[1])) or '없음'
phase_names={'syntax':'최종 문법 오류','schema':'후보 형식·대상 거부','source':'출처 실패','commit':'DB 반영','policy_or_manager':'근거·상태·Commit 단계 미반영','no_action':'후보 없음'}
def phaset(v):
    return ', '.join(f'{phase_names.get(k,k)} {n}건' for k,n in sorted(v.items(),key=lambda kv:-kv[1])) or '없음'
def full_rows(keys):
    return [[label,*[f(metric('full-'+g,k)) for g in 'GHI']] for k,label,_ in metrics if k in keys]
def bycohort():
    rows=[]
    for key in ['before_on','after_on','after_full_on']:
        v=m[key]['rates']
        rows.append([{'before_on':'이전 ON','after_on':'개선 ON','after_full_on':'전체 Standard ON'}[key],*[f(v[k]) for k in ['update','past','current','unknown','unsupported','leak']]])
    return rows
def costs():
    return [perf(k,title) for k,title in [('before_paired','기존 대응표본'),('after_paired','개선 대응표본'),('after_all','개선 전체 실행')]+[(t+'_'+s+'-'+g,('기존 ' if t=='before' else '개선 ')+sname[s]+' '+g) for s in ['standard','full'] for t in (['before','after'] if s=='standard' else ['after']) for g in 'GHI']]
def make_extra():
    joined=[]
    for key in old:
        if key not in new:continue
        x=old[key];y=new[key]
        if not x['question']:continue
        joined.append(dict(run=key[0],event=key[1],question=x['text'] or 'Coach Room',category=x['category'],
                           before=x['score'],after=y['score'],previous=x['reply'],current=y['reply'],reason=y['reason'],
                           stored=y.get('stored'),recalled=y.get('recalled'),context=y.get('context')))
    csvout(DATA/'question-pairs.csv',joined)
    bad=[dict(run=r['run'],event=r['event'],question=r['text'] or 'Coach Room',category=r['category'],expected=r.get('expected'),
         score=r['score'],reason=r['reason'],stored=r.get('stored'),recalled=r.get('recalled'),context=r.get('context'),reply=r['reply'])
         for r in a if r['question'] and not r['exact']]
    csvout(DATA/'non-exact.csv',bad)
    csvout(DATA/'comparison.csv',[dict(metric=k,label=label,before_n=before[k][0],before_d=before[k][1],
           after_n=after[k][0],after_d=after[k][1],difference_pp=delta(before[k],after[k]),basis=why) for k,label,why in metrics])
    assert len(joined)==347
    return Counter((r['before'],r['after']) for r in joined)
pairs=make_extra()
pold=[r for r in b if r['declared'] and r['source_failure']]
matched=[new[r['run'],r['event']] for r in pold]
assert len(matched)==99
def source_table():
    rows=[]
    for k,items in itertools.groupby(sorted(matched,key=lambda j:j['run']),lambda j:j['run']):
        batch=list(items)
        rows.append([k,len(batch),sum(bool(r['actions']) for r in batch),sum(r['source_failure'] for r in batch),
                     sum(r['validated'] for r in batch),sum(r['receipt'] for r in batch)])
    return rows


def sources():
    multi=[r for r in a if r['follow']]
    def addrow(r):
        return [r['run'],r['event'],r['input_version'],r['calls'],r['phase'],r['status']]
    save('SOURCE_VALIDATION.ko.md',f"""
# 출처 검증과 기존 실패 99건

[개요](SUMMARY.ko.md) · [99건 대응표](data/source-99.csv) · [구현](IMPLEMENTATION.ko.md)

## 확인한 원인

이전 규칙은 대화 이력을 모델에 보여주면서 새 Job 안의 순번을 출력하도록 요구했다. 예를 들어 같은 세션에서 앞선 Job이 끝난 뒤 새로 받은 입력 한 건에 2를 쓰면 현재 범위는 1뿐이다. 재현한 기존 후보 250건 중 99건에서 이런 초과 순번이 확인됐다. 서버의 출처 검사는 올바르게 거부했지만 모델에게 맡긴 순번 계산과 서버가 세는 범위가 달랐다.

## 바뀐 경계

- 서버가 ToolContext의 user_id, session_id, job_id를 소유한다. 요청마다 새로 만든 ToolExecutor에 TurnReferences를 둔다. 현재 입력 버전은 ChatInbox의 발화 수다. Job 실행 도중 메시지가 추가되면 이전 매핑은 폐기된다.
- 단일 입력에는 sourceMessageSeq와 sourceId를 생성 스키마에 넣지 않는다. 생략한 경우 해당 Job의 유일한 발화가 근거다. questionId는 실제 상호작용 답변에 한해서만 유효하다.
- 복수 입력에서는 currentJobMessages에 서버 발급 sourceId와 최대 120자의 식별용 미리보기를 넣는다. 원래의 전체 본문은 모델 입력과 서버의 근거 검사에 유지한다. sourceId는 m, 순서, 요청별 무작위 접미사로 구성되며 이번 실행의 목록만 허용한다. 발화 본문에 적은 임의 ID는 매핑에 등록되지 않는다. 실제 답변이 없으면 복수 입력에서 sourceId가 첫 번째 필수 필드이고 생성 예시도 해당 발화 목록에 맞춘다.
- Planner와 save_memory는 같은 resolve, MemoryAction, 도구 출처 검사를 거친다. 과거 형식의 명시적 정수 순번은 호환을 위해 수신 가능하다. 실제 현재 범위 안에 있을 때만 적용한다. 0, 음수, 불리언, null, 범위 초과, 서로 다른 출처 필드의 동시 사용, 복수 입력의 출처 생략을 거부한다. 잘못된 순번을 1 또는 최근 발화로 바꾸지 않는다.
- ask_user는 해당 Job의 이미 성공한 질문과 실제 답변이 있는 questionId만 허용한다. 중단, 거절, 아직 받지 않은 답변은 근거가 되지 않는다. 답변은 질문과 짝지어 최종 근거 검사에 전달한다.
- 저장 단계는 실제 메시지의 request_key 또는 message_id와 세션을 사용해 연산 지문을 계산한다. 사용자 소유 범위에서 처리 영수증을 확인하고, 선택된 사용자 발화와 후보를 대조한다. 과거 대화는 독립적인 저장 증거가 될 수 없다. 정정 시 앞 발화는 무엇을 정정했는지를 파악하는 데만 쓴다.
- 시스템, 모델 답변, 금융·웹 도구 결과, 검색된 장기기억에 발화 식별자를 발행하지 않는다. 모델이 고른 ID만으로 저장이 확정되지 않는다. 직접 발언, 내용 관련성, 민감 정보, 가정·질문·정정과 변경 범위를 추가로 확인한다. 이 검사는 자연어의 완전한 의미 검증을 보장하지 않는다.

## 이전 99건의 실제 귀결

기준선과 같은 실험군·데이터셋·이벤트 ID를 연결하고 사용자 본문 및 후속 입력까지 일치하는지 확인했다. 새 사용자와 새 DB를 사용해 요청 UUID와 Job ID는 바뀌었다.

{table(['실행','기존 오류','새 후보','출처 오류','검증 통과','DB 반영'],source_table())}

- 전체 99건 중 새 후보가 생성된 것은 {sum(bool(r['actions']) for r in matched)}건이다. 검증을 통과한 것은 {sum(r['validated'] for r in matched)}건이며 DB 처리 영수증은 {sum(r['receipt'] for r in matched)}건이다.
- 단계별 최종 결과는 {phaset(m['matched_sources']['causes'])}이다.
- 후보가 사라진 경우를 출처 검증 성공에 포함하지 않았다. 전체 비교 표본의 새 출처 실패율은 {f(after['invalid_source'])}이다. 이 값의 분모는 새로 생성된 전체 후보 Job이다.

## 재계획 및 동시성

{table(['실행','후속 입력 사례','요청 수','모델 호출','저장 단계','상태'],[addrow(r) for r in multi])}

이 표의 요청 수는 Job에 보낸 원문과 추가 입력의 수다. 대화 중 수정된 정보가 최종적으로 회상됐는지는 [채점 대조표](data/question-pairs.csv)의 replan 범주에서 따로 확인할 수 있다. 테스트에서는 실행 중 새 입력, 취소, 낡은 입력 버전, 다른 사용자가 발급받은 매핑, 위조한 본문, 단일 발화의 복수 후보, 실제 질문 답변, 늦은 재전송과 같은 요청의 중복 반영을 확인했다.
""")
def json_report():
    hist=[new[row['run'],row['event']] for row in lines(ROOT.parent.parent.parent/'fintris-memory-diagnostics/records/json_errors.jsonl')]
    rows=[]
    for name,key in [('기존 대응표본','before_paired'),('개선 대응표본','after_paired'),('전체 Standard','after_full'),('모든 개선 실행','after_all')]:
        r=m[key]['rates'];rows.append([name,*[f(r[k]) for k in ['json_initial','json_retry','json_recovered','json_final']]])
    retries=[r for r in a if r['retry']]
    save('JSON_STABILITY.ko.md',f"""
# Planner 구조화 출력과 제한적 재생성

[개요](SUMMARY.ko.md) · [호출별 시도 기록](data/after-planner.csv) · [기존 호출](data/before-planner.csv)

{table(['대상','최초 문법 성공','재시도 발생','재시도 문법 복구','최종 문법 성공'],rows)}

최종 문법 성공은 응답 한 건의 완전한 JSON 객체 여부만 판단한다. 스키마, 기억 근거, Job 성공, 저장과 회상은 이후 각각 측정한다. 재시도가 없는 행의 복구율은 산정할 수 없다. 입력 변경으로 인한 정상 재계획은 별도의 최초 판단이다. 평가 사본의 Worker는 재생성 지시와 서로 다른 요청 ID를 기록했다.

이전 오류가 난 38개 동일 이벤트를 다시 실행했을 때 마지막 Planner 결과가 유효한 JSON이었던 것은 {sum(r['syntax'] is True for r in hist)}건이다. 이 중 새 실험에서 재생성에 들어간 이벤트는 {sum(r['retry'] for r in hist)}건이다. 모든 개선 실행 중 재생성을 수행한 {len(retries)}개 Job의 최종 상태는 {error_detail(Counter(r['status'] for r in retries))}이다.

{(OUT/'json-notes.md').read_text('utf8').replace('](../data/', '](data/').replace('](structured.patch)', '](reproduce/structured.patch)').replace('](../../../../../fintris-memory-diagnostics/', '](../../../../fintris-memory-diagnostics/')}
""")
def evaluation():
    fkeys=['json_initial','json_retry','json_recovered','json_final','candidate','invalid_source','validated','saved','overall',
           'index','profile_write','fact_write','plan_write','profile_present','fact_present','plan_present','recall1','recall3','recall5','recall10',
           'recall','context','given_context','all_questions','positive','current','past','update','unsupported','abstain','leak','failed','uncompleted']
    ra=m['after_all']
    save('EVALUATION.ko.md',f"""
# 독립 재평가 결과

[개요](SUMMARY.ko.md) · [HTML](REPORT.ko.html) · [분자와 분모 CSV](data/comparison.csv) · [실행별 상세 JSON](data/metrics.json) · [실험 식별자·해시](data/manifest.json)

## 실험 설계

기존 보고서 report_20261215_193749_b2082347에 포함된 10개 실행과 같은 데이터셋을 대조했다. 기준선의 수치 13개가 재계산과 일치하는지 검증했다. 이전·개선 각 956개 Job이 직접 비교 대상이다. Smoke, Regression, Standard 2명은 G·H·I 모두 포함하고 Stability는 기존 H만 포함한다. G와 I의 Stability 220개 Job은 추가 검증이다. 기존 표본 비교 파일을 만든 다음 전체 Standard 5,364개 Job을 실행했다. 15개 최종 실행은 총 6,540개 Job이다. 전체 Standard에는 앞선 두 사용자가 포함되므로 두 집단을 합산해 독립 표본으로 해석하지 않는다.

- G는 GeneralMemory OFF, H는 ON과 Hashing, I는 ON과 Qwen3-Embedding-0.6B다. 모든 실험에서 유휴 장기기억은 비활성화했다. 실행별로 새 SQLite 파일, 합성 소유자 범위와 세션 공간을 사용했다. 운영 AWS와 RDS를 사용하지 않았다.
- gemma4:26b, Q4_K_M, Ollama {manifest['ollama']['version']}, {manifest['gpu']['name']}, CPU 임베딩, 동시 요청 1개, temperature 0, top_p 1, 시드 42, think false, 입력 창 16,384, 생성 상한 512를 유지했다. Job 제한은 120초, 모델 제한은 60초다. 같은 설정이라도 지연과 생성 결과에 변동이 있다.
- 평가 원본 보존을 위해 build/gm-eval 복사본에서 실행했다. 데이터셋·정답·grade·runner·stats·report·실험 설정은 바이트 단위로 대조했다. [평가 어댑터 차이](reproduce/evaluation.patch)는 대상 경로, 구문 오류 구분, 프로토콜 검사, 원문과 관측 기록에 한정된다. 원래 코드와 동일한 grade 함수가 최종 HTTP 응답을 채점한다. 별도 모델 판정은 사용하지 않았다.
- 기존 진단은 재현한 Context와 요청 해시를 대조했다. 이번에는 서버가 실제 반환한 검색·Context·검증 결과와 Commit을 복사본에서 관측하고 Worker의 실제 요청과 비교했다. 종료 후 DB를 읽기 전용으로 열어 상태, 연산 영수증과 인덱스를 대조했다. 기록 시각은 직렬 실행한 요청 구간으로 나누고 소유자 일치를 검사했다.
- 첫 사전 실행에서 Smoke의 누락된 거주지 대상과 호칭 후처리 문제를 발견했다. 첫 중간 실행은 338개 Job에서 종료했다. 두 번째 중간 실행에서 실제 복수 발화가 선택 출처 없이 거부되고, 취소한 일정과 남아 있는 별개 목표가 혼동되는 사례가 확인돼 690개 Job에서 종료했다. 필수 필드와 생성 예시를 일치시키고 취소 상태 투영을 보완했다. 두 중간 실행 원본을 모두 보존하고 전체 실험을 새 DB에서 같은 코드로 다시 실행했다. 사전 실행을 최종 분자와 분모에 넣지 않았다.

## 같은 조건의 수정 전후

{table(['지표','기존','개선','변화','산정 기준'],comparables())}

347개 채점 질문 중 이전 exact에서 개선 비정답으로 바뀐 질문은 {sum(n for (x,y),n in pairs.items() if x=='exact' and y!='exact')}개다. 이전 비정답에서 개선 exact로 바뀐 것은 {sum(n for (x,y),n in pairs.items() if x!='exact' and y=='exact')}개다. [질문별 전후 응답](data/question-pairs.csv)에서 두 방향을 모두 볼 수 있다.

## 실험군별 결과

{table(['평가','군','기존 전체 정답','개선 전체 정답','기억 필요 정답','전체 저장','정답 Context 답변','실패 Job','호출/Job','평균 초'],runtable())}

Regression 20개 시나리오에는 여러 사용자가 함께 등장해 26개 합성 계정, 66개 Job, 31개 채점 질문이 있다. Smoke는 54개 Job, 24문항이다. Standard 표본의 실제 회상 기준선 7/38은 H와 I 각각의 수치다. 두 군의 합계는 14/76이다.

### 독립 계정 반복

{table(['사례','기존 H','개선 G','개선 H','개선 I'],stability_rows())}

각 군의 5개 사례마다 계정 10개를 독립적으로 사용했다. 설정 60개와 질문 50개로 군별 110개 Job이다. 중단 사례는 등록, 중단, 회상 3개의 세션으로 구성된다. 원문과 DB, 검색, 실제 모델 Context, 후처리를 포함한 추적 파일을 [G](data/stability-G.jsonl), [H](data/stability-H.jsonl), [I](data/stability-I.jsonl)별로 제공한다.

### Standard 전체 20명

{table(['항목','G · OFF','H · Hashing','I · Qwen'],full_rows(fkeys))}

{table(['기억 ON 범위','최신화','과거','현재','기억 없음','허위 응답','표식 노출'],bycohort())}

전체 20명은 수정 전 동일 규모의 실측값이 없어 군 간 차이만 비교한다. 기존 표본 수치를 20명 기준선으로 외삽하지 않았다. 실험군 차이에는 앞선 대화에 따른 후보·DB 상태 변화와 도구 호출 차이도 섞일 수 있다.

## 지연과 모델 사용량

{table(['범위','Job','모델 호출','호출/Job','입력 토큰/Job','출력 토큰/Job','평균 초','P50','P95','P99'],costs())}

시간은 HTTP 제출부터 기존 평가기의 종료 상태 폴링까지다. 모델 준비 호출은 제외하고 재생성·재계획·실행 Agent 요청은 포함했다. P50은 중앙값, P95와 P99는 오름차순에서 해당 비율에 표본 수를 곱해 올림한 순위다. 응답 시간이 없는 항목은 지연 분모에서 제외한다. 전체 개선 실행 지연 측정은 {ra['latency']['n']:,}/{ra['jobs']:,}개다. 입력·출력은 Worker가 보고한 토큰 합계를 Job 수로 나눈 값이다. 로컬 실행이고 과금 단가와 전력 실측이 없으므로 화폐 비용을 추정하지 않았다. 추적 기록의 I/O도 개선 실행의 지연에 포함된다.

## 분모와 한계

- 저장 대상은 원본 changes가 있고 채점 질문이 아닌 ON 설정 발화다. 원본에는 가정이나 일시적 발화도 포함된다. 안전하게 저장을 거부해도 이 분모에서는 실패다. 후보는 최종 Planner의 memoryActions를 Job당 한 번 센다. 개별 객체 수와 다르다. 1차 통과는 모델 제안의 구조·출처 확인이며 실제 발화의 근거·저장소 충돌 검사는 Commit 단계에 남아 있다.
- DB 저장은 해당 소유자와 요청 지문의 memory_operations 영수증 기준이다. 의미가 완벽히 일치했다는 뜻은 아니다. 종류별 후보 저장은 delete와 noop을 제외한 해당 종류의 후보가 있던 Job 중 반영된 비율이다. 복수 종류 발화는 중복될 수 있다.
- 조회 분모는 원본 evidenceMessageIds와 해당 소유자의 레코드 source_id를 대조해 각 허용 표현이 본문에 있는 경우다. Topic만으로 인정하지 않는다. 기억 불필요 질문, 현재 금융 조회와 원 진단에서 별도 분리한 지명 모호 사례는 이 분모에서 제외한다. ENDED나 CANCELLED가 상태에만 남은 경우에는 문자열 조건을 충족하지 못할 수 있다. 이 경우에도 원래 최종 응답 채점은 그대로다.
- 첫 검색은 최대 10건이다. 여러 문서가 모두 필요하면 마지막 필수 문서의 순위를 사용한다. Profile은 별도 투영하므로 순위 분모에서 제외한다. 현재 거주지 또는 활성 계획이 검색과 별도로 투영돼 Context에 들어간 경우가 있다. 대응 표본에서 검색 누락 후 직접 전달은 {cur['context_from_projection']}건이다. 따라서 조회 성공 후 전달의 분모와 Context가 맞은 답변의 분모가 다를 수 있다.
- 기존 지표의 Fact 검색 32/56은 혼합 질문을 포함한 비프로필 조회다. 개선 뒤에는 Plan도 이 분모에 들어간다. 종류별 조회·정답은 각 종류가 정답 문서에 포함된 질문 중 필요한 모든 문서를 조회했거나 정확히 답한 비율이다. 종류별 비교에서 중복 질문과 분모 이동에 유의해야 한다.
- 전체 정답은 exact만 센다. UPDATES는 current, schedule, resolved, ended, cancel, preference, replan, finance_update, goal 범주의 답변 정답률이다. DB 변경 건수와 구분한다. 허위 응답은 고정 채점기의 판정이므로 실제 오류와 과탐을 모두 개별 확인해야 한다. 노출은 원본 peerMarkers가 있는 질문의 탐지 결과다. 표본에서 0건이라도 모든 가능한 정보 유출이 없다는 보장은 아니다.
""")


def dashboard():
    esc=lambda x:html.escape(str(x))
    def htable(cols,rows):
        return ('<div class="scroll"><table><thead><tr>'+''.join(f'<th scope="col">{esc(c)}</th>' for c in cols)+
        '</tr></thead><tbody>'+''.join('<tr>'+''.join(f'<td>{esc(v)}</td>' for v in r)+'</tr>' for r in rows)+'</tbody></table></div>')
    def bar(val,col,label):
        return ('<div class="l"><b>'+label+'</b><div class="track"><i class="'+col+'" style="width:'+str(pct(val) or 0)+
            '%"></i></div><span>'+f(val)+'</span></div>')
    def comp(title,v1,v2):
        return ('<article><div class="ct"><h3>'+title+'</h3><strong>'+delta(v1,v2)+'</strong></div>'+
                bar(v1,'before','이전')+bar(v2,'after','개선')+'</article>')
    funnel=''.join(comp(label,before[k],after[k]) for k,label in [
        ('json_final','Planner JSON'),('candidate','후보 생성'),('validated','후보 검증'),
        ('overall','전체 저장'),('recall','저장된 기억 조회'),('given_context','정답 Context에서 응답')])
    def triptych(k,title):
        return '<article><h3>'+title+'</h3>'+''.join(bar(metric('full-'+g,k),'group'+g,g) for g in 'GHI')+'</article>'
    grp=''.join(triptych(k,title) for k,title in [('all_questions','전체 정답'),('positive','기억이 필요한 질문'),('current','현재 정보'),('past','과거 정보'),('update','상태 최신화'),('abstain','기억 없음·가정')])
    def tile(title,number,subtitle):
        return '<div class="tile"><div>'+title+'</div><b>'+number+'</b><small>'+subtitle+'</small></div>'
    cards=(tile('동일 표본의 저장 성공',pc(after['overall']),f"기존 {pc(before['overall'])} · {delta(before['overall'],after['overall'])}")+
           tile('기존 출처 오류 이후 저장',str(sum(r['receipt'] for r in matched))+' / 99','동일 발화 · 새 Job')+
           tile('전체 Standard 실제 회상',pc(metric('full-I','positive')),'Qwen · 기억 필요 문항')+
           tile('사용자 간 표식 노출',str(m['after_all']['rates']['leak'][0])+'건',str(m['after_all']['rates']['leak'][1])+'개 표식 검사 질문'))
    snippets=[]
    for r in a:
        if not r['question'] or r['op']!='chat':continue
        left=old.get((r['run'],r['event']))
        x={'g':r['run'][-1],'s':r['run'].split('-')[0],'k':r['run']+' / '+r['event'],'cat':r['category'],'q':r['text'],
           'prev':left['reply'] if left else None,'p':left['score'] if left else None,'a':r['reply'],'ok':r['score'],
           'reason':r['reason'] or '', 'state':('원본 진단의 문서 대조 제외' if not r.get('eligible') else
           '근거 일치 기록 미확인' if not r['stored'] else '정답 Context 전달' if r['context'] else
           '조회 후 전달 누락' if r['recalled'] else '검색 누락')}
        snippets.append(x)
    view=r'''<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Fintris · 장기기억 개선 실측 보고서</title>
<style>
:root{--ink:#132e35;--sub:#46636b;--paper:#f4f7f6;--edge:#dce6e4;--sea:#087866;--cold:#435caa}
*{box-sizing:border-box}body{margin:0;background:var(--paper);font:15px/1.64 "Malgun Gothic","Apple SD Gothic Neo",system-ui,sans-serif;color:var(--ink);font-variant-numeric:tabular-nums;word-break:keep-all}main,header div,nav div,footer{width:min(1200px,92vw);margin:auto}
header{background:#10323a;color:#f9fffd;padding:48px 0 52px}header p{color:#d1e3e3;margin-bottom:0}header b{letter-spacing:.12em;color:#9fe2cb;font-size:12px}h1{font-size:clamp(28px,4.2vw,47px);line-height:1.3;letter-spacing:-.055em;margin:16px 0 10px}h2{font-size:25px;letter-spacing:-.04em;margin:0 0 10px}h2 em{font-size:14px;color:var(--sea);font-style:normal;letter-spacing:.1em;margin-right:12px}h3{font-size:16px;margin:0 0 12px}a{color:#076c62;text-underline-offset:4px}nav{border-bottom:1px solid var(--edge);background:white;position:sticky;top:0;z-index:3}nav div{display:flex;gap:24px;overflow:auto;white-space:nowrap}nav a{font-weight:bold;text-decoration:none;padding:12px 0}
section{margin:46px 0;scroll-margin-top:68px}.grid,.cards{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:15px}.cards{grid-template-columns:repeat(4,minmax(0,1fr));margin-top:26px}
.tile,article,details,.scroll{border:1px solid var(--edge);border-radius:12px;background:white;overflow:hidden}.tile,article,details{padding:20px 22px}.tile b{font-size:32px;color:var(--sea);display:block;letter-spacing:-.03em;margin:3px 0}.tile div,small,.note,p{color:var(--sub)}.ct{display:flex;justify-content:space-between;gap:8px}.ct strong{color:var(--sea)}
.l{display:grid;grid-template-columns:32px minmax(50px,1fr) 157px;align-items:center;gap:10px;font-size:13px;margin:7px 0}.l span{text-align:right}.track{height:12px;background:#eef3f2;overflow:hidden;border-radius:4px}i{display:block;height:100%;border-radius:4px}.before,.groupG{background:#92a7b2}.after,.groupI{background:#098675}.groupH{background:#5069b7}
.scroll{overflow:auto;margin:16px 0}table{width:100%;border-spacing:0;text-align:right;white-space:nowrap;font-size:13px}th,td{padding:11px 14px;border-bottom:1px solid #e8efec}th{background:#e6efec;color:#345650}td:first-child,th:first-child{text-align:left;font-weight:bold}tbody tr:hover{background:#f2faf7}tr:last-child td{border-bottom:0}details{margin-top:15px}summary{cursor:pointer;font-weight:bold}.callout{border-left:4px solid var(--sea);background:#e8f4ef;padding:15px 20px;margin:16px 0}.filters{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:15px 0}select,input,button{font:inherit;border:1px solid #b6cac6;border-radius:7px;background:white;padding:8px 12px;color:var(--ink)}button{cursor:pointer}button:disabled{opacity:.45}input{min-width:0;flex:1}#list{display:grid;gap:10px}#list article{overflow-wrap:anywhere;white-space:pre-line}#list p{margin:7px 0;color:var(--ink)}#list small{display:block}.tag{font-size:12px;color:#8b4016;letter-spacing:.02em}.good{color:var(--sea)}footer{border-top:1px solid var(--edge);padding:26px 0 52px}
@media(max-width:900px){.cards{grid-template-columns:repeat(2,minmax(0,1fr))}.grid{grid-template-columns:1fr}.tile{padding:16px}.tile b{font-size:26px}}@media(max-width:550px){.l{grid-template-columns:29px 1fr 132px;gap:5px;font-size:12px}.cards{gap:8px}.tile{font-size:13px;padding:12px}.tile b{font-size:22px}article{padding:15px}nav div{gap:18px}section{margin:28px 0}h2{font-size:22px}input{flex-basis:100%}}
@media print{body{background:white;font-size:10pt}nav,#explore{display:none}header{padding:12px 0}header,header b,header p{color:var(--ink);background:white}.scroll{overflow:visible}table{font-size:8pt;white-space:normal}th,td{padding:4px}article,tr{break-inside:avoid}.grid{grid-template-columns:1fr 1fr}.cards{grid-template-columns:1fr 1fr}.l{font-size:10px;grid-template-columns:22px auto 100px}*{print-color-adjust:exact}}
</style></head>
<body><header><div><b>FINTRIS　/　GENERALMEMORY　·　2026.12</b><h1>다음 대화에서도 기억했을까?</h1>
<p>gemma4:26b　·　기존 956개 Job과 같은 조건의 비교　·　개선 서버 6,540개 Job　·　Standard 20명</p></div></header>
<nav><div><a href="#compare">전후 비교</a><a href="#stability">반복 검증</a><a href="#standard">전체 Standard</a><a href="#speed">응답 비용</a><a href="#explore">대화 찾기</a><a href="#scope">측정 범위</a></div></nav>
<main><div class="cards">@@CARDS@@</div>
<section id="compare"><h2><em>01</em>저장부터 회상까지</h2><p>기준선과 동일한 실행 10개를 비교했다. 각 단계의 분모가 다르다. 표에 표시한 변화량은 퍼센트포인트다.</p><div class="grid">@@FUNNEL@@</div>
<div class="callout">@@TAKEAWAY@@</div>@@GOALS@@
<details><summary>전체 지표와 분모 보기</summary>@@CMP@@</details></section>
<section id="stability"><h2><em>02</em>다른 세션에서 반복한 다섯 질문</h2><p>각 실험군에서 사례당 서로 다른 사용자 10명으로 확인했다. 같은 조건을 반복한 결과이므로 새로운 표현에 대한 정확도와 구별해야 한다.</p>@@STABILITY@@
<p>원문·출처·Commit·DB·검색·Context·최종 답변　<a href="data/stability-G.jsonl">OFF</a>　<a href="data/stability-H.jsonl">Hashing</a>　<a href="data/stability-I.jsonl">Qwen</a></p></section>
<section id="standard"><h2><em>03</em>Standard 전체 사용자 20명</h2><p>G는 기억 OFF, H는 Hashing, I는 Qwen이다. 전체 20명의 종전 실행은 없어 개선 서버의 세 실험군을 비교했다.</p><div class="grid">@@GRP@@</div>@@RUNS@@<p>기억 필요 문항은 원래 채점기가 요구하는 사실이 있는 질문이다. 부분 정답은 정답 수에 포함하지 않았다.</p>
<details><summary>실패 원인과 다음 단계</summary>@@ISSUES@@</details></section>
<section id="speed"><h2><em>04</em>응답 시간과 모델 사용량</h2><p>응답 시간은 초 단위다. 호출 수와 토큰은 실제 로컬 모델 사용량이다. 단가와 소비전력 추정치는 포함하지 않았다.</p>@@COSTS@@</section>
<section id="explore"><h2><em>05</em>실제 합성 대화 찾기</h2><p>최종 실행의 채점 대상 Chat 질문을 모았다. 대응되는 이전 실행이 있으면 두 답변을 함께 표시한다.</p>
<div class="filters"><select id="suite" aria-label="평가 종류"><option value="">전체 평가</option><option value="smoke">Smoke</option><option value="regression">Regression</option><option value="stability">Stability</option><option value="standard">Standard 표본</option><option value="full">Standard 전체</option></select>
<select id="group" aria-label="실험군"><option value="">모든 실험군</option><option value="G">G · OFF</option><option value="H">H · Hashing</option><option value="I">I · Qwen</option></select>
<select id="grade" aria-label="채점 결과"><option value="">전체 채점</option><option value="gain">정답으로 개선</option><option value="loss">정답에서 하락</option><option value="exact">정답</option><option value="partial">부분 정답</option><option value="wrong">오답</option></select>
<input id="query" placeholder="질문, 응답, 분류 또는 이벤트 ID" aria-label="대화 검색"></div><div id="list"></div><div class="filters"><button id="prev">이전</button><span id="count" aria-live="polite"></span><button id="next">다음</button></div></section>
<section id="scope"><h2><em>06</em>측정 범위와 배포 조건</h2>
<p>사용자별 새 DB 범위와 세션을 생성했다. 모든 군에서 기존 유휴 기억은 껐다. 저장은 데이터베이스의 요청 영수증 기준이다. 내용과 시점이 정확했는지는 별도 문항으로 확인했다. 사용자 간 노출은 다른 계정 표식을 넣은 문항에서만 측정했다.</p>
<p>평가 사본의 Worker는 문법 오류 신호를 전달했다. 기존 운영 Worker가 보내는 일반 오류는 재시도하지 않는다. 호환 패치는 사본에서 검증했고 운영 환경에는 배포하지 않았다.</p>
<p><a href="SUMMARY.ko.md">요약</a>　<a href="IMPLEMENTATION.ko.md">구현</a>　<a href="SOURCE_VALIDATION.ko.md">출처</a>　<a href="JSON_STABILITY.ko.md">JSON</a>　<a href="MEMORY_UPDATE.ko.md">상태 전환</a>　<a href="EVALUATION.ko.md">평가</a>　<a href="REMAINING_ISSUES.ko.md">남은 문제</a></p></section></main>
<footer><a href="data/comparison.csv">전후 비교 CSV</a>　<a href="data/question-pairs.csv">대응 질문</a>　<a href="data/metrics.json">전체 지표</a>　<a href="data/manifest.json">실험 해시</a></footer>
<script type="application/json" id="dataset">@@DATA@@</script>
<script>
const el=id=>document.getElementById(id),data=JSON.parse(el('dataset').textContent),gradeNames={exact:'정답',partial:'부분 정답',wrong:'오답'};
let page=0;
function draw(){
 const [s,g,h,q]=['suite','group','grade','query'].map(id=>el(id).value.trim());
 const rows=data.filter(r=>(!s||s===r.s)&&(!g||g===r.g)&&(!h||h===r.ok||(h==='gain'&&r.p&&r.p!=='exact'&&r.ok==='exact')||(h==='loss'&&r.p==='exact'&&r.ok!=='exact'))&&(!q||Object.values(r).join(' ').toLowerCase().includes(q.toLowerCase())));
 const n=6, from=n*page, list=el('list');list.replaceChildren();
 for (const r of rows.slice(from,from+n)){
   let card=document.createElement('article');
   function add(kind,text,cls){let tag=document.createElement(kind);tag.textContent=text;if(cls)tag.className=cls;card.appendChild(tag)}
   add('small',r.k+'　·　'+r.cat);add('b',r.q);
   if(r.p)add('p','이전 ('+gradeNames[r.p]+')　'+(r.prev||'응답 없음'));
   add('p','개선 ('+gradeNames[r.ok]+')　'+(r.a||'응답 없음'));
   add('div',r.state+(r.reason?'　·　'+r.reason:''),'tag '+(r.ok==='exact'?'good':''));
   list.appendChild(card)
 }
 el('count').textContent=rows.length?(from+1)+'–'+Math.min(rows.length,from+n)+' / '+rows.length+'건':'일치하는 대화가 없습니다.';
 el('prev').disabled=!page;el('next').disabled=from+n>=rows.length;
}
for(const id of ['suite','group','grade','query']) el(id).addEventListener('input',()=>{page=0;draw()});
el('prev').onclick=()=>{page--;draw()};el('next').onclick=()=>{page++;draw()};draw();
</script></body></html>'''
    vals=dict(CARDS=cards,FUNNEL=funnel,TAKEAWAY=esc(headline),GOALS=htable(['목표','기준','측정','판정'],goalrows),
              CMP=htable(['항목','기존','개선','변화','산정 기준'],comparables()),
              STABILITY=htable(['사례','기존 H','개선 G','개선 H','개선 I'],stability_rows()),GRP=grp,
              RUNS=htable(['평가','군','기존 전체 정답','개선 전체 정답','기억 필요 정답','전체 저장','정답 Context 답변','실패','호출/Job','평균 초'],runtable()),
              ISSUES=''.join('<p>'+esc(x)+'</p>' for x in nextsteps),
              COSTS=htable(['범위','Job','모델 호출','호출/Job','입력/Job','출력/Job','평균','P50','P95','P99'],costs()),
              DATA=dump(snippets).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026'))
    for k,v in vals.items():view=view.replace('@@'+k+'@@',v)
    save('REPORT.ko.html',view)


headline="기존 대응 표본에서 296개 저장 대상 중 247개를 반영했다. 출처 실패는 관측되지 않았다. 정답 근거를 받은 응답은 118/128로 목표 95%에 미달했다."
nextsteps=[
"상태 갱신과 과거 정보 구분을 우선 점검한다. 최신 주소와 과거 경험, 한 활동의 중단과 별도 취미를 구분해야 한다.",
"다른 사용자 표식이 있는 문항과 소유권·삭제 테스트를 분리해서 판단한다. 전체 Standard에는 사용자 간 표식 문항이 없다.",
"이 페이지의 전후 비교는 버그 수정 단계까지다. 정책 확대와 D8을 결합한 핵심 대화는 별도 배포 검증 자료를 참조한다."]
def finish():
    sources()
    json_report()
    evaluation()
    dashboard()
    full=metric('full-I','positive')
    save('SUMMARY.ko.md',f"""
# GeneralMemory 개선 결과

[시각화](REPORT.ko.html) · [측정 방법과 전체 수치](EVALUATION.ko.md) · [최종 이중 기억 검증](../../deployment/MEMORY_DEPLOYMENT.ko.md)

{headline}

{table(['목표','기준','대응 표본','판정'],goalrows)}

## 측정 범위

- 버그 수정판의 15개 실행 6,540개 Job을 종료했다. 기존 진단과 같은 956개 Job에서 Planner 문법 성공은 909/947에서 946/947, 검증은 151/250에서 268/274, 전체 저장은 141/296에서 247/296으로 바뀌었다. 기존 출처 실패 99개 중 86개가 새 실행에서 DB에 반영됐다.
- 기존 Standard 2명의 회상은 H·I 각각 7/38에서 17/38로 변했다. 새 Standard 전체 20명은 OFF {f(metric('full-G','positive'))}, Hashing {f(metric('full-H','positive'))}, Qwen {f(full)}다. 20명 범위의 수정 전 동일 비교군은 없었다.
- 이 수치는 정책 확장 및 MindMap 연결 **이전** 결과다. 배포 우선으로 바뀐 시점에 추가 대규모 비교를 중단했다. [정책 선택](POLICY.ko.md)과 [최종 소규모 대화 기록](../../deployment/verification/CORE.ko.md)을 분리했다.

## 문서

[구현](IMPLEMENTATION.ko.md) · [출처](SOURCE_VALIDATION.ko.md) · [JSON](JSON_STABILITY.ko.md) · [상태 전환](MEMORY_UPDATE.ko.md) · [제한별 검토](RESTRICTIONS.ko.md) · [남은 과제](REMAINING_ISSUES.ko.md) · [재현 범위](reproduce/README.ko.md)
""")
    show=[r for r in a if r['run']=='full-I' and r['category'] in {'past','current','cancel','goal','schedule','preference','resolved'}]
    taken=[]
    for cat in ('past','current','cancel','goal','schedule','preference','resolved'):
        for ok in [True,False]:
            r=next((r for r in show if r['category']==cat and r['exact']==ok),None)
            if r:taken.append([r['event'],cat,r['text'],r['reply'][:170],r['score']])
    save('MEMORY_UPDATE.ko.md',f"""
# 기억의 최신화와 과거 회상

일정의 실행 방식 PLAN과 장기 일정 Plan을 구분했다. 기존 대응 평가에서 Plan 저장이 없던 문제는 관리자의 생성 기능에 앞서 후보 종류와 출처에서 발생했다. 같은 평가에서 계획 제안이 포함된 {after['plan_write'][1]}건 중 {after['plan_write'][0]}건의 발화가 반영됐다. 이 수치는 제안별 의미 정확도와 다르다.

| 대상 | 생성과 수정 | 과거와 삭제 |
|---|---|---|
| Profile | 허용된 key와 값으로 upsert한다. 이름, 호칭, 일하는 신분을 분리한다 | 같은 키는 최신값을 쓴다. 이력 테이블을 일반 조회에 그대로 보내지 않는다 |
| Topic | Fact와 Plan에 따라 자동 생성하고 최종 자식 상태에서 요약을 다시 만든다 | 제목에 남는 삭제·대체 값을 지우고 빈 주제를 제거한다 |
| Fact | add·upsert로 추가, 명확한 update에서 기존 SUPERSEDED와 후속 replaces 연결 | end는 ENDED, resolve는 RESOLVED. 유효 기간을 적용한다. 학원과 연주는 대상 범위가 다르다 |
| Plan | 새 계획은 PLANNED 또는 SCHEDULED. 변경은 update, 연기는 POSTPONED이며 이전 일자를 임의 유지하지 않는다 | cancel은 CANCELLED, complete는 COMPLETED. 과거로 제공할 때 진행 중으로 안내하지 않도록 상태를 보낸다 |
| 삭제 | 명확한 범위에서만 delete를 허용한다. 전체 삭제는 신뢰된 호스트의 별도 호출이다 | 일반 검색·과거 조회·색인 대상에서 제외한다. 보조 사건의 차단 범위는 배포 문서에 정리했다 |

## 실제 대화의 성공과 실패

{table(['Standard I 이벤트','분류','발화','답변 앞 170자','원 채점'],taken)}

테스트의 성공과 실대화의 차이는 분명하다. 모델이 정확한 계획을 제안하고 대상을 맞혔을 때의 상태 전환은 검증했다. 실제 전체 Qwen 평가의 변경 질문 정답은 {f(metric('full-I','update'))}다. 날짜, 정정 대상, 목표 완료의 누락은 별개 실패다.
""")
    save('REMAINING_ISSUES.ko.md',f"""
# 남은 과제

1. 근거 전달 후 정답률이 기존 67/68에서 118/128로 하락했다. 전달된 문항 집합이 달라졌다. 금액이나 목표를 제시해도 달성 여부를 잘못 해석하고 이름과 호칭을 혼동한 응답이 있다. 정답 단어를 포함한 문서가 항상 현재 시점을 증명하지는 않는다.
2. 전체 Standard Qwen의 현재 정보 {f(metric('full-I','current'))}, 과거 정보 {f(metric('full-I','past'))}, 전체 저장 {f(metric('full-I','overall'))}는 짧은 반복 시험보다 취약하다. 주거 표현을 단기 체류로 해석하거나 두 기록이 함께 활성으로 남는 경우, 과거 경험과 일시 상태의 과도한 차단, 계획 대상 충돌을 추가로 관찰해야 한다.
3. 문법 성공과 상태 계약은 별도다. [Worker 패치](reproduce/structured.patch)를 적용하지 않은 외부 Worker가 일반 실패만 반환하면 서버는 추정 재시도를 하지 않는다. 원본 Worker는 변경하지 않았다.
4. 출처, 삭제, 교차 사용자 격리는 구조적 검사와 유한한 사례에서 검증했다. 알려지지 않은 민감정보 표현·미세한 과장이나 원래 질문을 재진술하는 현상을 모두 탐지할 수는 없다.
5. 일정 변경으로 A~F 확대 비교는 중단했다. 정책별 장기 비용과 감성·의미적인 불필요 저장률, 오병합률, 대규모 MindMap 품질은 미측정이다. 후속 검증은 운영 전후의 배포 조건을 먼저 갖추고 실시한다.
""")
    save('POLICY.ko.md',"""
# 배포 시점의 정책 결정

[제한별 검토](RESTRICTIONS.ko.md) · [실제 사용 구성](../../deployment/MEMORY_DEPLOYMENT.ko.md)

기존 99건의 출처 실패는 서버의 발화 연결 오류였다. 버그 수정으로 검증 통과율은 97.8%까지 올랐다. 과거 경험, 한시적 사건과 복수 진술을 거부하던 추가 제한은 open 모드에서 완화했다. 추가 성능 실험 중단 요청에 따라 open을 기본으로 승격하지 않았다.

| 정책 | 저장 | 검색 | 실측 |
|---|---|---|---|
| A | classic | classic | 기존 버그 수정판 Qwen의 공통 282개 Job 재사용. 저장 93/118, 회상 49/74, 전체 채점 73/99 |
| B | open | classic | 미실행 |
| C | classic | wide | 미실행 |
| D | open | wide | 미실행 |
| E | open | all | 미실행 |
| F | open | dynamic | 미실행 |
| 배포 후보 | classic | dynamic + MindMap | 독립된 핵심 대화 검증만 수행 |

배포용 설정은 Qwen, 저장 classic, 검색 dynamic, 소규모 15건, 중간 규모 100건, 자동 최대 15건, MindMap 최대 5건이다. 작은 사용자에게 전체 자료를 주면서도 운영용 주 기억 범위를 15건에 맞추려는 선택이다. 임계점의 최적값, 불필요한 Context의 영향, 열린 저장의 부작용과 저장·검색의 상대적 기여도는 확인하지 못했다. 13개 주제 일상용 자료와 평가 스크립트는 작업 폴더 build/gm-policy에 보존했다. 기존 데이터셋이나 판정기를 수정하지 않았다.
""")
    doc=OUT/'REPORT.ko.html'
    view=doc.read_text('utf8').replace('<main><div class="cards">','<main><p class="callout">아래는 GeneralMemory 버그 수정판의 실측이다. 후속 A~F 비교는 일정 변경으로 중단했다.　<a href="POLICY.ko.md">정책 결정</a> · <a href="../../deployment/verification/CORE.ko.md">D8 통합 대화 결과</a></p><div class="cards">')
    save(doc.name,view)
if __name__=='__main__':finish()

