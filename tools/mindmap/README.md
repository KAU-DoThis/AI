# Fintris 초불이의 순차 기억 회수 데이터

대화에서 들은 개인별 기억을 원문 출처와 함께 저장하고, 새로운 발화에서 다음에 읽을 실제 기억과 멈출 시점을 지도하는 한국어 합성 데이터다. 초기 배포본과 검증 결과는 `data/fintris-recall-ko-v1/REPORT.md`에 있다.

초기판은 가상 사용자 24명, 원본 발화 1,270개, 공개 기억 700개, 회수 문항 171개, 탐색 상태 412개다. 여러 기억이 필요한 문항은 34개이고, 읽기 순서가 필수인 2개와 대체 충분 근거가 있는 1개는 모두 train에 속한다. validation과 test만으로는 선행 기억에 의존하는 회수 성능을 평가할 수 없다. 문항 수와 분할별 유형은 [검증 보고서](data/fintris-recall-ko-v1/REPORT.md)에 있다.

## v2 데이터와 학습된 회수 모델

v2는 가상 사용자 108명의 기억 3,305개로 구성된다. 1,343문항 중 497개에서 첫 기억이 후속 기억을 특정하는 단서를 제공한다. 독립 시험은 사용자 16명의 204문항이며, 이 중 순차 문항은 78개다. [v2 데이터 검증](data/fintris-recall-ko-v2/REPORT.md)

벡터 검색, 반복 검색, 직접 예측 신경망, Flow Matching을 같은 후보에서 비교했다. 세 seed의 체크포인트와 질문별 시험 trace, 사용자별 새 경험·정정 시연, CPU·GPU 시간 측정 결과가 있다. [학습·평가 결과](training/REPORT.ko.md) · [CPU로 시연 실행하기](training/RUN.ko.md)

## 데이터를 읽는 방법

저장소 루트에서 Python 3.10 이상으로 실행한다. 로더는 Python 표준 라이브러리를 사용한다.

```python
from pathlib import Path
from mindmap_fintris.loader import iter_examples, iter_inputs

release = Path("mindmap_fintris/data/fintris-recall-ko-v1")
for row in iter_examples(release, "train", action="READ"):
    state, label = row["input"], row["target"]
    by_id = {m["memory_id"]: m for m in state["memories"]}
    next_texts = [by_id[k]["text"] for k in label["acceptable_next_memory_ids"]]
    break

evaluation = iter_inputs(release, "test")
```

`next_texts`의 각 텍스트가 개별 FM 목표 후보다. 모든 상태를 읽으려면 `action`을 생략한다. 이때 종료 레이블도 함께 읽을 수 있다. 실제 사용자별 후보, 시각, 이미 읽은 순서가 보존되어 같은 자료에서 원질의 검색·연결 확장·학습형 상태 변환·FM 변환을 비교할 수 있다. 입력 필드와 분할 단위는 [데이터 계약](CONTRACT.ko.md)에 정의했다.

## 생성과 검증

기존 `mindmap_mvp`의 합성 언어용 및 영어용 코덱은 별도 실험 모델이다. 이 프로젝트는 한국어 대화 생성·검수에 이 PC에 설치된 로컬 Ollama를 호출한다. 분할 간 이야기 유사도 검사에는 기존 `pretrained_control`의 고정 Qwen3-Embedding-0.6B 인코더를 재사용한다. API 키를 읽거나 저장하는 단계는 없다.

`config.json`에서 버전, 분할 인원, 세션·발화·기억·질의 목표, 모델, 동시성, 호출·토큰·재시도 상한을 관리한다. `scenarios.json`의 각 행은 한 사용자의 숨겨진 이야기 소재다. 같은 원본의 두 변형은 같은 계보와 split에 배정한다. `generate.py`가 정한 생활·수지·관심·환경·목표·말투·도움 기대는 각각 독립적으로 섞는다. 생성부터 동결까지 예시 명령은 저장소 루트 기준이다.

