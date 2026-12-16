# Spring 백엔드 연동

내부 API는 모든 접수·조회·답변·취소에 `X-Internal-Token`을 사용한다. 백엔드는 인증한 사용자의 userId와 해당 세션을 전달한다. 서버 토큰은 단일 신뢰 백엔드의 자격증명이다. 사용자 소유권 검증과 잔액 변경 승인은 Spring의 책임이다.

## 서비스 접수

| POST 경로 | 입력 | 완료된 Job의 result |
|---|---|---|
| /internal/ai/coach/room | userId, sessionId, blocks, waitingFunds. 두 배열 필수, 빈 배열 허용 | greeting, 서로 다른 suggestions 3개 |
| /internal/ai/coach/chat | userId, sessionId, **text**, 선택적 금융 스냅샷, mood | text, transfer(객체 또는 null), 제안 시에만 savingGoalProposal |
| /internal/ai/messages/generate | userId, type=CONTEXT_QUESTION, data, 선택적 mood | title, text |
| /internal/ai/waiting-funds/allocation/propose | userId, waitingFund, blocks | waitingFundId, allocations, allocatedAmount, remainingAmount, text |
| /internal/v1/classify | transactions 1~1000건, 선택적 userId | results |
| /internal/v1/classify/initial | transactions 1~5000건, 선택적 userId | results, recurring |

모든 서비스는 선택적 `requestId` 또는 `Idempotency-Key` 헤더를 지원한다. 접수 시 HTTP **202**, `Location`과 `Retry-After: 1`을 반환한다. 아래는 첫 채팅 메시지의 예다. 백엔드는 statusUrl을 그대로 사용한다. messageId, messageSeq, appended는 채팅 전용 필드다.

```json
{
  "jobId": "e2a6d92b-2153-4486-8e1a-51603d61ae37",
  "messageId": "bb569a62-a8d4-48ad-85d9-ccee25bca976",
  "messageSeq": 1,
  "appended": false,
  "status": "queued",
  "statusUrl": "/internal/ai/jobs/e2a6d92b-2153-4486-8e1a-51603d61ae37?userId=7&sessionId=room-a",
  "pollAfterSeconds": 1
}
```

chat에서 blocks/waitingFunds가 누락 또는 null이면 미제공, []면 비어 있음을 확인한 스냅샷이다. room은 두 배열을 매번 제공한다. sessionId를 trim하지 않는다. `transfer`는 이번 실행의 도구 결과에서 만든 `{fromBlockId,toBlockId,amount}`다. 여러 상충하는 제안이나 마지막 시도의 거절은 null로 처리한다. 변경 전 사용자 확인과 현재 잔액·소유권 재검증이 필요하다. [chat 입력](../examples/coach_chat_request.json) · [이동 제안 결과](../examples/chat_transfer_response.example.json)

거래 입력의 transactionId, occurredAt, amount, direction, merchantOrPayee, accountType, merchantType 및 기존 플래그와 분류 결과의 camelCase 필드를 유지한다. 초기 분석의 recurring은 기존 고정지출 블록 후보와 rule을 담는다. `GET /internal/v1/categories`에서 소비 12종과 이체 유형 4종을 조회한다.

## 나눌 돈 AI 제안

