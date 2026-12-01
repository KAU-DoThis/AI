# Spring 백엔드 연동

내부 API는 모든 접수·조회·취소에 `X-Internal-Token`을 사용한다. 백엔드는 인증한 사용자의 userId와 해당 세션을 전달한다. 서버 토큰은 단일 신뢰 백엔드의 자격증명이다. 사용자 소유권 검증과 잔액 변경 승인은 Spring의 책임이다.

## 서비스 접수

| POST 경로 | 입력 | 완료된 Job의 result |
|---|---|---|
| /internal/ai/coach/room | userId, sessionId, blocks, waitingFunds. 두 배열 필수, 빈 배열 허용 | greeting, 서로 다른 suggestions 3개 |
| /internal/ai/coach/chat | userId, sessionId, **text**, 선택적 blocks, waitingFunds | text, transfer(선택적 제안 또는 null) |
| /internal/v1/classify | transactions 1~1000건, 선택적 userId | results |
| /internal/v1/classify/initial | transactions 1~5000건, 선택적 userId | results, recurring |

모든 서비스는 선택적 `requestId` 또는 `Idempotency-Key` 헤더를 지원한다. 처음 수락하면 HTTP **202**, `Location`과 `Retry-After: 1`을 반환한다. 백엔드는 다음과 같은 응답의 statusUrl을 그대로 사용한다.

```json
{
  "jobId": "e2a6d92b-2153-4486-8e1a-51603d61ae37",
  "status": "queued",
  "statusUrl": "/internal/ai/jobs/e2a6d92b-2153-4486-8e1a-51603d61ae37?userId=7&sessionId=room-a",
  "pollAfterSeconds": 1
}
```

chat에서 blocks/waitingFunds가 누락 또는 null이면 미제공, []면 비어 있음을 확인한 스냅샷이다. room은 두 배열을 매번 제공한다. sessionId를 trim하지 않는다. `transfer`는 이번 실행의 도구 결과에서 만든 `{fromBlockId,toBlockId,amount}`다. 여러 상충하는 제안이나 마지막 시도의 거절은 null로 처리한다. 변경 전 사용자 확인과 현재 잔액·소유권 재검증이 필요하다. [chat 입력](../examples/coach_chat_request.json) · [이동 제안 결과](../examples/chat_transfer_response.example.json)

거래 입력의 transactionId, occurredAt, amount, direction, merchantOrPayee, accountType, merchantType 및 기존 플래그와 분류 결과의 camelCase 필드를 유지한다. 초기 분석의 recurring은 기존 고정지출 블록 후보와 rule을 담는다. `GET /internal/v1/categories`에서 소비 12종과 이체 유형 4종을 조회한다.

## 상태, 이벤트, 취소

| 메서드·경로 | 동작 |
|---|---|
| GET /internal/ai/jobs/{jobId} | 저장된 최신 스냅샷 |
| GET /internal/ai/jobs/{jobId}/events?after=0&limit=50 | seq가 after보다 큰 이벤트를 오래된 순으로 반환 |
| POST /internal/ai/jobs/{jobId}/cancel | 대기 작업을 제거하거나 실행 중 핸들러에 취소를 전달한 뒤 스냅샷 반환 |

세 API 모두 **접수 때의 소유 범위와 정확히 같은** userId·sessionId 쿼리를 사용한다. 예를 들어 chat 이벤트 URL은 `/internal/ai/jobs/{jobId}/events?userId=7&sessionId=room-a&after=0`이다. 분류에 userId가 없었다면 쿼리도 생략한다. 범위 불일치·부재·만료는 404다. 취소는 반복 호출할 수 있으며 이미 종료된 Job은 기존 상태를 반환한다. 연결 종료와 폴링 중단은 취소 신호가 아니다.

계획 없는 room의 실행 중 스냅샷 예시다.

```json
{
  "jobId": "e2a6d92b-2153-4486-8e1a-51603d61ae37",
  "type": "coach.room",
  "status": "running",
  "activity": {"code": "waiting_for_model", "message": "모델 응답을 기다리고 있어요."},
  "progress": null,
  "details": null,
  "message": null,
  "plan": null,
  "result": null,
  "error": null,
  "createdAt": "2026-11-25T01:00:00+00:00",
  "startedAt": "2026-11-25T01:00:00.002000+00:00",
  "updatedAt": "2026-11-25T01:00:00.003000+00:00",
  "endedAt": null,
  "lastEventSeq": 5
}
```

