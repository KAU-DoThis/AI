# 순차 기억 회수 데이터 계약

각 질문은 같은 사용자의 대화 기록 중 한 메시지 직후에 새로 들어온 발화다. 대화 생성에 사용한 주별 가상 달력은 2026년 1월 5일부터 시작한다. 저장 시각에는 한국 시간대 오프셋을 명시한다. 질문에 필요한 최근 메시지는 순서대로 참조한다.

| 파일 | 한 행의 단위와 역할 |
| --- | --- |
| `personas.jsonl` | 가상 사용자, 고정 split, 생성 계보, 비공개 성향 |
| `sessions.jsonl`, `messages.jsonl` | 대화 세션과 화자·원문·시각이 있는 개별 메시지 |
| `memories.jsonl` | 원문 출처에 연결된 기억, 공개 시각, 사건 시점, 이전 기억에 대한 변경 |
| `queries.jsonl` | 현재 발화, 최근 메시지 참조, 질의 시각, 그때의 사용자별 후보 목록 |
| `states.jsonl` | 질문 내 한 상태와 이미 읽은 기억 ID의 순서 |
| `annotations.jsonl` | 질문 유형, 최소 충분 근거 집합, 읽기 선행 조건, 답 선정 이유 |
| `answers.jsonl` | 상태별 READ 또는 STOP, 다음에 읽을 수 있는 모든 정답 ID, 근거 출처, 종료 이유 |

`schema.json`의 `$defs`에 각 테이블의 행 스키마가 있다. 기억과 메시지 ID로 출처를 조사할 수 있다. 최초 관측 직전의 원문, 정정 후 원문을 모두 보존하므로, 데이터 조사 시에는 질의의 `user_id`와 `as_of`를 함께 적용해야 한다.

## 기억의 유효 시점

`available_at`은 해당 기억의 모든 근거 메시지가 도착한 최초 시각이다. `event_time`은 원문에서 알 수 있는 사건 시점으로 날짜, 오프셋이 있는 시각, 또는 `null`이다. 다음 달 계획도 발표한 직후에는 접근할 수 있다.

변경을 밝힌 새로운 기억이 `relation.target_memory_id`로 과거 기억을 가리킨다. 변경이 알려진 시각을 `effective_at`에 넣는다. 로더는 질의 시점까지 알려진 변경만 적용한다. 예를 들어 1월 12일에 취소한 계획은 1월 5일의 질의에서 `active`이고, 1월 12일 취소 발화 이후에는 `cancelled`이다. 취소·정정 이전의 원래 내용을 묻는 질문에도 답할 수 있도록 과거 버전을 보존한다. 삭제된 대상은 삭제가 적용된 이후의 후보에서 빠진다.

## 근거와 다음 행동

`sufficient_evidence_sets`에서 각 내부 목록은 함께 읽으면 충분한 기억들이고, 바깥 목록은 가능한 대안들이다. `requires`에 선행 기억이 있는 노드는 해당 기억을 읽은 뒤 선택할 수 있다. 상태별로 이미 충족된 근거 집합이 있으면 즉시 종료한다. 남은 근거 집합 중 다른 선택지를 완전히 포함하는 집합은 제외한다. 예를 들어 충분한 근거가 `[A, C]` 또는 `[B, C]`일 때 A를 이미 읽었으면 C만 더 읽으면 된다. 시작 시 선행 조건이 없다면 A, B, C 모두 유효하다. 순서가 다른 경로도 상태로 보존한다.

READ의 `supporting_source_ids`는 허용된 다음 기억들의 출처 합집합이다. `sufficient_evidence`로 종료하는 경우에는 이미 완성한 근거 집합들의 출처를 제공한다. `no_useful_memory`는 질문에 도움이 될 저장 기억이 없는 경우다. `current_context_sufficient`는 현재 발화와 최근 대화만으로 충분한 경우다. 두 경우 모두 빈 근거 목록을 사용하며, 모든 STOP의 다음 기억 목록은 비어 있다.

## 후속 학습

다음 예시에서 `release_dir`은 검증을 통과한 JSONL 테이블들이 함께 있는 디렉터리다. 프로젝트 루트에서 실행한다.

```python
from mindmap_fintris.loader import iter_examples, iter_inputs

for record in iter_inputs(release_dir, "test"):
    observable = record["input"]
    # observable["memories"]는 후보의 실제 텍스트와 그 당시의 상태를 담는다.

for record in iter_examples(release_dir, "train", action="READ"):
    observable, target = record["input"], record["target"]
    options = set(target["acceptable_next_memory_ids"])
    next_memories = [m for m in observable["memories"] if m["memory_id"] in options]
```

`iter_inputs`가 반환하는 입력에는 현재 질의, 최근 대화, 질의 시각, 접근 가능한 후보와 선택 이력만 있다. `iter_examples`는 정답을 별도의 `target` 키에 붙인다. READ 예제에서 각 정답 노드의 텍스트를 별개로 임베딩해 사용할 수 있다. 종료 판단을 학습할 때에는 `action` 필터를 생략한다. 연결 확장 실험은 입력의 후보 텍스트와 그 시점에 알려진 변경 정보로 간선을 산출할 수 있다.