[백엔드 팀 전달용 예시](integration/WAITING_FUND_ALLOCATION.ko.md) · [전체 필드와 검증 조건](integration/BACKEND_AI_FINAL_HANDOFF.ko.md#8-나눌-돈-배분-제안)

`POST /internal/ai/waiting-funds/allocation/propose`는 `waiting_fund.allocation` Job을 접수한다. Spring이 선택한 나눌 돈 한 건의 `waitingFundId`·현재 `amount`와 해당 사용자의 전체 블록을 보낸다. 각 블록에 `blockId`, `name`, `type`, `balance`, `allocationAllowed`가 필요하다. 추가 배분 상한만 `maxAllocatableAmount`로 전달한다.

202의 `statusUrl`에는 `userId`만 붙는다. 완료 시 `allocations[]`의 `blockId`·`amount`로 입력값을 채운다. 서버는 추천 합계와 미배분액을 계산한다. 빈 배열은 배분할 대상이나 잔액이 없는 경우다. 결과는 제안이며 시뮬레이션과 사용자 승인 후 확정은 Spring이 담당한다. 실패·취소 시 수동 배분을 유지한다.

## 거래와 절약 목표, 질문 문장

[연동 명세](integration/BACKEND_AI_FINAL_HANDOFF.ko.md)에 전체 필드 표와 검증된 예시가 있다. 채팅은 blocks, waitingFunds 외에 transactions, transactionCoverage, categories, savingGoals, savingSuggestions를 받는다. 누락·null과 빈 배열을 구별한다. 본문 2MiB 초과는 413, 거래 3,000건 초과·중복 ID·범위 밖 거래는 422다. transactionCoverage의 from과 to는 KST 양끝 포함 날짜이며 complete는 전체 기간 제공 여부다.

절약 목표 제안은 `savingGoalProposal: {"categoryId": 12}`만 추가한다. 최초 요청의 categories에서 EXPENSE 유형과 ID를 확인하고 savingGoals에서 ACTIVE 중복을 검사한다. 전체 거래는 필요 없다. Spring이 목표 금액·횟수·기간과 카드 문장을 계산하고 승인과 등록을 담당한다. 기존 목표의 지난달 지출과 실적, 진행률은 전달받은 값을 보존한다. [신규 스냅샷과 현재 Spring 전송 범위](integration/COACH_CHAT_INTEGRATION.ko.md)

전액 취소는 excluded=true로 결과를 유지하고 모델과 질문을 생략한다. Spring이 중복·규칙 검사를 마친 거래에만 문장 생성 Job을 접수한다. data에는 transactionId, occurredAt, amount, questionType, questionOptions와 선택적 merchantOrPayee를 넣는다. userId 단독 범위로 폴링한다. 생성 실패 시 Spring 템플릿을 쓰고 취소 시 자동 발송하지 않는다. 거래 질문의 답변은 Spring이 받는다.

## 진행 중 채팅에 메시지 보내기

Spring은 최초 요청과 후속 메시지를 모두 같은 `POST /internal/ai/coach/chat`으로 보낸다. 새 메시지마다 고유한 `requestId` 또는 `Idempotency-Key`를 만들고 재시도에만 같은 키를 사용한다.

| 같은 사용자·세션의 채팅 상태 | 새 메시지의 202 접수증 |
|---|---|
| 활성 채팅 없음 또는 앞선 Job 종료 | 새 `jobId`, `messageSeq: 1`, `appended: false` |
| queued 또는 running | 기존 `jobId`와 상태 URL, 다음 순번, `appended: true` |
| waiting_for_user | 기존 Job에 추가하고 질문을 닫은 뒤 재개한다. 슬롯에 따라 응답 상태는 queued 또는 running이다. |

**한 Job이 여러 사용자 메시지와 최종 답변 하나를 처리한다.** 202는 메시지 접수 확인이다. UI는 `messageId`로 사용자 메시지를 식별하고, 같은 Job의 모든 접수증에 대해 폴링 하나를 유지한다. 이미 받은 메시지를 재전송하면 Job이 완료된 뒤에도 보관 기간 안에서는 최초의 ID·순번·appended 값과 **현재** Job 상태를 받는다. `messageSeq`는 그 Job에서 1부터 시작하는 서버 접수 순서다. Job 상태의 `acceptedInputSeq`는 마지막 접수 순번이고 `appliedInputSeq`는 에이전트가 모델 입력으로 구성한 마지막 순번이다. 이벤트 커서 `lastEventSeq`는 별도로 관리한다.

후속 요청은 `userId`, `sessionId`, `text`와 재전송용 키만 보내면 된다. 금융 스냅샷 전체와 `mood`는 최초 요청 값을 Job 전체에서 사용한다. 후속 요청에 이 필드를 보내면 DTO 검증과 멱등성 비교에는 포함되며, 생략·null·빈 배열도 기존 실행 컨텍스트를 덮어쓰지 않는다. 새 입력 뒤에는 최신 조건으로 다시 만든 이동 또는 절약 목표 제안 한 건만 결과에 포함될 수 있다.

“그만해” 같은 일반 입력은 다음 안전한 실행 지점에서 해석한다. 중단 확인을 답하면 Job은 `completed`이고 이전 계획은 `discarded`가 된다. 화면의 즉시 취소 버튼은 기존 `/jobs/{jobId}/cancel`을 사용해 `cancelled` 상태를 받는다. 계획 변경 시에는 같은 planId의 `planRevision`과 단계 목록을 함께 갱신한다.

## 초불이 기분과 블록 상태

`POST /internal/ai/coach/chat` 요청 예시다.

```json
{
  "userId": 7, "sessionId": "room-a", "text": "생활비 블록을 살펴봐 줘.",
  "mood": {"type": "worried"},
  "blocks": [{"blockId": 1, "name": "생활비", "balance": 30000,
              "status": "CAUTION", "statusLabel": "주의", "statusSubLabel": "소비 속도가 빨라요"}]
}
```

mood.type은 happy, neutral, worried, sad, angry 중 하나다. mood 생략 또는 null은 neutral이며 미지원 값과 정의되지 않은 키는 422다. Spring이 정한 초불이 기분을 말투에만 사용한다. 블록 상태 SAFE·CAUTION·DANGER와 두 문자열 라벨은 상담용 데이터다. statusSubLabel은 null일 수 있다.

## 상태, 이벤트, 취소

| 메서드·경로 | 동작 |
|---|---|
| GET /internal/ai/jobs/{jobId} | 저장된 최신 스냅샷 |
| GET /internal/ai/jobs/{jobId}/events?after=0&limit=50 | seq가 after보다 큰 이벤트를 오래된 순으로 반환 |
| POST /internal/ai/jobs/{jobId}/answer | 현재 질문에 답변 한 건을 접수하고 같은 Job의 스냅샷 반환 |
| POST /internal/ai/jobs/{jobId}/cancel | 대기 작업을 제거하거나 실행 중 핸들러에 취소를 전달한 뒤 스냅샷 반환 |

네 API 모두 **접수 때의 소유 범위와 정확히 같은** userId·sessionId 쿼리를 사용한다. 예를 들어 chat 이벤트 URL은 `/internal/ai/jobs/{jobId}/events?userId=7&sessionId=room-a&after=0`이다. 분류에 userId가 없었다면 쿼리도 생략한다. 범위 불일치·부재·만료는 404다. 취소는 반복 호출할 수 있으며 이미 종료된 Job은 기존 상태를 반환한다. 연결 종료와 폴링 중단은 취소 신호가 아니다.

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
  "interaction": null,
  "result": null,
  "error": null,
  "createdAt": "2026-11-25T01:00:00+00:00",
  "startedAt": "2026-11-25T01:00:00.002000+00:00",
  "updatedAt": "2026-11-25T01:00:00.003000+00:00",
  "endedAt": null,
  "lastEventSeq": 5
}
```

`queued`, `running`, `waiting_for_user`는 진행 상태다. 답변 접수 후 슬롯 차례를 기다리는 Job도 `queued`가 될 수 있다. `completed`, `failed`, `cancelled`에서 폴링을 끝낸다. 종료 시 activity는 null이다. completed의 result에는 서비스 결과가, failed의 error에는 안전한 code와 경우에 따라 retryable이 들어간다. cancelled는 result와 error가 null이다. 활동 코드 waiting_for_model은 모델 응답을 기다린다는 뜻이다.

이벤트 응답은 `{events:[{seq,at,type,data}],nextCursor,hasMore,historyLost}`다. 첫 조회는 after=0, limit은 1~100이다. nextCursor는 **실제 반환한 마지막 seq**이며 빈 페이지에서는 요청의 after를 유지한다. hasMore면 바로 다음 페이지를 읽는다. historyLost가 true면 스냅샷을 다시 읽고 해당 lastEventSeq부터 이어갈 수 있다. 이벤트에는 모델 원문, 금융 스냅샷, 도구 인자·원본 결과가 포함되지 않는다.

## 작업 중 사용자 답변

채팅 Job의 `status`가 `waiting_for_user`이면 `interaction`에 `type: "question"`, `questionId`, `question`, `options`, `allowFreeText`가 들어간다. Spring은 같은 `questionId`를 폴링할 때 질문을 한 번만 표시한다. 입력 대기가 끝나면 `interaction`은 null이 된다. 계획과 현재 단계는 대기 동안에도 같은 ID를 유지한다.

| 입력 | 계약 |
|---|---|
| 도구가 만드는 질문 | `question`은 필수(1~512자). `options`는 기본 빈 배열, 최대 10개, 각 1~256자, 중복 불가. `allowFreeText`의 기본값은 true다. false이면 선택지가 한 개 이상 있어야 한다. |
| 답변 본문 | `{"questionId":"조회한 ID","answer":"사용자 답변"}`. 답변은 앞뒤 공백을 제거한 후 1~2,000자다. `allowFreeText: false`이면 표시한 선택지 중 하나를 그대로 보낸다. |
| 답변 접수 | 기존 상태 URL의 경로 끝에 `/answer`를 붙이고 소유 범위 쿼리를 유지해 POST한다. HTTP 200으로 같은 Job의 스냅샷을 반환한다. 동일한 `statusUrl`을 계속 조회하면 재개 결과 또는 다음 질문을 받는다. |
| 같은 세션의 일반 채팅 | 사용자가 작업 방향을 바꾸거나 정보를 더 주면 평소처럼 `/coach/chat`에 보낸다. 기존 질문은 닫히고 `interaction`은 null이 된다. 새 메시지는 사용자 역할로 전달되며, 새 계획이 다른 질문을 낼 수도 있다. 닫힌 질문의 답변 제출은 409다. |
| 같은 사용자의 다른 세션 채팅 | 새 채팅을 접수하면 질문 대기 Job은 `cancelled`로 종료된다. 다른 세션의 채팅이 이미 큐에서 기다리는 중에 질문 대기에 진입해도 동일하다. 방 입장, 접수 거부, 기존 멱등 키의 재전송은 질문을 취소하지 않는다. |
| 충돌·검증 실패 | 이미 답했거나 만료·취소·종료된 Job, 현재와 다른 질문 ID는 409 `QUESTION_NOT_PENDING`이다. 응답을 받지 못한 뒤 재전송하여 409이면 상태 URL에서 최신 상태를 확인한다. 선택지 밖 답변은 422 `ANSWER_NOT_ALLOWED`, 빈 값이나 잘못된 본문은 422다. 검증 실패 후 기한 내에 다시 제출할 수 있다. |

질문마다 `USER_ANSWER_TIMEOUT`(기본 300초)을 적용한다. 기한이 지나면 Job은 `failed`, `error.code`는 `USER_ANSWER_TIMEOUT`이 된다. 질문 대기 중에도 같은 `/cancel`을 이용할 수 있다. 대기 후의 잔액·블록 조회는 최초 채팅 요청의 스냅샷 기준이고, 사용자 답변은 이체 승인으로 취급하지 않는다. [질문 조회와 답변 HTTP 예시](BACKEND_API_EXAMPLES.md#작업-중-질문에-답변)

## 채팅 진행 화면

Spring은 `POST /internal/ai/coach/chat`에 `userId`, `sessionId`, `text`와 이번 요청의 `blocks`, `waitingFunds`를 보내고, 접수증의 `statusUrl`을 폴링한다.

| 필드 | 화면에서 사용할 값 |
|---|---|
| `message` | 현재 단계·조회·재계획·답변 작성에 맞춰 갱신되는 안내 문구. 완료 시 null이다. 최종 답변은 `result.text`에 있다. |
| `plan` | 계획 제목과 전체 단계의 최신 공개 상태. `steps` 순서대로 표시하고 `currentStepId`에 해당하는 단계를 강조한다. |
| `plan.title`, `plan.steps[].title` | 기본값은 모델이 쓴 제목이다. 일반 텍스트로 표시한다. 단계 식별에는 `stepId`를 사용한다. |
| `plan.steps[].summary` | 단계가 끝났을 때 서버가 기록한 공개 요약. `startedAt`과 `endedAt`은 서버 시각이며, 해당 전이 전에는 null이다. |

처음 모델 응답을 기다릴 때는 `status: "running"`, `message: null`, `plan: null`이다. 예를 들어 “오늘 너무 힘들었어”에 바로 답하면 **완료 조회**의 주요 필드는 다음과 같다.

```json
{"status":"completed","message":null,"plan":null,"result":{"text":"오늘 어떤 일이 있었어? 이야기해도 괜찮아.","transfer":null},"error":null}
```

“생활비 블록을 확인하고 잔액이 충분하면 여행 블록에 5만 원을 옮겨줘”에 두 단계가 생성된 예다. 아래는 **첫 단계 실행 중** 상태 응답에서 진행 화면에 필요한 필드를 발췌한 것이다. 예시의 식별자는 가독성을 위해 줄였다.

```json
{
  "status": "running",
  "message": "블록 상태를 살펴보고 있어요.",
  "plan": {
    "planId": "p1", "title": "블록 잔액 확인 및 이동 제안", "status": "running",
    "planRevision": 1, "currentStepId": "s1",
    "createdAt": "2026-12-01T01:00:01+00:00", "updatedAt": "2026-12-01T01:00:01+00:00",
    "steps": [
      {"stepId":"s1","title":"블록 상태 살펴보기","status":"running","summary":null,"startedAt":"2026-12-01T01:00:01+00:00","endedAt":null},
      {"stepId":"s2","title":"블록 이동 제안하기","status":"pending","summary":null,"startedAt":null,"endedAt":null}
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

이동 제안 카드는 `result.transfer`에 값이 있을 때 표시한다. 앞 단계에서 제안 후보를 준비했더라도, 뒤 단계에서 조건을 검토해 제안을 생략하면 최종 transfer는 null이다. 단계 요약은 실행 내역이며 금융 작업의 승인 상태는 Spring에서 관리한다.

## 중복, 보관, 오류

같은 사용자·서비스·세션·키로 같은 검증 후 입력을 보내면 동일 jobId를 반환한다. 동시에 도착해도 한 번만 등록한다. 202 응답의 status가 이미 terminal일 수 있다. 같은 키로 다른 유효 입력을 보내면 409 `IDEMPOTENCY_CONFLICT`다. 키 없는 채팅은 매번 새 메시지로 접수한다. 다른 서비스는 키 없이 보내면 매번 새 Job을 만든다. 헤더와 본문 키를 함께 보내면 일치해야 하고 공백뿐인 값은 허용하지 않는다. 키 최대 길이는 128자다.

| 응답 | 의미 |
|---|---|
| 401 / 422 | 내부 토큰 불일치 / 입력 오류 |
| 409 | 중복 방지 키 충돌 또는 제출한 질문이 더 이상 답변 대기 중이 아님 |
| 429 | 사용자 범위 내 활성 Job 한도(기본 16) 또는 채팅의 `CHAT_INPUT_LIMIT`. 기본 한도는 최초 입력 포함 256건, 누적 본문 32,000자이며 한 건당 최대 8,000자다. 한도를 넘는 메시지는 접수되지 않는다. |
| 503 | 서비스 미구성·종료 중, 전역 대기열 또는 Job 저장 한도 도달 |
| 200, status=failed | 접수 이후 모델·서비스 오류 또는 Job 제한 시간 초과. error.code 확인 |

기본 Job 제한 시간은 최초 접수부터 누적 120초다. 질문 대기 동안만 멈추며, 답변 제출이나 일반 메시지로 질문을 닫는 즉시 재개 슬롯 대기와 실행 시간을 차감한다. 다른 세션의 뒤이은 Job은 자기 접수 시점부터 기한을 사용한다. 결과·입력·멱등 키는 종료 후 기본 3600초간 함께 유지한다. 만료되면 같은 키도 신규 접수 규칙을 따른다.

슬롯이 없는 새 Job의 대기열 접수 한도는 기본 128, 동시 실행은 8, 저장 레코드는 2048이다. 이미 접수한 Job의 답변은 대기열이 차 있어도 받아 재개 순서에 넣는다. 질문을 기다리는 Job도 사용자별 활성 한도와 저장 용량에 포함된다. 이벤트는 Job마다 최근 256개와 1800초 이내, Job이 존재하는 동안만 보관한다. 재시작 시 대기 중 질문을 포함한 모든 메모리 상태가 사라진다.

## 계획 조회와 수신 전용 API

- `GET /internal/ai/users/{userId}/sessions/{sessionId}/plans?offset=0&limit=50`은 생성 순서의 `{plans,hasMore}`를 반환한다. limit 1~100, 선택적 status 필터는 ready/running/paused/completed/failed/cancelled/discarded다. 해당 범위에 계획이 없으면 빈 배열이다.
- `GET /internal/ai/plans/{planId}?userId=7&sessionId=room-a`는 소유 범위를 검사한 뒤 제목·목표, 단계별 ID·상태, 생성/현재 Job, 현재 단계, revision 및 과거 revision을 반환한다.
- 계획을 사용하는 Job의 details는 `{planId,planRevision,stepId}`다. 과거 이벤트에는 당시의 revision과 단계 ID가 보존된다. 계획 기본 보관 기간은 마지막 변경부터 86400초이며 최대 512개다. 점유 중인 계획은 만료시키지 않는다.
- `POST /internal/v1/agent/events`는 사용자별 inbox에 event_id를 중복 제거해 수락하고 202 receipt를 반환한다. initial_blocks/chat_message/monthly_report 이벤트 수신 자체로 Job이나 모델 호출을 시작하지 않는다. `GET /internal/v1/agents/{user_id}`로 논리적 에이전트의 상태와 inbox 수를 조회한다.
- `POST /internal/v1/initial-blocks`는 기존대로 입력 검증과 200 수신 확인을 제공한다. 실제 초기 분류·반복지출 분석은 `/internal/v1/classify/initial`에 요청한다. `GET /health`는 토큰 없이 기동 상태를 반환한다.
