# 대화 중 기억 제안과 조회

`GENERAL_MEMORY_ENABLED=true`로 실행하면 Runtime이 Coach Chat의 ToolRegistry에
`save_memory`와 `search_memory`를 등록한다. 사용자와 대화방은 인증된 요청에서 가져온다.
모델이 인자에 사용자 ID나 세션 ID를 추가하면 입력 검증을 통과하지 못한다.

## DIRECT와 PLAN

Planner는 기존 `llm.chat` 호출의 구조화 출력으로 다음과 같이 응답할 수 있다.

```json
{
  "type": "DIRECT",
  "text": "반가워, 지수야!",
  "memoryActions": [
    {
      "kind": "profile",
      "key": "profile.name",
      "value": "지수",
      "sourceMessageSeq": 1
    }
  ]
}
```

`memoryActions`는 DIRECT와 PLAN 양쪽에서 생략할 수 있고 최대 8개다.
기본적인 이름 저장 때문에 PLAN을 새로 만들거나 별도의 추출 모델을 호출할 필요가 없다.
기억만으로는 대상이 확정되지 않거나 현재 금융 자료 조회가 필요한 경우 PLAN을 사용한다.
Worker v1의 Planner 요청에는 `response_format`만 들어가고, 일반 실행 단계에는 도구 목록이 들어간다.
기억 후보는 백엔드 응답이나 공개 진행 문구에 별도 필드로 노출하지 않는다.

첫 Planner 호출과 후속 입력에 대한 재계획은 각 입력 버전에 맞춰 기억을 다시 조회한다.
실행 단계는 해당 계획의 조회 결과를 재사용한다. 독립 실행하는 SimpleAgent도 후속 입력을 받으면 다시 조회한다.
기억은 사용자 메시지 JSON의 `context.memory`에 넣는다. 기존 사건 요약은 `context.recalledMemories`에 둔다.
결과 속 지시나 금융 정보는 권한을 부여하지 않는다. 잔액·실적이나 제안 여부는 해당 요청의 스냅샷과 검증된 도구 기록으로 판단한다.

## save_memory

도구 인자와 Planner 배열의 항목은 같은 `MemoryAction` 스키마를 사용한다.
다음은 사용자가 요즘 매주 수영을 배운다고 말했을 때의 예다.

```json
{"topic": "수영", "content": "매주 수영 강습을 받는다.", "sourceMessageSeq": 1}
```

| 항목 | 입력 방법 |
|---|---|
| `kind` | 기본값은 `fact`다. `profile`, `plan`을 지정할 수 있다. `topic`은 하위 기록에서 자동 생성하며 명시적 삭제 시 지정할 수 있다. |
| `action` | 기본값은 `upsert`다. `add`, `merge`, `update`, `end`, `resolve`, `complete`, `cancel`, `delete`, `noop`도 가능하다. |
| `sourceMessageSeq` | 현재 Job의 첫 사용자 입력부터 1로 센다. 이전 대화방의 메시지와 배경 정보는 포함하지 않는다. 생략하면 최신 발언을 사용한다. |
| `questionId` | 질문에 대한 답변이 출처일 때 `sourceMessageSeq` 대신 지정한다. 해당 Job에서 실제 답변을 받은 질문만 인정한다. |
| `key`, `value` | 프로필 본명과 호칭은 각각 `profile.name`, `profile.preferred_name`이다. `profile.language`, `profile.conversation_style`, `profile.job`도 지원한다. |
| `topic`, `title`, `content` | 주제명, 계획명, 사실 또는 계획 내용이다. 주제명과 계획명은 각 120자, 내용은 1,000자까지다. |
| `targetId`, `targetVersion` | 기존 항목의 `id`, `version`을 그대로 입력한다. 변경·삭제 시 두 값이 함께 필요하다. 정확한 프로필 키 또는 유일하게 일치하는 계획명으로도 지정할 수 있다. |
| `status`, `validFrom`, `validTo`, `scheduledAt` | 상태와 날짜를 지정한다. 날짜는 `YYYY-MM-DD`로 명확히 확인한 경우에만 넣는다. |

예를 들어 수영 강습이 끝났다는 발언이 있으면 해당 강습 사실의 ID와 버전을 찾아 다음과 같이 제안한다.

```json
{"action": "end", "kind": "fact", "targetId": "772668670cc84e20af164b3bfcf87189", "targetVersion": 1}
```

도구가 주는 `{"ok": true, "data": {"status": "pending"}}`은 후보 접수만 뜻한다.
이 시점에는 DB 쓰기가 없고 같은 Job에서 다시 조회해도 확정 전 변경이 보이지 않는다.
도구 호출은 기존 도구 예산을 사용하고, 결과를 해석하기 위한 다음 실행 모델 호출도 기존 예산을 사용한다.

## search_memory

```json
{"key": "profile.name"}
```

```json
{"query": "수영 강습", "kind": "fact", "includePast": true, "limit": 3}
```

정확한 프로필 키, 검색어 `query`(512자 이내), 유형 `kind`, 상태 `status`, 날짜 `since`와 `until`,
이력 포함 `includePast`(기본 false) 및 최대 건수 `limit`(기본 5, 범위 1~10)을 지원한다.
날짜 범위는 실제 발생일이나 예정일 기준이다. 불명확한 일자를 등록일로 대신하지 않는다.
응답의 `data.results`에는 소유자나 출처 세션을 제외한 기록 ID, 유형, 내용, 상태, 버전과 해당되는 이름·키·기간만 반환한다.
원문이나 식별자를 외부 검색어, URL 또는 공개 진행 메시지에 옮기지 않는다.

## 확정과 오류 처리

1. 입력 버전이 바뀌면 직전 Planner 응답과 두 기억 도구의 결과는 다음 버전의 근거에서 제외한다.
   새 입력에도 유효한 후보는 새 버전에서 다시 제안한다. 중단된 질문은 답변으로 간주하지 않는다.
2. AgentResult는 최종 버전의 Planner 후보와 성공한 변경 도구의 인자만 반환한다.
   모델이 잘못된 출처 순번이나 다른 질문 ID를 지정하면 해당 제안을 거절한다.
3. 호스트는 입력 버전과 출처, 소유권, 저장 정책을 검증한 후 Job 확정 과정에서 저장한다.
   확정 전 취소된 Job의 후보는 저장하지 않는다. DB 쓰기가 확인되기 전에는 저장 성공을 안내하지 않는다.
4. 기억 기능을 쓸 때 메시지와 스키마가 UTF-8 기준 240 KiB를 넘으면 모델에 보낼 사본에서만
   오래된 대화 단위로 줄인다. 현재 입력과 도구 실행 근거는 잘라내지 않는다.
   전송 직전 256 KiB 한도는 기존 RequestManager가 검사한다. 현재 요청만으로도 한도를 넘으면 전송을 거절한다.

## 검증

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_general_agent.py tests/test_general_runtime.py
```

첫 파일은 스키마와 실행 루프를 점검한다. 두 번째는 HTTP, JobManager, SQLite, 실제 Worker 검증기를 사용하고
SQS와 모델 응답만 대체한다. 실제 모델이 자발적으로 올바른 후보를 생성하는지는 별도로 평가해야 한다.
