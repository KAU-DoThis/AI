# 나눌 돈 ‘AI 제안’ 연동 가이드

사용자가 **AI 제안**을 누르면 Spring이 선택한 나눌 돈 한 건과 그 사용자의 전체 블록을 보낸다. AI는 블록별 추천 금액과 이유를 돌려준다. **제안만으로 잔액은 바뀌지 않는다.**

## 1. Spring → AI

```http
POST /internal/ai/waiting-funds/allocation/propose
X-Internal-Token: <서버 간 공유 토큰>
Content-Type: application/json
```

```json
{
  "userId": 123,
  "requestId": "allocation-001",
  "waitingFund": { "waitingFundId": 12, "amount": 120000, "label": "추가 입금" },
  "blocks": [
    {
      "blockId": 1, "name": "관리비", "type": "FIXED", "balance": 20000,
      "status": "CAUTION", "dDay": 2, "rule": { "payAmount": 100000 },
      "shortfallAmount": 80000, "allocationAllowed": true
    },
    {
      "blockId": 2, "name": "여행", "type": "GOAL", "balance": 920000,
      "targetAmount": 1000000, "dueDate": "2026-12-31", "allocationAllowed": true
    }
  ]
}
```

- `waitingFund`의 필수 값은 `waitingFundId`와 **현재 남은 금액** `amount`(정수 원)다. `requestId`는 버튼을 누를 때마다 새로 만들고 동일 요청 재전송에만 재사용한다.
- 블록마다 `blockId`, `name`, `type`(`SPENDING`·`GOAL`·`FIXED`), `balance`, `allocationAllowed`가 필수다. Spring이 소유권을 확인하고 배분 가능 여부를 넣는다. 실제 추가 배분 한도가 있을 때만 `maxAllocatableAmount`를 보낸다.
- 예시의 관리비는 납부까지 2일(`dDay`) 남았고, 현재 부족액(`shortfallAmount`)은 8만 원이다. 두 필드는 선택 사항이다.

## 2. 접수 후 결과 조회

POST는 **HTTP 202**로 접수증을 준다.

```json
{
  "jobId": "job-1",
  "status": "queued",
  "statusUrl": "/internal/ai/jobs/job-1?userId=123",
  "pollAfterSeconds": 1
}
```

같은 토큰으로 응답의 `statusUrl`을 그대로 GET한다. `sessionId`는 필요 없다. `queued`·`running`이면 `pollAfterSeconds`초 후 다시 조회한다.

```http
GET /internal/ai/jobs/job-1?userId=123
X-Internal-Token: <서버 간 공유 토큰>
```

**HTTP 200** 응답에서 `status=completed`일 때만 `result`를 읽는다. 아래는 주요 필드만 발췌한 예시다.

```json
{
  "type": "waiting_fund.allocation",
  "status": "completed",
  "result": {
    "waitingFundId": 12,
    "allocations": [
      { "blockId": 1, "amount": 80000 },
      { "blockId": 2, "amount": 40000 }
    ],
    "allocatedAmount": 120000,
    "remainingAmount": 0,
    "text": "고정지출 납부에 부족한 금액을 먼저 보충하는 걸 추천해요."
  },
  "error": null
}
```

## 3. 화면과 확정 처리

- `allocations`로 금액을 채우고 `text`를 추천 이유로 표시한다. `allocatedAmount`는 추천 합계, `remainingAmount`는 미배분액이다. 빈 배열이면 배분을 실행하지 않는다.
- 사용자가 수정한 값까지 반영해 Spring의 `POST /api/v1/blocks/simulate`로 미리 본다. **사용자 승인 후** 최신 잔액·소유권·배분 조건을 다시 확인하고 미리보기의 블록별 `version`을 붙여 `POST /api/v1/waiting-funds/{waitingFundId}/allocations`로 확정한다.
- `failed`·`cancelled`면 조회를 끝낸다. AI 호출 오류나 시간 초과 시에도 직접 입력한 값은 유지하고 수동 배분을 계속 허용한다.