```powershell
python -B -m mindmap_fintris.validate mindmap_fintris/runs/fintris-recall-ko-v1/pilot
python mindmap_fintris/generate.py dialogue
python mindmap_fintris/generate.py annotation
python mindmap_fintris/generate.py audit
python mindmap_fintris/generate.py repair
python mindmap_fintris/generate.py reaudit
python mindmap_fintris/generate.py adjudicate
python mindmap_fintris/generate.py additional
python mindmap_fintris/generate.py screen
python mindmap_fintris/semantic_overlap.py
python mindmap_fintris/generate.py release
python -B -m mindmap_fintris.validate mindmap_fintris/data/fintris-recall-ko-v1
python -B -m unittest discover -s mindmap_fintris
```

생성은 Ollama가 `127.0.0.1:11434`에서 설치된 모델을 제공하는 환경에서 동작한다. 구조 검증에 사용한 버전은 Python 3.10.10과 `jsonschema==4.26.0`이다. 새 환경에는 `python -m pip install jsonschema==4.26.0`으로 검증 의존성을 설치할 수 있다. 임베딩 명령은 `torch`와 `transformers` 및 기존 고정 리비전의 로컬 체크포인트가 있는 Python에서 실행한다. 이 PC에서 실제로 사용한 해당 실행 파일은 `H:\shs\projects\shsnaviserver\.venv\Scripts\python.exe`다.

1. `dialogue`가 원본 대화를 먼저 생성한다. 파일럿 2명의 검수 대상 대화는 배열 캐시를 재사용한다. 나머지 사용자는 화자가 명시된 생성 형식을 쓰고 같은 메시지 테이블로 정규화한다.
2. `annotation`이 실제 발화에서 기억을 추출하고 질의 시점까지 알려진 대화·기억으로 문제를 작성한다. 구조가 깨진 제안과 채택하지 않은 발화가 기록된다.
3. `audit`가 별도 검수 모델로 기억 출처·관계를 검사한다. 이 버전에서는 Codex가 변경을 밝힌 발화와 변경 대상의 발화를 다시 비교했다. 예컨대 전시 취소가 사진 모임 참석 계획까지 취소한 것으로 표시된 기억은 격리했다. 통과한 기억만으로 각 문제에 대해 정답을 가린 독립 풀이와 원문 대조를 실행한다. 행동, 최소 근거 조합, 선행 조건, 실제 인용을 확인한다.
4. `repair`는 문항마다 내용 수정안을 최대 하나 작성한다. 파일럿 여섯 문항과 u14의 합창단 연쇄 문항은 Codex가 당시의 원문을 읽고 수정안을 작성했다. 그 밖의 문항은 생성 모델이 고친다. 초기에 모델이 질문을 작성하는 대신 수정 설명만 반환한 기록은 `repair_format_v1.json`에 보존했다. 이 경우에만 응답 형식을 고쳐 본문 제출을 한 번 더 요청했다. `reaudit`는 수정안을 처음부터 다시 푼다. 재검수 의견이 일치하지 않거나 부정적이면 `adjudicate`에서 세 번째 로컬 모델이 각 문항을 한 번 판정한다. 수정안을 제시할 수 없었던 원문은 최초 판정의 한쪽에서 독립적으로 근거가 확인됐을 때만 재심 대상이 된다. 모델이 각 근거의 실제 출처, 최소성, 대체 근거와 읽기 순서를 입증해야 다음 검수로 넘어간다.
5. `additional`은 별도로 작성한 7번째 세션의 새 질문을 검증한다. 최초 문항과 수정안에 쓰지 않은 사실이나 구별되는 물음을 찾기 위해 Codex가 당시 원문과 기억을 읽고 사용자별로 최대 8개를 작성했다. 27B 검수 모델에는 질문·최근 발화·당시 후보·출처 원문만 준다. 모델이 정답, 유형, 작성 이유를 가린 채 내놓은 근거 집합·순서·인용을 제출안과 대조한다. JSON 응답을 완성하지 못한 경우를 포함해 입증되지 않은 답은 격리한다. 실제 작성물은 `additional_questions/`에 있고, 작성 지침은 `prompts/additional_author.txt`에 있다.
6. `screen`은 앞 단계 통과분 전체를 대상으로 Codex가 기록한 원문 대조 결과를 적용한다. 추가 질문은 작성자와 다른 담당자가 검수했다. 각 문항에는 질문과 당시 후보 집합의 해시, 판정 사유, 확인한 원문이나 기억의 인용이 있다. 근거나 주체가 다르거나 대체 정답·선행 조건이 불확실하면 격리한다. 이 대조와 변경 관계 검수는 Codex의 자동 의미 검수다. 세션별 토큰 수는 제공되지 않았으며 로컬 Ollama 요청량은 별도로 계측했다.
7. `release`는 통과분의 모든 허용된 읽기 경로와 종료 상태를 전개한다. 파일을 다시 열어 검사한 뒤 분할과 SHA-256을 동결한다. 버전이 이미 존재하면 입력의 일치 여부와 출력 무결성을 확인한다.