queued → running → completed/failed/cancelled이며, 대기 중에도 취소·만료될 수 있다. 종료 시 activity는 null이다. completed의 result에는 서비스 결과가, failed의 error에는 안전한 code와 경우에 따라 retryable이 들어간다. cancelled는 result와 error가 null이다. waiting_for_model은 모델 응답을 기다린다는 뜻이다. Worker 내부 진행률은 제공되지 않는다.

이벤트 응답은 `{events:[{seq,at,type,data}],nextCursor,hasMore,historyLost}`다. 첫 조회는 after=0, limit은 1~100이다. nextCursor는 **실제 반환한 마지막 seq**이며 빈 페이지에서는 요청의 after를 유지한다. hasMore면 바로 다음 페이지를 읽는다. historyLost가 true면 스냅샷을 다시 읽고 해당 lastEventSeq부터 이어갈 수 있다. 이벤트에는 모델 원문, 금융 스냅샷, 도구 인자·원본 결과가 포함되지 않는다.

## 채팅 진행 화면

Spring은 기존과 같이 `POST /internal/ai/coach/chat`에 `userId`, `sessionId`, `text`와 이번 요청의 `blocks`, `waitingFunds`를 보내고, 접수증의 `statusUrl`을 폴링한다. 응답에 추가된 두 필드의 기본값은 null이다.

| 필드 | 화면에서 사용할 값 |
|---|---|
| `message` | 계획 생성 시 한 번 정해지는 짧은 안내 문구. 최종 답변은 `result.text`에 있다. |
| `plan` | 계획 제목과 전체 단계의 최신 공개 상태. `steps` 순서대로 표시하고 `currentStepId`에 해당하는 단계를 강조한다. |
| `plan.steps[].summary` | 단계가 끝났을 때 서버가 기록한 공개 요약. `startedAt`과 `endedAt`은 서버 시각이며, 해당 전이 전에는 null이다. |

처음 모델 응답을 기다릴 때는 `status: "running"`, `message: null`, `plan: null`이다. 예를 들어 “오늘 너무 힘들었어”에 바로 답하면 **완료 조회**의 주요 필드는 다음과 같다.

```json
{"status":"completed","message":null,"plan":null,"result":{"text":"오늘 어떤 일이 있었어? 이야기해도 괜찮아.","transfer":null},"error":null}
```

“생활비 블록을 확인하고 잔액이 충분하면 여행 블록에 5만 원을 옮겨줘”에 두 단계가 생성된 예다. 아래는 **첫 단계 실행 중** 상태 응답에서 진행 화면에 필요한 필드를 발췌한 것이다. 예시의 식별자는 가독성을 위해 줄였다.

```json
{
  "status": "running",
  "message": "블록을 확인하고 이동 제안을 준비할게요.",
  "plan": {
    "planId": "p1", "title": "여행 자금 이동 준비", "status": "running",
    "planRevision": 1, "currentStepId": "s1",
    "createdAt": "2026-12-01T01:00:01+00:00", "updatedAt": "2026-12-01T01:00:01+00:00",
    "steps": [
      {"stepId":"s1","title":"현재 블록 확인","status":"running","summary":null,"startedAt":"2026-12-01T01:00:01+00:00","endedAt":null},
      {"stepId":"s2","title":"이동 제안 준비","status":"pending","summary":null,"startedAt":null,"endedAt":null}
    ]
  },
  "result": null, "error": null
}
```

다음 표는 같은 Job을 조회할 때 보이는 필드다. 단계 정의와 순서는 매번 `plan.steps` 전체로 제공된다. 첫 응답을 늦게 읽으면 여러 단계가 이미 완료되어 있을 수 있다.

| 조회 시점 | Job / Plan 상태 | 현재 단계 | 단계 상태 순서 | 결과 |
|---|---|---|---|---|
| 첫 단계가 끝나고 제안을 준비 중 | running / running | s2 | completed, running | `result: null` |
| 제안 준비 완료 | completed / completed | null | completed, completed | `result.text`와 `result.transfer` |
| 조건부 제안을 만들기에 잔액 부족 | completed / completed | null | completed, completed | 잔액 부족 안내, `transfer: null` |
| 두 번째 단계에서 Worker 오류 | failed / failed | null | completed, failed | `result: null`, `error.code` |
| 두 번째 단계에서 취소 | cancelled / cancelled | null | completed, interrupted | `result: null`, `error: null` |

완료된 Job에서 같은 단계 ID와 최종 제안을 함께 읽을 수 있다. 아래 두 예시는 단계별 시각과 공통 메타데이터를 생략했다.

