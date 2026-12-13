# Spring → AI 서버 · HTTP 요청·응답 예시

[나눌 돈 AI 제안](#allocation) · [채팅·코치룸](#coach) · [거래 분류](#classify) · [작업 조회·답변·취소](#jobs) · [계획·이벤트·기타 API](#other)

내부 API에는 아래 헤더를 보낸다. `POST`에 JSON 본문을 보낼 때는 `Content-Type`도 넣는다. `/health`는 인증 헤더 없이 호출할 수 있다.

```http
X-Internal-Token: <서버 간 공유 토큰>
Content-Type: application/json
```

코치룸·채팅·분류·초기 분류·문장 생성·배분 제안의 호출 순서는 **POST → 202 접수증 → `statusUrl` GET → 완료 시 `result` 읽기**다. `pollAfterSeconds`초(예시에서는 1초) 뒤에 조회하고, `completed`, `failed`, `cancelled`에서 멈춘다. 같은 요청을 재전송할 때는 첫 요청부터 동일한 `Idempotency-Key` 헤더를 쓸 수 있다. 아래 ID는 예시이며 연동 시 받은 값을 사용한다.

## 금융 스냅샷과 독립 문장 생성

아래는 실제 계좌·카드 식별자를 제외한 최초 채팅이다. 직전 3개 달력 월 전체를 포함하며 거래가 없는 달도 분모에 넣는다. 새 Job에만 새 금융 자료가 적용된다. 상세한 중첩 DTO·응답·실패 예시는 [Spring 전달본](integration/BACKEND_AI_FINAL_HANDOFF.ko.md)에 있다.

POST /internal/ai/coach/chat

<!-- schema CoachChatRequest -->
```json
{
  "userId":7,"sessionId":"room-a","requestId":"save-1","text":"카페 지출 목표를 2만원으로 제안해 줘.",
  "transactionCoverage":{"from":"2026-09-01","to":"2026-12-12","complete":true},
  "transactions":[{"transactionId":711,"occurredAt":"2026-10-10T11:00:00+09:00","amount":90000,
    "direction":"OUT","categoryId":33,"excluded":false,"isCanceled":false,"isOwnAccountTransfer":false},
    {"transactionId":712,"occurredAt":"2026-12-01T12:00:00+09:00","amount":5000,"direction":"OUT","categoryId":33},
    {"transactionId":713,"occurredAt":"2026-12-03T12:00:00+09:00","amount":5000,"direction":"OUT","categoryId":33},
    {"transactionId":714,"occurredAt":"2026-12-05T12:00:00+09:00","amount":5000,"direction":"OUT","categoryId":33}],
  "categories":[{"categoryId":33,"code":"CAFE","name":"카페/간식","categoryType":"EXPENSE"}],
  "savingGoals":[],
  "savingSuggestions":[{"suggestionId":59,"category":{"categoryId":33,"code":"CAFE","name":"카페/간식"},
    "reason":"REPEATED","reasonLabel":"이번 달 반복 결제","action":"한 번 줄이기",
    "baseAmount":15000,"baseCount":"이번 달 3회","expectedSaving":5000,"status":"PENDING"}]
}
```

2026-12-12에 기존 후보를 선택한 경우의 completed.result 예시다. 기준 지출액은 90,000 ÷ 3이며 후보의 15,000원과 구분한다.

<!-- schema CoachChatResponse -->
```json
{
  "text":"‘카페/간식’ 카테고리 전체의 지출을 2026-12-12부터 2027-01-11까지 20,000원으로 줄여볼까요? 기준 지출액 30,000원 대비 예상 절약액은 10,000원이에요. 아직 목표는 설정되지 않았어요.",
  "transfer":null,
  "savingGoalProposal":{"categoryId":33,"categoryCode":"CAFE","categoryName":"카페/간식",
    "baseAmount":30000,"targetAmount":20000,"expectedSaving":10000,
    "startDate":"2026-12-12","endDate":"2027-01-11","linkedBlockId":null,"suggestionId":59,
    "requiresUserConfirmation":true}
}
```

POST /internal/ai/messages/generate

<!-- schema MessageGenerationRequest -->
```json
{
  "userId":7,"requestId":"context-92","type":"CONTEXT_QUESTION",
  "data":{"transactionId":92,"amount":30000,"occurredAt":"2026-12-01T13:30:00+09:00",
    "questionType":"PERSONAL_TRANSFER","questionOptions":["DUTCH_PAY","GIFT","LOAN_OUT","ETC"]}
}
```

202 접수 후 userId만 포함한 상태 URL을 조회해 읽은 completed.result 예시다.

<!-- schema GeneratedMessage -->
```json
{"title":"초불이의 질문","text":"보낸 금액은 30,000원이야. 어떤 용도로 보낸 돈이야?"}
```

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
  "mood": {"type": "happy", "intensity": 0.7},
  "moodlets": [{"type": "goal_achieved", "description": "저축 목표 달성", "intensity": 0.5}],
  "blocks": [{"blockId": 1, "name": "생활비", "balance": 58000}, {"blockId": 2, "name": "여행", "balance": 0}]
}
```

**즉시 응답 · HTTP 202**

```json
{
  "jobId": "819d4749-d3d6-42fd-9db6-cf0a93fbc73f",
  "messageId": "fcdfca07-8885-4cd4-903c-4f52c765da21",
  "messageSeq": 1,
  "appended": false,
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

채팅에서는 `blocks`, `waitingFunds`, `mood`, `moodlets`를 각각 생략할 수 있다. 감정 데이터는 이번 요청의 말투에만 참고한다. `result.transfer`에 값이 있으면 확인 카드를 표시하고, 실제 변경은 Spring이 사용자 확인 후 처리한다. [Mood 입력 제약과 협의 항목](BACKEND_API.md#채팅의-감정-배경)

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
  "messageId": "4120061c-302d-4f25-bced-af55bffc9117",
  "messageSeq": 1,
  "appended": false,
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

### 실행 중 이동 금액 수정

위 이동 제안 Job이 실행 중일 때 같은 입력창에서 금액을 수정한 예다.

```http
POST /internal/ai/coach/chat
Idempotency-Key: chat-7-change-amount
Content-Type: application/json

{"userId":7,"sessionId":"room-a","text":"5만원 말고 2만원으로 해줘."}
```

```json
{
  "jobId": "819d4749-d3d6-42fd-9db6-cf0a93fbc73f",
  "messageId": "34a45a57-b405-480b-b15d-bb43f6c7ae37",
  "messageSeq": 2,
  "appended": true,
  "status": "running",
  "statusUrl": "/internal/ai/jobs/819d4749-d3d6-42fd-9db6-cf0a93fbc73f?userId=7&sessionId=room-a",
  "pollAfterSeconds": 1
}
```

Spring은 두 번째 사용자 메시지를 표시하고 같은 상태 URL을 계속 폴링한다. 이 시점에는 이동 카드를 만들지 않는다. 최종 `result.transfer`에는 새 금액에 맞춰 준비한 제안만 들어갈 수 있다. 사용자가 “옮기지 마”라고 변경해 작업을 중단하면 금액 변경 전의 후보도 발행하지 않는다.

<a id="allocation"></a>

## 나눌 돈 AI 제안

[전액 배분 요청과 202·GET 응답 예시](integration/WAITING_FUND_ALLOCATION.ko.md)도 참고한다. 아래는 Spring이 별도 상한을 전달해 12만 원 중 5만 원까지만 배분할 수 있는 가상 사례다.

```http
POST /internal/ai/waiting-funds/allocation/propose
X-Internal-Token: <서버 간 공유 토큰>
Content-Type: application/json
```

```json
{
  "userId": 7, "requestId": "allocation-2",
  "waitingFund": {"waitingFundId": 12, "amount": 120000},
  "blocks": [
    {"blockId": 3, "name": "생활비", "type": "SPENDING", "balance": 15000,
     "isDefault": true, "allocationAllowed": true, "maxAllocatableAmount": 50000},
    {"blockId": 4, "name": "여행", "type": "GOAL", "balance": 800000, "allocationAllowed": false}
  ]
}
```

202의 `statusUrl`로 `GET /internal/ai/jobs/{jobId}?userId=7`을 호출한다. 다음은 `type=waiting_fund.allocation`, `status=completed`인 응답의 `result`다.

```json
{
  "waitingFundId": 12,
  "allocations": [{"blockId": 3, "amount": 50000}],
  "allocatedAmount": 50000,
  "remainingAmount": 70000,
  "text": "일상 지출에 쓸 수 있는 여유를 확보하는 걸 추천해요."
}
```

나머지 7만 원은 미배분액으로 표시한다. Spring은 사용자 수정과 미리보기, 승인을 거쳐 최종 배분한다. `failed` 또는 `cancelled`이면 조회를 종료하고 직접 입력값을 유지한다.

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

## 작업 조회, 답변과 취소

### 작업 중 질문에 답변

Spring이 기존 채팅 상태 URL을 폴링할 때 다음 필드가 보이면 사용자의 입력을 받는다. 한 질문이 여러 번 조회되므로 화면의 질문을 `questionId`로 구분한다.

```json
{
  "jobId": "819d4749-d3d6-42fd-9db6-cf0a93fbc73f",
  "status": "waiting_for_user",
  "interaction": {
    "type": "question",
    "questionId": "b2b59a23-682e-42b3-9003-f46bcbffc63c",
    "question": "여행 목표 금액은 얼마인가요?",
    "options": ["50만원", "100만원", "200만원"],
    "allowFreeText": true
  }
}
```

```http
POST /internal/ai/jobs/819d4749-d3d6-42fd-9db6-cf0a93fbc73f/answer?userId=7&sessionId=room-a
X-Internal-Token: <서버 간 공유 토큰>
Content-Type: application/json

{"questionId":"b2b59a23-682e-42b3-9003-f46bcbffc63c","answer":"150만원"}
```

성공하면 HTTP 200 Job 스냅샷에서 같은 `jobId`와 `interaction: null`을 확인할 수 있다. 원래 `statusUrl`을 다시 조회한다. 같은 Job이 새 `questionId`를 보내면 다시 입력을 받는다. 이미 답한 ID를 재전송해 409가 오면 최신 스냅샷을 조회한다. 단순 대화의 확인 질문은 완료 응답의 `result.text`로 표시되며, 그에 대한 후속 메시지는 새 채팅으로 접수한다.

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