## 실행 기록

| 위치 | 내용 |
| --- | --- |
| `data/fintris-recall-ko-v1/` | 학습용 JSONL, 입력과 분리된 정답·검수 결과, 분할·해시·통계, 한국어 보고서 |
| `runs/fintris-recall-ko-v1/users/<사용자>/` | 원본 대화, 제안, 1차 판정, 수정안, 최종 판정과 통과분 |
| `runs/fintris-recall-ko-v1/additional_questions/` | 7번째 세션까지의 원문에서 독립 작성한 추가 문항 및 작성 주체 |
| `runs/fintris-recall-ko-v1/memory_screen/`, `screened/` | 원문 인용과 당시 후보의 해시에 연결된 변경 관계·회수 문항 검수 기록 |
| `runs/fintris-recall-ko-v1/cache/responses/` | 모델·프롬프트·스키마·옵션·작업 키로 식별한 실제 요청과 응답 |
| `runs/fintris-recall-ko-v1/runs/provider.sqlite3` | 성공·실패·재시도·토큰과 캐시 사용 원장 |
| `runs/fintris-recall-ko-v1/calibration/`, `runs/fintris-recall-ko-v1/pilot/` | 파일럿 교정 근거와 검증 산출물 |
| `prompts/`, `config.json`, `scenarios.json` | 생성·검수·수정 프롬프트, 초기 설정과 계보별 사건 소재 |
| `test_*.py` | 사용자 격리, 시간 유출, 정답 누출 등 결함을 주입해 검사하는 검증 전용 fixture |

중단되면 중단된 단계의 명령부터 재실행한다. 개별 사용자만 처리하려면 생성·검수 명령 뒤에 `--users u16`처럼 붙인다. 같은 요청은 캐시에서 읽으며 실패 횟수와 요청 예산은 원장에 남는다. GPU 실행기가 실패하면 작은 배치로 한 번 재시도하고, 같은 GPU 메모리 접근 오류가 반복된 요청만 CPU에서 한 번 복구한다. 실제 전송 옵션은 응답 캐시에 기록한다. 데이터 내용을 바꾸는 새 실험은 `config.json`의 `version`에 새 이름을 지정한다.

이 버전의 원본·모델 응답·Codex 검수 기록을 그대로 사용하면 최종 검증과 로딩은 오프라인에서 실행할 수 있다. 새 버전에서 대화나 질문을 바꾸면 해당 입력에 대한 검수 기록도 새로 작성한다. 실제 실행 명령과 파일럿 보정 내역은 [실행 기록](runs/fintris-recall-ko-v1/commands.ko.md)에 있다.