```json
{
  "status": "completed",
  "plan": {
    "planId": "p1", "status": "completed", "currentStepId": null,
    "steps": [{"stepId":"s1","status":"completed"},{"stepId":"s2","status":"completed"}]
  },
  "result": {
    "text": "‘생활비’에서 ‘여행’으로 50,000원 이동하는 제안이에요. 변경 내용을 확인해 주세요. 아직 잔액은 변경되지 않았어요.",
    "transfer": {"fromBlockId":1,"toBlockId":2,"amount":50000}
  },
  "error": null
}
```

같은 계획의 두 번째 단계에서 Job 제한 시간을 넘겼다면 다음과 같이 종료된다.

```json
{
  "status": "failed",
  "plan": {
    "planId": "p1", "status": "failed", "currentStepId": null,
    "steps": [{"stepId":"s1","status":"completed"},{"stepId":"s2","status":"failed"}]
  },
  "result": null, "error": {"code":"JOB_TIMEOUT"}
}
```

시작하지 않은 단계는 pending으로 남는다. 첫 모델 호출에서 실패했다면 `plan`도 null이다. 상태 GET과 이벤트 GET은 작업을 추가 실행하지 않는다. 기존 클라이언트는 같은 URL과 종료 상태, `result.text`와 `result.transfer`를 계속 사용할 수 있다.

제안 카드는 `result.transfer`에 값이 있을 때 표시한다. 앞 단계에서 제안 후보를 준비했더라도, 뒤 단계에서 조건을 검토해 제안을 생략하면 최종 transfer는 null이다. 단계 요약은 실행 내역이며 금융 작업의 승인 상태는 Spring에서 관리한다.

## 중복, 보관, 오류

같은 내부 호출자, 사용자, 서비스 종류, 세션, 키와 같은 검증 후 입력은 동일 jobId를 반환한다. 동시에 도착해도 한 번만 등록한다. 202 응답의 status가 이미 terminal일 수 있다. 키가 같고 유효 입력이 달라지면 409다. 키 없이 보내면 매번 새 작업이다. 헤더와 본문 키를 함께 보내면 일치해야 하고 공백뿐인 값은 허용하지 않는다. 키 최대 길이는 128자다.

| 응답 | 의미 |
|---|---|
| 401 / 422 | 내부 토큰 불일치 / 입력 오류 |
| 409 | 중복 방지 키 충돌 |
| 429 | 사용자 범위 내 활성 Job 한도(기본 16) |
| 503 | 서비스 미구성·종료 중, 전역 대기열 또는 Job 저장 한도 도달 |
| 200, status=failed | 접수 이후 모델·서비스 오류 또는 Job 제한 시간 초과. error.code 확인 |

기본 Job 제한 시간은 접수부터 120초다. 결과·키는 종료 후 3600초간 함께 유지되고 만료 후 같은 키는 새 작업을 만든다. 대기열 128, 동시 실행 8, 저장 레코드 2048이 기본값이다. 저장 한도 도달 시 보관 중인 키를 조기 삭제하지 않고 새 접수를 거절한다. 이벤트는 Job마다 최근 256개와 1800초 이내, Job이 존재하는 동안만 보관한다. 재시작 시 모든 메모리 상태가 사라진다.

## 계획 조회와 수신 전용 API

- `GET /internal/ai/users/{userId}/sessions/{sessionId}/plans?offset=0&limit=50`은 생성 순서의 `{plans,hasMore}`를 반환한다. limit 1~100, 선택적 status 필터는 ready/running/paused/completed/failed/cancelled/discarded다. 해당 범위에 계획이 없으면 빈 배열이다.
- `GET /internal/ai/plans/{planId}?userId=7&sessionId=room-a`는 소유 범위를 검사한 뒤 제목·목표, 단계별 ID·상태, 생성/현재 Job, 현재 단계, revision 및 과거 revision을 반환한다.
- 계획을 사용하는 Job의 details는 `{planId,planRevision,stepId}`다. 과거 이벤트에는 당시의 revision과 단계 ID가 보존된다. 계획 기본 보관 기간은 마지막 변경부터 86400초이며 최대 512개다. 점유 중인 계획은 만료시키지 않는다.
- `POST /internal/v1/agent/events`는 사용자별 inbox에 event_id를 중복 제거해 수락하고 202 receipt를 반환한다. initial_blocks/chat_message/monthly_report 이벤트 수신 자체로 Job이나 모델 호출을 시작하지 않는다. `GET /internal/v1/agents/{user_id}`로 논리적 에이전트의 상태와 inbox 수를 조회한다.
- `POST /internal/v1/initial-blocks`는 기존대로 입력 검증과 200 수신 확인을 제공한다. 실제 초기 분류·반복지출 분석은 `/internal/v1/classify/initial`에 요청한다. `GET /health`는 토큰 없이 기동 상태를 반환한다.
