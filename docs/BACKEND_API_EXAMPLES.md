# Spring → AI 서버 · HTTP 요청·응답 예시

[채팅·코치룸](#coach) · [거래 분류](#classify) · [작업 조회·취소](#jobs) · [계획·이벤트·기타 API](#other)

내부 API에는 아래 헤더를 보낸다. `POST`에 JSON 본문을 보낼 때는 `Content-Type`도 넣는다. `/health`는 인증 헤더 없이 호출할 수 있다.

```http
X-Internal-Token: <서버 간 공유 토큰>
Content-Type: application/json
```

코치룸·채팅·분류·초기 분류의 호출 순서는 **POST → 202 접수증 → `statusUrl` GET → 완료 시 `result` 읽기**다. `pollAfterSeconds`초(예시에서는 1초) 뒤에 조회하고, `completed`, `failed`, `cancelled`에서 멈춘다. 같은 요청을 재전송할 때는 첫 요청부터 동일한 `Idempotency-Key` 헤더를 쓸 수 있다. 아래 ID는 예시이며 연동 시 받은 값을 사용한다.

<a id="coach"></a>

## 코치룸과 채팅

### 코치룸 입장

```http
POST /internal/ai/coach/room
```

```json
{
  "userId": 7,
  "sessionId": "room-a",
  "blocks": [{"blockId": 1, "name": "생활비", "balance": 58000}, {"blockId": 2, "name": "여행", "balance": 0}],
  "waitingFunds": [{"waitingFundId": 9, "label": "절약분", "amount": 9000}]
}
```

**즉시 응답 · HTTP 202**

```json
{
  "jobId": "5c32a136-80ff-4b4f-b14d-4c84d2fb725f",
  "status": "queued",
  "statusUrl": "/internal/ai/jobs/5c32a136-80ff-4b4f-b14d-4c84d2fb725f?userId=7&sessionId=room-a",
  "pollAfterSeconds": 1
}
```

**상태 URL을 GET한 뒤 · `status: "completed"`일 때의 `result`**

```json
{
  "greeting": "오늘도 반가워!",
  "suggestions": ["블록 잔액 알려줘", "나눌 돈 보여줘", "여행 블록 확인해줘"]
}
```

`blocks`와 `waitingFunds`는 둘 다 필수다. 비어 있으면 `[]`를 보낸다.

### 채팅 · 블록 이동 제안

```http
POST /internal/ai/coach/chat
```

```json
{
  "userId": 7,
  "sessionId": "room-a",
  "text": "생활비에서 여행으로 5만 원 이동을 제안해줘.",
  "blocks": [{"blockId": 1, "name": "생활비", "balance": 58000}, {"blockId": 2, "name": "여행", "balance": 0}]
}
```

**즉시 응답 · HTTP 202**

```json
{
  "jobId": "819d4749-d3d6-42fd-9db6-cf0a93fbc73f",
  "status": "queued",
  "statusUrl": "/internal/ai/jobs/819d4749-d3d6-42fd-9db6-cf0a93fbc73f?userId=7&sessionId=room-a",
  "pollAfterSeconds": 1
}
```

**상태 URL을 GET한 뒤 · `status: "completed"`일 때의 `result`**

```json
{
  "text": "‘생활비’에서 ‘여행’으로 50,000원 이동하는 제안이에요. 변경 내용을 확인해 주세요. 아직 잔액은 변경되지 않았어요.",
  "transfer": {"fromBlockId": 1, "toBlockId": 2, "amount": 50000}
}
```

채팅에서는 `blocks`와 `waitingFunds`를 생략할 수 있다. `result.transfer`에 값이 있으면 확인 카드를 표시한다. 실제 변경은 Spring이 사용자 확인 후 처리한다.

<details>
<summary>같은 채팅 API로 “안녕!”을 보낸 경우</summary>

```http
POST /internal/ai/coach/chat
```

```json
{
  "userId": 7,
  "sessionId": "room-a",
  "text": "안녕!"
}
```

**응답 · HTTP 202**

```json
{
  "jobId": "25173360-18f4-4544-87f3-6155436b222c",
  "status": "queued",
  "statusUrl": "/internal/ai/jobs/25173360-18f4-4544-87f3-6155436b222c?userId=7&sessionId=room-a",
  "pollAfterSeconds": 1
}
```

**완료된 상태 응답에서 채팅에 쓰는 필드**

```json
{
  "status": "completed",
  "message": null,
  "plan": null,
  "result": {"text": "안녕! 오늘은 어떤 이야기를 해볼까?", "transfer": null}
}
```

</details>

<a id="classify"></a>

## 거래 분류

### 일반 거래 분류

```http
POST /internal/v1/classify
```

```json
{
  "userId": 7,
  "transactions": [
    {
      "transactionId": 101, "occurredAt": "2026-10-10T11:30:00+09:00", "amount": 7000, "direction": "OUT",
      "merchantOrPayee": "배달의민족", "accountType": "CARD", "isCanceled": false, "isOwnAccountTransfer": false
    },
    {
      "transactionId": 102, "occurredAt": "2026-10-10T11:30:00+09:00", "amount": 7000, "direction": "OUT",
      "merchantOrPayee": "네이버페이", "accountType": "CARD", "isCanceled": false, "isOwnAccountTransfer": false
    }
  ]
}
```

**즉시 응답 · HTTP 202**

```json
{
  "jobId": "2bc5460c-189e-4a07-86c5-edacdf4d19be",
  "status": "queued",
  "statusUrl": "/internal/ai/jobs/2bc5460c-189e-4a07-86c5-edacdf4d19be?userId=7",
  "pollAfterSeconds": 1
}
```

**상태 URL을 GET한 뒤 · `status: "completed"`일 때의 `result`**

```json
{
  "results": [
    {
      "transactionId": 101, "occurredAt": "2026-10-10T11:30:00+09:00", "categoryCode": "DELIVERY_DINING",
      "classifyStage": 1, "confidence": 0.9, "classifiedBy": "AUTO", "status": "CONFIRMED",
      "excluded": false, "needsQuestion": false, "questionType": null, "questionOptions": [],
      "matchedKeyword": "배달의민족"
    },
    {
      "transactionId": 102, "occurredAt": "2026-10-10T11:30:00+09:00", "categoryCode": null,
      "classifyStage": null, "confidence": 0, "classifiedBy": "AUTO", "status": "NEEDS_REVIEW",
      "excluded": false, "needsQuestion": true, "questionType": "UNKNOWN_ITEM",
      "questionOptions": ["LIVING", "FOOD", "SHOPPING", "ETC", "DUTCH_PAY"], "matchedKeyword": "네이버페이"
    }
  ]
}
```

이 예시에서 Spring은 `transactionId`로 항목을 찾는다. 101번은 자동 분류하고, 102번은 `needsQuestion: true`이므로 `questionType`과 `questionOptions`로 질문을 표시한다.

### 첫 계좌 연동 · 초기 분류와 반복 지출

```http
POST /internal/v1/classify/initial
```

```json
{
  "userId": 7,
  "transactions": [
    {
      "transactionId": 8, "occurredAt": "2026-08-25T09:00:00+09:00", "amount": 600000, "direction": "OUT",
      "merchantOrPayee": "김OO", "accountType": "BANK", "isCanceled": false, "isOwnAccountTransfer": false
    },
    {
      "transactionId": 9, "occurredAt": "2026-09-25T09:00:00+09:00", "amount": 600000, "direction": "OUT",
      "merchantOrPayee": "김OO", "accountType": "BANK", "isCanceled": false, "isOwnAccountTransfer": false
    },
    {
      "transactionId": 10, "occurredAt": "2026-10-25T09:00:00+09:00", "amount": 600000, "direction": "OUT",
      "merchantOrPayee": "김OO", "accountType": "BANK", "isCanceled": false, "isOwnAccountTransfer": false
    }
  ]
}
```

**즉시 응답 · HTTP 202**

```json
{
  "jobId": "ad67eb80-2924-466f-8d80-9039fad5e530",
  "status": "queued",
  "statusUrl": "/internal/ai/jobs/ad67eb80-2924-466f-8d80-9039fad5e530?userId=7",
  "pollAfterSeconds": 1
}
```

<details>
<summary>완료된 result 전체 보기 · 거래 3건과 월세 후보 1건</summary>

```json
{
  "results": [
    {
      "transactionId": 8, "occurredAt": "2026-08-25T09:00:00+09:00", "categoryCode": null,
      "classifyStage": null, "confidence": 0, "classifiedBy": "AUTO", "status": "NEEDS_REVIEW",
      "excluded": false, "needsQuestion": false, "questionType": null, "questionOptions": [],
      "matchedKeyword": null
    },
    {
      "transactionId": 9, "occurredAt": "2026-09-25T09:00:00+09:00", "categoryCode": null,
      "classifyStage": null, "confidence": 0, "classifiedBy": "AUTO", "status": "NEEDS_REVIEW",
      "excluded": false, "needsQuestion": false, "questionType": null, "questionOptions": [],
      "matchedKeyword": null
    },
    {
      "transactionId": 10, "occurredAt": "2026-10-25T09:00:00+09:00", "categoryCode": null,
      "classifyStage": null, "confidence": 0, "classifiedBy": "AUTO", "status": "NEEDS_REVIEW",
      "excluded": false, "needsQuestion": false, "questionType": null, "questionOptions": [],
      "matchedKeyword": null
    }
  ],
  "recurring": [
    {
      "proposalKey": "fixed-1", "type": "FIXED", "name": "월세", "categoryCode": "HOUSING", "balance": 600000,
      "rule": {
        "payDay": 25, "payAmount": 600000,
        "matchCondition": {"payee": "김OO", "amountMode": "RANGE", "minAmount": 540000, "maxAmount": 660000, "dayWindow": 3},
        "alerts": {"shortageBefore3Days": true, "askFillFromOther": true, "paidConfirmed": false}
      },
      "foundFrom": "TRANSACTIONS", "reason": "지난 3개월 매월 25일 전후 김OO님께 60만 원을 보냈어요", "occurrenceCount": 3,
      "transactionIds": [8, 9, 10], "lastPaidAt": "2026-10-25", "nextExpectedDate": "2026-11-25"
    }
  ]
}
```

</details>

일반 분류는 요청당 1~1,000건, 초기 분류는 1~5,000건이다. 반복 지출을 찾을 기간의 거래는 초기 분류 요청 하나에 담는다.

<a id="jobs"></a>

## 작업 조회와 취소

### 채팅 계획 진행 중

GET 요청에는 본문이 없다. `statusUrl`을 그대로 호출한다. `plan.steps`는 순서대로 표시하고 `currentStepId`에 해당하는 단계를 강조한다.

```http
GET /internal/ai/jobs/819d4749-d3d6-42fd-9db6-cf0a93fbc73f?userId=7&sessionId=room-a
```

**응답 · HTTP 200**

```json
{
  "jobId": "819d4749-d3d6-42fd-9db6-cf0a93fbc73f",
  "type": "coach.chat",
  "status": "running",
  "activity": {"code": "waiting_for_model", "message": "모델 응답을 기다리고 있어요."},
  "progress": null,
  "details": {
    "planId": "48316532-cae8-4b65-bbbd-7b99cd298409", "planRevision": 1,
    "stepId": "3a6b561d-ed0e-4c33-8cc8-c81a5f20d4a6"
  },
  "message": "블록을 확인하고 이동을 제안할게요.",
  "plan": {
    "planId": "48316532-cae8-4b65-bbbd-7b99cd298409", "title": "블록 간 이동 제안", "status": "running",
    "currentStepId": "3a6b561d-ed0e-4c33-8cc8-c81a5f20d4a6", "planRevision": 1,
    "createdAt": "2026-12-01T12:15:49.000102+00:00", "updatedAt": "2026-12-01T12:15:49.000102+00:00",
    "steps": [
      {
        "stepId": "3a6b561d-ed0e-4c33-8cc8-c81a5f20d4a6", "title": "블록 조회", "status": "running",
        "summary": null, "startedAt": "2026-12-01T12:15:49.000102+00:00", "endedAt": null
      },
      {
        "stepId": "431dd6cc-932e-46ca-ba96-19da0dd5be03", "title": "이동 제안", "status": "pending",
        "summary": null, "startedAt": null, "endedAt": null
      }
    ]
  },
  "result": null,
  "error": null,
  "createdAt": "2026-12-01T12:15:48.996085+00:00",
  "startedAt": "2026-12-01T12:15:48.996085+00:00",
  "updatedAt": "2026-12-01T12:15:49.000102+00:00",
  "endedAt": null,
  "lastEventSeq": 11
}
```

<details>
<summary>완료된 같은 채팅의 전체 GET 응답</summary>

```http
GET /internal/ai/jobs/819d4749-d3d6-42fd-9db6-cf0a93fbc73f?userId=7&sessionId=room-a
```

**응답 · HTTP 200**

```json
{
  "jobId": "819d4749-d3d6-42fd-9db6-cf0a93fbc73f",
  "type": "coach.chat",
  "status": "completed",
  "activity": null,
  "progress": null,
  "details": {"planId": "48316532-cae8-4b65-bbbd-7b99cd298409", "planRevision": 1, "stepId": null},
  "message": "블록을 확인하고 이동을 제안할게요.",
  "plan": {
    "planId": "48316532-cae8-4b65-bbbd-7b99cd298409", "title": "블록 간 이동 제안", "status": "completed",
    "currentStepId": null, "planRevision": 1, "createdAt": "2026-12-01T12:15:49.000102+00:00",
    "updatedAt": "2026-12-01T12:15:49.006156+00:00",
    "steps": [
      {
        "stepId": "3a6b561d-ed0e-4c33-8cc8-c81a5f20d4a6", "title": "블록 조회", "status": "completed",
        "summary": "블록 정보를 확인했어요.", "startedAt": "2026-12-01T12:15:49.000102+00:00",
        "endedAt": "2026-12-01T12:15:49.003632+00:00"
      },
      {
        "stepId": "431dd6cc-932e-46ca-ba96-19da0dd5be03", "title": "이동 제안", "status": "completed",
        "summary": "확인할 이동 제안 후보를 준비했어요.", "startedAt": "2026-12-01T12:15:49.003632+00:00",
        "endedAt": "2026-12-01T12:15:49.006156+00:00"
      }
    ]
  },
  "result": {
    "text": "‘생활비’에서 ‘여행’으로 50,000원 이동하는 제안이에요. 변경 내용을 확인해 주세요. 아직 잔액은 변경되지 않았어요.",
    "transfer": {"fromBlockId": 1, "toBlockId": 2, "amount": 50000}
  },
  "error": null,
  "createdAt": "2026-12-01T12:15:48.996085+00:00",
  "startedAt": "2026-12-01T12:15:48.996085+00:00",
  "updatedAt": "2026-12-01T12:15:49.006156+00:00",
  "endedAt": "2026-12-01T12:15:49.006156+00:00",
  "lastEventSeq": 34
}
```

</details>

<details>
<summary>GET 작업 이벤트 · 처음 2개 조회</summary>

```http
GET /internal/ai/jobs/819d4749-d3d6-42fd-9db6-cf0a93fbc73f/events?userId=7&sessionId=room-a&after=0&limit=2
```

**응답 · HTTP 200**

```json
{
  "events": [
    {"seq": 1, "at": "2026-12-01T12:15:48.996085+00:00", "type": "status", "data": {"status": "queued"}},
    {"seq": 2, "at": "2026-12-01T12:15:48.996085+00:00", "type": "status", "data": {"status": "running"}}
  ],
  "nextCursor": 2,
  "hasMore": true,
  "historyLost": false
}
```

다음 조회에는 `after=2`를 사용한다. `historyLost: true`이면 상태를 다시 읽고 그 `lastEventSeq`부터 이어간다.

</details>

<details>
<summary>POST 작업 취소 · 계획 생성 전 취소한 예</summary>

```http
POST /internal/ai/jobs/400f7ff0-e7fe-4d5c-bf0b-d86a8912e823/cancel?userId=7&sessionId=room-a
```

**응답 · HTTP 200**

```json
{
  "jobId": "400f7ff0-e7fe-4d5c-bf0b-d86a8912e823",
  "type": "coach.chat",
  "status": "cancelled",
  "activity": null,
  "progress": null,
  "details": null,
  "message": null,
  "plan": null,
  "result": null,
  "error": null,
  "createdAt": "2026-12-01T12:15:49.013725+00:00",
  "startedAt": "2026-12-01T12:15:49.013725+00:00",
  "updatedAt": "2026-12-01T12:15:49.019099+00:00",
  "endedAt": "2026-12-01T12:15:49.019099+00:00",
  "lastEventSeq": 6
}
```

본문 없이 보낸다. 상태·이벤트·취소 모두 접수 때의 `userId`와 `sessionId` 범위를 그대로 사용한다.

</details>

<details>
<summary>실패 응답 예시 · 작업 실패 / 잘못된 소유 범위 / 빈 거래 배열</summary>

```http
GET /internal/ai/jobs/b6f011d3-ecc1-467f-9924-6417e697b6ab?userId=7&sessionId=room-a
```

**HTTP 200 · 작업 상태 응답 중 실패 필드**

```json
{
  "status": "failed",
  "result": null,
  "error": {"code": "MODEL_UNAVAILABLE", "retryable": true}
}
```

```http
GET /internal/ai/jobs/819d4749-d3d6-42fd-9db6-cf0a93fbc73f?userId=8&sessionId=room-a
```

**HTTP 404**

```json
{
  "detail": "Job not found"
}
```

```http
POST /internal/v1/classify
```

```json
{
  "transactions": []
}
```

**HTTP 422**

```json
{
  "detail": [
    {
      "loc": ["body", "transactions"], "type": "too_short",
      "msg": "List should have at least 1 item after validation, not 0"
    }
  ]
}
```

</details>

<a id="other"></a>

## 계획·이벤트·기타 API

<details>
<summary>GET 세션의 계획 목록</summary>

```http
GET /internal/ai/users/7/sessions/room-a/plans?status=completed&offset=0&limit=10
```

**응답 · HTTP 200**

```json
{
  "plans": [
    {
      "planId": "48316532-cae8-4b65-bbbd-7b99cd298409", "title": "블록 간 이동 제안", "status": "completed",
      "currentStepId": null, "planRevision": 1, "createdAt": "2026-12-01T12:15:49.000102+00:00",
      "updatedAt": "2026-12-01T12:15:49.006156+00:00", "userId": 7, "sessionId": "room-a",
      "goal": "블록 간 이동 제안", "createdJobId": "819d4749-d3d6-42fd-9db6-cf0a93fbc73f", "currentJobId": null
    }
  ],
  "hasMore": false
}
```

</details>

<details>
<summary>GET 계획 한 건과 단계 목록</summary>

```http
GET /internal/ai/plans/48316532-cae8-4b65-bbbd-7b99cd298409?userId=7&sessionId=room-a
```

**응답 · HTTP 200**

```json
{
  "planId": "48316532-cae8-4b65-bbbd-7b99cd298409",
  "title": "블록 간 이동 제안",
  "status": "completed",
  "currentStepId": null,
  "planRevision": 1,
  "createdAt": "2026-12-01T12:15:49.000102+00:00",
  "updatedAt": "2026-12-01T12:15:49.006156+00:00",
  "steps": [
    {
      "stepId": "3a6b561d-ed0e-4c33-8cc8-c81a5f20d4a6", "title": "블록 조회", "status": "completed",
      "summary": "블록 정보를 확인했어요.", "startedAt": "2026-12-01T12:15:49.000102+00:00",
      "endedAt": "2026-12-01T12:15:49.003632+00:00"
    },
    {
      "stepId": "431dd6cc-932e-46ca-ba96-19da0dd5be03", "title": "이동 제안", "status": "completed",
      "summary": "확인할 이동 제안 후보를 준비했어요.", "startedAt": "2026-12-01T12:15:49.003632+00:00",
      "endedAt": "2026-12-01T12:15:49.006156+00:00"
    }
  ],
  "userId": 7,
  "sessionId": "room-a",
  "goal": "블록 간 이동 제안",
  "createdJobId": "819d4749-d3d6-42fd-9db6-cf0a93fbc73f",
  "currentJobId": null,
  "revisions": []
}
```

</details>

<details>
<summary>GET 카테고리 목록 · 응답은 배열</summary>

```http
GET /internal/v1/categories
```

**응답 · HTTP 200**

```json
[
  {"code": "FOOD", "name": "식비", "categoryType": "EXPENSE", "displayOrder": 1},
  {"code": "DELIVERY_DINING", "name": "배달/외식", "categoryType": "EXPENSE", "displayOrder": 2},
  {"code": "CAFE", "name": "카페/간식", "categoryType": "EXPENSE", "displayOrder": 3},
  {"code": "TRANSPORT", "name": "교통", "categoryType": "EXPENSE", "displayOrder": 4},
  {"code": "HOUSING", "name": "주거/관리비", "categoryType": "EXPENSE", "displayOrder": 5},
  {"code": "TELECOM", "name": "통신", "categoryType": "EXPENSE", "displayOrder": 6},
  {"code": "LIVING", "name": "생활/생필품", "categoryType": "EXPENSE", "displayOrder": 7},
  {"code": "SHOPPING", "name": "쇼핑/의류", "categoryType": "EXPENSE", "displayOrder": 8},
  {"code": "LEISURE", "name": "문화/여가", "categoryType": "EXPENSE", "displayOrder": 9},
  {"code": "HEALTH", "name": "의료/건강", "categoryType": "EXPENSE", "displayOrder": 10},
  {"code": "SUBSCRIPTION", "name": "구독료", "categoryType": "EXPENSE", "displayOrder": 11},
  {"code": "ETC", "name": "기타", "categoryType": "EXPENSE", "displayOrder": 12},
  {"code": "DUTCH_PAY", "name": "더치페이", "categoryType": "TRANSFER", "displayOrder": 13},
  {"code": "GIFT", "name": "선물/경조사", "categoryType": "TRANSFER", "displayOrder": 14},
  {"code": "LOAN_OUT", "name": "빌려준 돈", "categoryType": "TRANSFER", "displayOrder": 15},
  {"code": "SELF_TRANSFER", "name": "자기 계좌 간 이동", "categoryType": "TRANSFER", "displayOrder": 16}
]
```

</details>

<details>
<summary>POST 에이전트 이벤트 수신</summary>

```http
POST /internal/v1/agent/events
```

```json
{
  "event_id": "evt-81",
  "user_id": 81,
  "event_type": "chat_message",
  "payload": {"text": "안녕!"}
}
```

**응답 · HTTP 202**

```json
{
  "event_id": "evt-81",
  "user_id": 81,
  "agent_id": "d4700e76-e3fd-4313-a048-e8e556fa100f",
  "agent_created": true,
  "duplicate": false,
  "status": "queued",
  "pending_events": 1
}
```

같은 사용자의 같은 `event_id`를 재전송하면 `duplicate`가 `true`다. 이 접수증은 inbox 수신을 뜻한다.

</details>

<details>
<summary>GET 에이전트 상태 · 위 이벤트 수신 후</summary>

```http
GET /internal/v1/agents/81
```

**응답 · HTTP 200**

```json
{
  "user_id": 81,
  "agent_id": "d4700e76-e3fd-4313-a048-e8e556fa100f",
  "created_at": "2026-12-01T12:15:49.033923+00:00",
  "pending_events": 1,
  "status": "idle_stub"
}
```

</details>

<details>
<summary>POST 초기 블록 데이터 수신 확인</summary>

```http
POST /internal/v1/initial-blocks
```

```json
{
  "request_id": "initial-81",
  "user": {"user_id": 81},
  "transactions": [
    {
      "transaction_id": 101, "linked_account_id": 15, "occurred_at": "2026-10-10T11:30:00+09:00",
      "amount": 7000, "direction": "OUT", "merchant_or_payee": "배달의민족"
    }
  ]
}
```

**응답 · HTTP 200**

```json
{
  "status": "received",
  "request_id": "initial-81",
  "user_id": 81,
  "transaction_count": 1
}
```

이 API는 HTTP 200 수신증을 반환한다. 분류 결과와 반복 지출 후보는 `POST /internal/v1/classify/initial`에서 받는다.

</details>

<details>
<summary>GET 서버 상태</summary>

```http
GET /health
```

**응답 · HTTP 200**

```json
{
  "status": "ok",
  "agent_runtime": "in_memory"
}
```

</details>

상태 코드·중복 처리·보관 기간은 [백엔드 API 계약](BACKEND_API.md)에서 확인할 수 있다.
