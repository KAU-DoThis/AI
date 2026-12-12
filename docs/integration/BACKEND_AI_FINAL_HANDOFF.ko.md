# Fintris 백엔드 → AI 서버 연동 명세

2026-12-12 KST · 로컬 AI 서버 구현 기준 · 예시는 모두 가상 데이터

나눌 돈 화면을 연결할 때는 [AI 제안 요청과 응답 예시](WAITING_FUND_ALLOCATION.ko.md)와 아래 8절을 참고한다.

**가장 먼저 Spring의 동기 응답 파싱을 교체한다.** 확인한 [Back_end dev](https://github.com/KAU-DoThis/Back_end/tree/7b61c39c7424da28c7b2677e74cf99bc8f32f199)의 CoachAiClient는 응답 최상위에서 text와 transfer를 한 번에 읽는다. 현재 AI 서버의 채팅 POST는 이미 202 접수증을 준다. 사용자에게 보여 줄 데이터는 폴링이 끝난 뒤 `result`에 있다. 이 문서는 구현된 AI 계약과 Spring에서 연결할 부분을 설명한다. 실제 배포 환경의 연결 여부는 확인하지 않았다.

## 1. 통신과 설정

- Spring은 설정한 내부 AI 서버 주소에만 요청한다. 앱에 내부 URL이나 토큰을 노출하지 않는다. 서버 간 통신을 보호하고 사용자·세션·거래·블록 소유권은 Spring이 먼저 검증한다. 모든 내부 API에 `X-Internal-Token` 헤더로 AI의 `FINTRIS_INTERNAL_TOKEN`과 같은 값을 보낸다. JSON 본문은 UTF-8 `application/json`이다. `GET /health`만 업무 API 중 토큰 없이 조회한다.
- AI는 `FINTRIS_INTERNAL_TOKEN`이 없으면 기동하지 않는다. 채팅·입장·문장 생성·배분 제안은 `LLM_REQUESTS_URL`과 `MODEL_REPLIES_URL`이 필요하다. `LLM_ALIAS` 기본값은 `default`다. 분류의 선택적 `JEFF_REQUESTS_URL`, `JEFF_ALIAS` 기본 `merchant-route`, 웹 도구의 선택적 `SEARCH_REQUESTS_URL`도 확인한다. 이전 직접 모델 호출용 `LLM_PROVIDER` 설정만으로는 동작하지 않는다.
- 큐는 같은 리전의 서로 다른 Standard 요청 큐와 이 인스턴스 전용 공용 결과 큐다. `AWS_REGION` 기본 `ap-northeast-2`, AWS 기본 자격증명 체인과 Worker v1이 필요하다. Spring은 SQS를 직접 사용하지 않는다. 모델 큐가 모두 없으면 분류는 규칙·사전으로 가능하다.
- 단일 프로세스·단일 인스턴스에서 운용한다. 재시작하면 Job·멱등 키·계획·세션 내역이 사라진다. 유휴 대화 요약만 별도 SQLite에 남을 수 있다. `MEMORY_ENABLED` 기본 true, `CHAT_MEMORY_PATH` 기본 `data/agent-memory.sqlite3`, `MEMORY_RECALL_SCOPE` 기본 user, session으로 방별 제한 가능. AI 원장 DB나 백엔드 역호출은 없다.

## 2. 공통 Job 클라이언트

| 메서드와 경로 | Job type | 폴링 범위 | 완료 시 result |
|---|---|---|---|
| POST /internal/ai/coach/room | coach.room | userId + sessionId | greeting, suggestions |
| POST /internal/ai/coach/chat | coach.chat | userId + sessionId | text, transfer, 선택적 savingGoalProposal |
| POST /internal/ai/messages/generate | messages.generate | userId만 | title, text |
| POST /internal/ai/waiting-funds/allocation/propose | waiting_fund.allocation | userId만 | waitingFundId, allocations, allocatedAmount, remainingAmount, text |
| POST /internal/v1/classify | classify | 제공했다면 userId만 | results |
| POST /internal/v1/classify/initial | classify.initial | 제공했다면 userId만 | results, recurring |

### 접수와 폴링

1. 논리 요청마다 고유한 `requestId` 또는 `Idempotency-Key`를 생성한다. 1~128자, 공백만 허용하지 않는다. 둘을 쓰면 일치해야 한다. 재시도용 키와 **최초 본문**을 함께 보관한다. 같은 사용자·세션·서비스 범위에서 같은 키와 검증 후 같은 본문이면 기존 Job과 현재 상태를 받는다. 키가 없을 때 채팅은 매번 새 입력이고 다른 서비스는 매번 새 Job이다.
2. 202의 `Location`과 `statusUrl`은 같다. `Retry-After: 1`과 `pollAfterSeconds=1`을 기준으로 GET한다. 상대 경로와 인코딩된 쿼리를 보존한다. 키 재전송 시 접수 상태가 이미 종료 상태여도 최종 결과는 별도 GET한다. 채팅 외에는 아래 첫 네 필드만 있다.

<!-- schema ChatAccepted -->
```json
{
  "jobId": "job-chat-1",
  "status": "queued",
  "statusUrl": "/internal/ai/jobs/job-chat-1?userId=123&sessionId=room-123",
  "pollAfterSeconds": 1,
  "messageId": "message-1",
  "messageSeq": 1,
  "appended": false
}
```

3. `GET /internal/ai/jobs/{jobId}` 결과에서 `status`로 분기한다. HTTP 200은 조회 성공이다. `jobId`를 기준으로 폴러를 하나만 두고 결과를 한 번만 반영한다. 서버 요청 스레드를 계속 붙잡는 방식은 피한다.

| 상태 | Spring 처리 |
|---|---|
| queued | 실행 또는 질문 재개 슬롯 대기. 폴링 계속 |
| running | activity.code의 working, waiting_for_model과 선택적 message, plan을 표시. 폴링 계속 |
| waiting_for_user | interaction.questionId별 한 번만 질문 표시. 같은 Job을 유지하고 답변 또는 새 입력을 기다림 |
| completed | result를 서비스별 DTO로 변환. 폴링 종료. 행동은 아직 미승인 |
| failed | error.code와 선택적 retryable 확인. result는 null. 폴링 종료 후 서비스별 복구 |
| cancelled | result와 error 모두 null. 폴링 종료. 폐기한 질문이나 제안을 뒤늦게 표시하지 않음 |

채팅 완료 조회의 전체 예시다. DIRECT이면 plan이 null일 수 있다. 시각은 UTC ISO 문자열이며 거래 집계 날짜와 구분한다.

<!-- schema JobSnapshot -->
```json
{
  "jobId": "job-chat-1", "type": "coach.chat", "status": "completed",
  "activity": null, "progress": null, "details": null, "message": null,
  "plan": null, "interaction": null,
  "result": {"text": "안녕! 오늘은 어떤 게 궁금해?", "transfer": null},
  "error": null, "createdAt": "2026-12-12T01:00:00+00:00",
  "startedAt": "2026-12-12T01:00:00+00:00",
  "updatedAt": "2026-12-12T01:00:02+00:00", "endedAt": "2026-12-12T01:00:02+00:00",
  "lastEventSeq": 9, "acceptedInputSeq": 1, "appliedInputSeq": 1
}
```

### 보조 경로와 예외 처리

`statusUrl`에서 쿼리 **앞**에 경로 접미사를 붙인다. 세션 전체 문자열을 잘라내거나 정규화하지 않는다. 범위 쿼리는 최초 POST와 정확히 같아야 한다.

| 호출 | 동작 |
|---|---|
| GET /internal/ai/jobs/{jobId}/events | after 기본 0, limit 기본 50, 범위 1~100. events 각 항목은 seq/at/type/data. hasMore면 nextCursor를 after로 전달. historyLost면 상태를 새로 읽고 lastEventSeq부터 재개 |
| POST /internal/ai/jobs/{jobId}/cancel | 본문 없이 호출. 200으로 현재 상태 반환. 이미 종료했으면 기존 상태 유지. 폴링 중단이나 연결 해제는 취소가 아님 |
| POST /internal/ai/jobs/{jobId}/answer | 아래 질문에만 사용. 200 상태 반환 후 원래 URL 폴링 계속 |
| GET /internal/ai/users/{userId}/sessions/{sessionId}/plans | 계획 목록. offset 기본 0, limit 기본 50, 최대 100, 선택 status. plans와 hasMore 반환 |
| GET /internal/ai/plans/{planId} | userId와 sessionId 쿼리 필수. 현재 계획 및 revisions 조회 |

- 잘못된 토큰 401, 본문이나 키 형식 오류 422, 채팅 본문 2MiB 초과 413이다. 그대로 반복하지 않는다. `detail`은 필드 오류 배열, 문자열 또는 code 객체일 수 있다. 422는 Job 접수가 아니다. 입력을 고친 뒤 제출한다. 같은 키로 이미 접수된 입력을 수정하면 409 `IDEMPOTENCY_CONFLICT`가 되므로 의도적인 변경은 새 키를 쓴다.
- 네트워크 단절·일시적 5xx는 같은 키와 원본으로 제한된 횟수만 재시도하고 간격을 늘린다. 429는 사용자 활성 Job 한도 또는 `CHAT_INPUT_LIMIT`이다. 503은 비활성 서비스·종료 중·용량 초과일 수 있다. 설정 누락이면 설정부터 확인한다. 404는 범위 오류·만료·재시작 가능성이 있어 저장한 요청과 업무 반영 여부를 확인한다.
- 이미 failed인 Job을 같은 키로 재접수하면 기존 실패가 돌아온다. 새 시도가 필요하면 중복 업무 여부를 확인한 뒤 새 키를 쓴다. 재전송과 영구 중복 방지는 별개다. 제안 카드·분류 저장·알림 발행은 Spring의 별도 유일 키와 트랜잭션으로 보호한다.
- 기본 `JOB_TIMEOUT` 120초는 최초 접수부터 대기열까지 포함한다. `MODEL_TIMEOUT` 45초, 분류의 `JEFF_TIMEOUT` 5초, `SLM_TIMEOUT` 10초다. 질문 대기 동안 Job 타이머를 멈추고 `USER_ANSWER_TIMEOUT` 300초를 적용한다. 만료 시 각각 JOB_TIMEOUT 또는 USER_ANSWER_TIMEOUT으로 실패한다.
- 기본 동시 실행 8, 대기열 128, 사용자별 활성 16, 전체 Job 2,048개다. 종료 후 `JOB_TTL` 3,600초 동안 키와 결과를 유지한다. 이벤트는 최근 256개·1,800초 이내이며 Job이 먼저 사라질 수 있다. 계획 기본 보관 86,400초다.

## 3. 방 입장과 채팅

room은 매번 두 배열이 필수다. 결과에는 greeting과 서로 다른 suggestions 3개가 있다. 세션 채팅 기록에는 넣지 않는다.

<!-- schema CoachRoomRequest -->
```json
{"userId":123,"sessionId":"room-123","requestId":"enter-1","blocks":[],"waitingFunds":[]}
```

<!-- schema CoachRoomResponse -->
```json
{"greeting":"어서 와!","suggestions":["블록 확인해 줘","나눌 돈 알려줘","절약 방법 알려줘"]}
```

채팅은 `userId` 양의 정수, `sessionId` 비공백 문자열, `text` 양끝 공백 제거 후 1~8,000자가 필수다. `requestId`와 아래 금융·감정 필드는 선택이다. 채팅 최상위의 미정의 키는 거부한다. Spring이 한 번에 보낸 데이터만 도구에서 사용한다.

<!-- schema CoachChatRequest -->
```json
{
  "userId": 123, "sessionId": "room-123", "requestId": "chat-0001",
  "text": "여행 자금을 모으게 교통비를 한 달 6만원으로 줄이는 목표를 제안해 줘.",
  "blocks": [{"blockId":8,"name":"여행","type":"GOAL","balance":10000,"targetAmount":500000}],
  "waitingFunds": [],
  "transactionCoverage": {"from":"2026-09-01","to":"2026-12-12","complete":true},
  "transactions": [
    {"transactionId":201,"occurredAt":"2026-09-18T10:00:00+09:00","amount":90000,
     "direction":"OUT","merchantOrPayee":"교통카드","accountType":"CARD",
     "category":{"categoryId":92,"code":"TRANSPORT","name":"교통"},
     "status":"CONFIRMED","classifiedBy":"AUTO","contextTag":null,
     "excluded":false,"isCanceled":false,"isOwnAccountTransfer":false},
    {"transactionId":202,"occurredAt":"2026-10-20T23:15:00+09:00","amount":100000,
     "direction":"OUT","merchantOrPayee":"택시","categoryId":92,"contextTag":"야근",
     "dutchPay":{"myShare":72000},"excluded":false,"isCanceled":false,"isOwnAccountTransfer":false},
    {"transactionId":203,"occurredAt":"2026-11-15T11:30:00","amount":90000,
     "direction":"OUT","categoryCode":"TRANSPORT","excluded":false,"isCanceled":false,"isOwnAccountTransfer":false}
  ],
  "categories": [{"categoryId":92,"code":"TRANSPORT","name":"교통","type":"EXPENSE"}],
  "savingGoals": [], "savingSuggestions": [],
  "mood":{"type":"happy","intensity":0.7},
  "moodlets":[{"type":"goal_achieved","description":"목표 달성","intensity":0.4}]
}
```

### 스냅샷 자료형

표에서 필수는 해당 객체를 보낼 때의 필수 키다. 신규 ID는 양의 정수, 원화는 0 이상의 정수이며 모두 Java Long 범위다. 금액에 문자열·소수·boolean을 넣지 않는다. 코드형 문자열은 대문자로 시작하는 영문 대문자·숫자·밑줄 1~64자, 신규 이름·태그·설명은 제어문자 없는 비공백 문자열 1~255자다. 선택 필드에는 별도 기본값이 명시된 boolean을 제외하고 null을 보낼 수 있다.

| 필드 | 필수 | 선택과 의미 |
|---|---|---|
| blocks[] | blockId 양의 정수, name 비공백 문자열, balance 정수 | type·status 비공백 문자열, statusLabel 문자열, capacity·targetAmount 0 이상 정수. 목표 연결은 type=GOAL 필요 |
| waitingFunds[] | waitingFundId 양의 정수, amount 0 이상 정수 | label·description 문자열 |
| transactionCoverage | from, to 각 YYYY-MM-DD, complete boolean | 시작일과 종료일 포함, from ≤ to. KST로 변환한 모든 거래가 범위 안에 있어야 함 |
| transactions[] | transactionId, occurredAt ISO 날짜시각, amount 원화, direction IN 또는 OUT | 아래 거래 표 참고 |
| categories[] | categoryId, code 코드, name, categoryType EXPENSE 또는 TRANSFER | 실제 CategoryResponse의 type도 허용. 두 키가 함께 오면 일치해야 함. displayOrder와 ID는 독립 |
| category 참조 | categoryId, code, name | 거래·목표·후보에서 공통 사용. 참조에는 type 불필요 |
| block, linkedBlock 참조 | blockId, name | 거래의 block, 목표의 linkedBlock에 사용 |
| savingGoals[] | savingGoalId, category 참조, baseAmount·targetAmount·expectedSaving·spent 원화, startDate·endDate 날짜, status 코드 | progressRate 0 이상 유한 숫자, linkedBlock 참조, suggestionId, confirmedSaving 원화. ACTIVE만 중복 검사. 종료일 ≥ 시작일 |
| savingSuggestions[] | suggestionId, category 참조, reason INCREASED/REPEATED/DUPLICATE, reasonLabel·action 문자열, baseAmount·expectedSaving 원화, status PENDING/DISMISSED/GOAL_SET | baseCount는 ‘이번 달 6회’ 같은 문자열 또는 null. PENDING만 기본 추천 대상 |
| mood | type 비공백 문자열 1~64자 | intensity 숫자 0~1. 금융 판단에 사용하지 않음 |
| moodlets[] | type은 mood와 동일 | intensity 동일, description 비공백 문자열 1~256자. 최대 8개. 두 감정 DTO는 알 수 없는 키 거부 |

| 거래의 선택 필드 | 형식과 처리 |
|---|---|
| merchantOrPayee, accountType | 이름 또는 null, CARD/BANK 또는 null. 계좌·카드 식별자 형태의 긴 숫자열을 포함한 이름은 제거한다. linkedAccount에서 계좌 유형을 추측하지 않음 |
| category 또는 categoryId·categoryCode | 중첩 참조 또는 평면 ID·코드. 누락하면 미분류 가능. 코드와 ID는 전달된 대응표로 보완하며 충돌 시 422 |
| status, classifiedBy, contextTag | 앞의 둘은 코드형 문자열. 예를 들어 NEEDS_REVIEW와 AUTO. contextTag는 ‘야근’ 같은 문자열 |
| excluded, isCanceled, isOwnAccountTransfer | 각각 엄격한 boolean, 생략 기본 false. 실제 값을 명시할 것. 취소·자기이체를 임의 추정하지 않음 |
| dutchPay, block | dutchPay 객체는 myShare 원화 필수, 0~원금. block은 위의 참조. 연결 정보가 없으면 생략 |

**전달 범위와 품질**

- 누락·null은 미제공, 빈 배열은 전달된 항목이 0건이라는 뜻이다. 해당 기간의 실제 소비가 0원인지 확정하려면 범위 전체가 complete=true여야 한다. 전체 스냅샷을 채팅 텍스트나 moodlet에 붙이지 않는다. DTO의 불필요한 추가 값은 버린다. 계좌·카드·승인번호, 송금 메모, 원문 적요는 Spring에서 먼저 제거한다.
- 채팅 본문 최대 2,097,152바이트, transactions 3,000건, blocks·waitingFunds·categories 각 128개, savingGoals·savingSuggestions 각 256개다. 거래·카테고리·목표·후보 각각의 중복 ID와 카테고리 코드 중복은 422다. 목표 목록에는 해당 사용자의 진행 중 목표를 빠짐없이 포함한다. 잘린 목록으로 중복 여부를 보장할 수 없다면 savingGoals를 생략한다.
- 권장 범위는 직전 3개 달력 월 전체와 이번 달 조회 시점까지다. 오프셋이 있으면 KST로 바꾸고 없으면 KST로 해석한다. 모든 대상 계좌와 페이지를 포함한 범위에만 complete=true를 쓴다. 최근 N건으로 자르면 false로 표기하거나 완전히 포함한 연속 기간만 정확히 선언한다. 추가 채팅 POST로 페이지를 합칠 수 없다.
- 기간 미제공은 UNKNOWN, 거래 배열 미제공은 NOT_PROVIDED, 겹치지 않으면 OUTSIDE, 일부만 포함하거나 complete=false면 PARTIAL이다. COMPLETE일 때만 전체 합계·건당 평균을 확정한다. 월평균은 달력 월 전체를 포함할 때만 거래가 없는 달까지 분모에 넣어 원 단위 내림한다.
- 지출은 OUT 중 취소·제외·자기이체를 빼고 myShare가 있으면 그 값을 쓴다. 미분류도 총액에 포함하며 특정 목표에는 해당 categoryId만 넣는다. NEEDS_REVIEW도 확정 필터 없이 계산한다. 아직 분류하지 않은 거래가 많으면 카테고리별 수치가 낮아질 수 있다.

### 후속 메시지와 ask_user

동일 사용자와 세션의 queued/running/waiting_for_user Job에 새 키로 chat을 보내면 같은 jobId에 `appended=true`와 새 messageId·messageSeq가 온다. 활성 Job이 없으면 새 스냅샷으로 시작한다. 후속 요청에서는 최초 금융 자료·감정을 교체하지 않는다. 후속 본문도 검증·멱등 비교는 한다. Job당 기본 256회, text 합계 32,000자다. acceptedInputSeq는 접수, appliedInputSeq는 모델에 반영한 마지막 순번이다.

<!-- schema CoachChatRequest -->
```json
{"userId":123,"sessionId":"room-123","requestId":"chat-0002","text":"목표 금액을 5만원으로 바꿔 줘."}
```

`waiting_for_user`에서는 다음과 같은 interaction이 온다. 선택지는 최대 10개, allowFreeText=false이면 정확히 한 옵션을 선택한다. 일반 채팅을 먼저 보내면 질문은 닫히고 새 입력으로 재계획한다.

<!-- schema QuestionInteraction -->
```json
{"type":"question","questionId":"q-7","question":"한 달 목표 지출액은 얼마야?","options":["5만원","6만원"],"allowFreeText":false}
```

`POST /internal/ai/jobs/job-chat-1/answer?userId=123&sessionId=room-123`에는 아래 본문만 보낸다. answer는 공백 제외 1~2,000자다. 이미 닫힌 질문은 409 QUESTION_NOT_PENDING이므로 상태를 다시 읽는다. 허용하지 않은 선택지는 422 ANSWER_NOT_ALLOWED다. 질문 응답은 금융 변경 승인이 아니다.

<!-- schema UserAnswer -->
```json
{"questionId":"q-7","answer":"6만원"}
```

## 4. 금융 행동 처리

`result.text`는 표시용이다. text에 들어 있는 JSON을 파싱하지 않는다. transfer는 항상 객체 또는 null이다. savingGoalProposal은 실제 제안이 있는 경우만 추가된다. 한 번에 한 종류만 유효하다. 성공한 현재 입력의 실행 기록만 후보로 삼고, 상충·마지막 거절·최종 생략·취소에는 이전 후보를 되살리지 않는다.

별도 채팅에서 양쪽 블록이 확인된 이동 제안 결과다.

<!-- schema CoachChatResponse -->
```json
{
  "text":"‘생활비’에서 ‘여행’으로 50,000원 이동하는 제안이에요. 변경 내용을 확인해 주세요. 아직 잔액은 변경되지 않았어요.",
  "transfer":{"fromBlockId":1,"toBlockId":8,"amount":50000}
}
```

위 9~11월 샘플을 12월 12일에 직접 제안한 결과다. (90,000 + 72,000 + 90,000) ÷ 3 = 84,000원이다.

<!-- schema CoachChatResponse -->
```json
{
  "text":"‘교통’ 카테고리 전체의 지출을 2026-12-12부터 2027-01-11까지 60,000원으로 줄여볼까요? 기준 지출액 84,000원 대비 예상 절약액은 24,000원이에요. 아직 목표는 설정되지 않았어요.",
  "transfer": null,
  "savingGoalProposal": {
    "categoryId":92,"categoryCode":"TRANSPORT","categoryName":"교통",
    "baseAmount":84000,"targetAmount":60000,"expectedSaving":24000,
    "startDate":"2026-12-12","endDate":"2027-01-11",
    "linkedBlockId":8,"suggestionId":null,"requiresUserConfirmation":true
  }
}
```

- 이동은 두 블록의 최신 잔액·소유권과 사용자 승인을 검증한 뒤 기존 Spring 이동 절차로 처리한다. 실제 은행 송금은 지원하지 않는다.
- 목표는 EXPENSE에만 제안한다. 동일 ACTIVE가 없어야 한다. linkedBlockId가 있으면 같은 사용자의 GOAL 한 개, suggestionId가 있으면 같은 카테고리의 PENDING 한 개와 일치해야 한다. 직접 제안은 후보가 없어도 된다. 후보 baseAmount는 후보 산출용 수치다. 목표 기준액으로 복사하지 않는다.
- [dev 계산기](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/saving/service/SavingGoalCalculator.java) 기준으로 시작 월 직전 3개 달력 월의 카테고리 합계 ÷ 3 내림을 쓴다. 해당 기간이 끝나지 않았거나 전체 거래가 없으면 제안하지 않는다. 0 ≤ targetAmount < baseAmount, expectedSaving = baseAmount − targetAmount다. 기간 길이로 비례 조정하지 않는다. 미지정 시작일은 KST 오늘, 종료일은 시작일에 한 달을 더해 말일 보정 후 하루 전이다. 종료일은 오늘과 시작일보다 이르면 안 된다. [PR 92](https://github.com/KAU-DoThis/Back_end/pull/92)의 한 달·횟수 기준은 미적용이다.
- 승인 후 Spring의 `POST /api/v1/saving-goals`에 **categoryId, targetAmount와 선택 startDate, endDate, linkedBlockId, suggestionId만** 매핑한다. 표시명·기준액·예상액·확인 플래그는 생성 요청에서 제외한다. 서버가 다시 계산하고 소유권·중복·현재 기준액·후보 상태를 확인한다. 수정이나 기준 변경이 있으면 변경값을 보여 주고 재확인한다. 목표는 교통 전체처럼 카테고리 단위다. 가맹점이나 야근 여부를 조건으로 추적하지 않는다.


## 5. 분류와 최초 계좌 연동

Spring이 CODEF 결과를 저장하고 체크카드 중복을 제거한 뒤 미분류 거래를 사용자별로 묶는다. 일반 동기화는 `POST /internal/v1/classify`에 **최대 100건씩 보내는 것이 현재 연동 계획**이다. AI 입력 한도는 1~1,000건이다. 모델을 순차 호출할 수 있어 처음에는 작은 묶음부터 측정한다. 사용자별 분류 작업은 채팅의 사용자 직렬 실행과 별개다.

- 공통 필수 `transactions` 배열. `userId`는 선택 양의 정수지만 사용자 단위 연동에서는 넣는 것을 권장한다. `requestId`도 선택이다. 채팅용 TransactionContext와 구별한다.
- TransactionIn 필수는 transactionId 정수, occurredAt ISO 날짜시각, amount 정수 원, direction IN/OUT이다. **야간 판정은 입력 시각의 hour를 그대로 쓰므로 KST로 보낸다.** 선택 merchantOrPayee 문자열 최대 255자 또는 null, accountType CARD/BANK 또는 null, merchantType 문자열 최대 100자 또는 null, isCanceled·isOwnAccountTransfer boolean 기본 false다. 계좌번호나 메모는 보내지 않는다. 개인 송금 판정에 BANK가 중요하다.
- 전액 취소는 isCanceled=true로 전달한다. 음수 전표도 소비에서 제외한다. 부분 취소 후 잔액을 다시 분류할 때는 남은 양수 금액과 false를 전달해 중복 차감을 막는다. 전액 취소는 로컬 사전의 기존 카테고리를 유지할 수 있고 Jeff·LLM·질문·초기 반복 탐지를 건너뛴다.

<!-- schema ClassifyRequest -->
```json
{
  "userId":123,"requestId":"batch-7",
  "transactions":[
    {"transactionId":120,"occurredAt":"2026-12-12T13:30:00+09:00","amount":38000,
     "direction":"OUT","merchantOrPayee":"네이버페이","accountType":"CARD",
     "isCanceled":false,"isOwnAccountTransfer":false}
  ]
}
```

`completed.result`의 형태다. categoryCode가 null이면 임의 카테고리를 확정하지 않는다. classifyStage는 1 규칙·사전, 2 퍼지, 4 모델 또는 null이다. confidence는 0~1이고 classifiedBy는 AUTO다. status는 CONFIRMED 또는 NEEDS_REVIEW다. matchedKeyword는 문자열 또는 null이다. 야간 배달은 CONFIRMED여도 질문이 있을 수 있다.

<!-- schema ClassifyResponse -->
```json
{
  "results":[
    {"transactionId":120,"occurredAt":"2026-12-12T13:30:00+09:00","categoryCode":null,
     "classifyStage":null,"confidence":0.0,"classifiedBy":"AUTO","status":"NEEDS_REVIEW",
     "excluded":false,"needsQuestion":true,"questionType":"UNKNOWN_ITEM",
     "questionOptions":["LIVING","FOOD","SHOPPING","ETC","DUTCH_PAY"],"matchedKeyword":"네이버페이"}
  ]
}
```

최초 연동은 `POST /internal/v1/classify/initial`에 1~5,000건을 한 번에 보낸다. 직전 3개월을 일반 100건 단위로 쪼개면 반복지출을 놓친다. 한도를 넘는 경우 임의로 잘라 전체 분석으로 처리하지 말고 별도 합의한다. 다음은 반복 후보가 생기지 않는 최소 예다.

<!-- schema InitialClassifyRequest -->
```json
{
  "userId":123,"requestId":"initial-1",
  "transactions":[{"transactionId":121,"occurredAt":"2026-11-11T12:00:00+09:00","direction":"OUT",
    "amount":24000,"merchantOrPayee":"배달의민족","accountType":"CARD","isCanceled":true,"isOwnAccountTransfer":false}]
}
```

<!-- schema InitialClassifyResponse -->
```json
{
  "results":[{"transactionId":121,"occurredAt":"2026-11-11T12:00:00+09:00","categoryCode":"DELIVERY_DINING",
    "classifyStage":1,"confidence":0.9,"classifiedBy":"AUTO","status":"CONFIRMED",
    "excluded":true,"needsQuestion":false,"questionType":null,"questionOptions":[],"matchedKeyword":"배달의민족"}],
  "recurring":[]
}
```

recurring 각 항목은 proposalKey 문자열, type FIXED, name 문자열, categoryCode 문자열 또는 null, balance 정수, foundFrom TRANSACTIONS, reason 문자열, occurrenceCount 정수, transactionIds 정수 배열, lastPaidAt·nextExpectedDate 날짜, rule 객체다. rule은 payDay 1~31, payAmount 정수, matchCondition 객체(payee 문자열, amountMode EXACT/RANGE, minAmount·maxAmount·dayWindow 정수), alerts 객체(shortageBefore3Days·askFillFromOther boolean)다. linkedAccountId는 Spring에서 매핑한다. 반복 후보에 들어간 거래는 질문만 억제한다. NEEDS_REVIEW가 남아도 needsQuestion=false이면 알림을 만들지 않는다.

### 담당자 질문 여섯 가지

1. **isOwnAccountTransfer=false이면 어떻게 분류하는가?** 본인 이체로 확정하지 않는다. 입금·카드대금·현금 인출·일부 저축성 이체 등 제외 규칙과 간편결제·사전·퍼지 매칭이 우선이다. 미일치 BANK 출금은 1만원 이상이면 PERSONAL_TRANSFER, 미만이면 기본 임계값에서 ETC·질문 없음이다. 미일치 카드 등은 Jeff가 ask인지 sLM인지 고른다. Jeff 미설정이면 sLM부터 시도하고 미판정·모델 오류는 기본 임계값에서 LOW_CONFIDENCE다. true는 SELF_TRANSFER, excluded=true, 질문 없음이다.
2. **야간 선택지는 무엇인가?** LATE_NIGHT_FOOD는 22시 이상 또는 05시 미만의 배달/외식이다. 값과 순서는 `["야근","약속","그냥"]`이다. 카테고리를 유지한 채 contextTag로 처리한다.
3. **선택지 범위는 무엇인가?** UNKNOWN_ITEM은 `LIVING, FOOD, SHOPPING, ETC, DUTCH_PAY`, PERSONAL_TRANSFER는 `DUTCH_PAY, GIFT, LOAN_OUT, ETC`다. LOW_CONFIDENCE 기본은 `FOOD, LIVING, SHOPPING, ETC`다. 낮은 신뢰도의 지출 추정이 있으면 그 코드를 맨 앞에 두고 중복 제거 후 후보 3개와 ETC를 보낸다. SELF_TRANSFER나 자유 입력 버튼을 추가하지 않는다. 아래 시드와 대조해 코드로 실제 ID를 찾는다.
4. **건수·순서가 유지되는가?** completed이면 미분류·취소를 포함한 입력마다 한 건씩 원래 transactionId와 입력 순서로 반환한다. 결과가 실패한 Job에는 부분 저장 가능한 results가 없다. Spring도 저장 전에 건수와 ID를 대조한다.
5. **같은 요청과 422는 어떻게 처리하는가?** 응답을 잃었으면 같은 키와 원본으로 재시도한다. 같은 키의 다른 유효 본문은 409다. 잘못된 DTO는 422이며 새 Job이 생기지 않는다. 데이터를 수정한다. 사용자별 업무 중복은 Spring에서도 막는다.
6. **답변을 AI에 다시 보내는가?** 거래 맥락 답변은 Spring에서만 처리한다. 질문을 저장하고 분류·태그·블록 잔액·반복 규칙을 갱신한다. 이후 새 채팅 스냅샷에 갱신 값을 넣는다. 채팅 진행 중 ask_user만 해당 Job의 /answer로 보낸다.

`GET /internal/v1/categories`는 code, name, categoryType, displayOrder의 배열이다. Spring 시드와 일치한 EXPENSE 12종은 FOOD, DELIVERY_DINING, CAFE, TRANSPORT, HOUSING, TELECOM, LIVING, SHOPPING, LEISURE, HEALTH, SUBSCRIPTION, ETC다. TRANSFER 4종은 DUTCH_PAY, GIFT, LOAN_OUT, SELF_TRANSFER다. 개인 송금에 자기이체 선택지를 추가하려면 소비 제외·기존 블록 차감 복구까지 먼저 합의한다.

## 6. 거래 맥락 질문 한 건 생성

1. Spring이 분류 결과를 거래에 반영하고 needsQuestion 여부, 취소, 저장된 사용자 규칙, 미응답 중복과 알림 제한을 검사한다. 실제 질문이 필요할 때만 `POST /internal/ai/messages/generate`를 호출한다. 최초 연동의 과거 거래 알림 정책은 Spring이 정한다.
2. userId와 type=CONTEXT_QUESTION, data가 필수다. requestId와 mood·moodlets는 선택이고 채팅과 같은 형식이다. sessionId는 보내지 않는다. data의 transactionId는 양의 정수, occurredAt은 ISO 날짜시각, amount는 음수가 아닌 정수 원, questionType·questionOptions는 위 **분류 결과의 순서와 값 그대로** 필수다. merchantOrPayee만 선택이고 최대 255자 또는 null이다. 개인 송금은 생략을 권장한다. 다른 메시지 유형은 422다.

<!-- schema MessageGenerationRequest -->
```json
{
  "userId":123,"requestId":"question-120","type":"CONTEXT_QUESTION",
  "data":{"transactionId":120,"merchantOrPayee":"네이버페이","amount":38000,
    "occurredAt":"2026-12-12T13:30:00+09:00","questionType":"UNKNOWN_ITEM",
    "questionOptions":["LIVING","FOOD","SHOPPING","ETC","DUTCH_PAY"]}
}
```

3. 202 후 userId만 붙은 statusUrl을 조회한다. 채팅 Planner와 ask_user는 실행하지 않는다. 모델은 거래 유형별 질문 목적과 말투만 받아 질문 한 문장을 만든다. 거래 ID·금액·가맹점·상대방·발생 시각·감정 설명은 이 생성 요청의 Worker에 보내지 않는다. AI가 문장 구조와 목적을 검사하고 원화 금액을 붙인다. UNKNOWN_ITEM에서 정확히 일치하는 알려진 결제 브랜드만 표시한다. 다음은 `completed.result` 예시다.

<!-- schema GeneratedMessage -->
```json
{"title":"초불이의 질문","text":"네이버페이 결제 금액은 38,000원이야. 어떤 걸 구매했는지 알려줄래?"}
```

4. 정상 완료 시에도 원래 transactionId, questionType, questionOptions와의 연결은 Spring이 관리한다. 거래 취소·수정과 기존 답변 여부를 다시 확인하고 질문·문장·알림함을 저장한다. 발송 시간·사용자 설정·중복 키를 확인하고 푸시한다. 답변, 더치페이 추가 흐름, 규칙 저장, 만료, 재분류와 블록 차감 조정도 Spring이 수행한다.
5. **템플릿은 Spring이 담당한다.** LLM 비활성 503, MODEL_TIMEOUT, MODEL_SEND_FAILED, INVALID_MODEL_RESULT, Worker 오류나 Job 실패 시 질문이 여전히 필요하면 기존 템플릿으로 같은 질문 한 건을 완성한다. 401·422는 연동 오류도 바로잡는다. 생성 결과를 기다리지 않고 템플릿을 선택했다면 늦게 온 문장으로 중복 발송하지 않는다. 명시적 cancelled는 실패 복구 대상이 아니다. 질문 자체가 취소된 경우 템플릿도 발송하지 않는다.

## 7. 나머지 API와 통합 점검

- `GET /health`는 status와 agent_runtime을 반환한다. 실제 모델 연결 검사는 별도로 한다. `POST /internal/v1/agent/events`는 202 수신 확인 전용이고 `GET /internal/v1/agents/{user_id}`는 그 사용자의 인메모리 Agent 상태다. `POST /internal/v1/initial-blocks`는 200 수신 확인 전용이다. 세 경로 모두 위 Polling Job을 만들지 않는다.
- Spring에서 기존 즉시 응답 DTO를 접수증과 서비스별 결과 DTO로 분리한다. 저장할 키는 사용자·세션, 원본 요청의 업무 키, jobId, 채팅 messageId와 순번, 질문 ID, 제안 처리 상태다. UI에는 Spring이 소유권을 확인한 결과만 제공한다. 앱에 전달할 중계 경로·카드 저장 방식은 미합의다.
- [후보 PR 97](https://github.com/KAU-DoThis/Back_end/pull/97), [질문 PR 96](https://github.com/KAU-DoThis/Back_end/pull/96), [알림 PR 98](https://github.com/KAU-DoThis/Back_end/pull/98)은 확인 시점 개발 계약이다. 병합 시 enum과 DTO를 다시 대조한다. 후보 목록 조회가 저장을 유발할 수 있어 채팅마다 재계산할지는 Spring에서 결정한다. 질문 문구를 조회 시 조합하는 기존 경로에는 생성 문장을 보관하고 재사용할 정책이 필요하다.
- 사전 통합 검증에는 가상 사용자로 202→완료, 같은 키 재시도, 질문 응답, 후속 수정, 취소, 범위 누락, 목표 중복과 템플릿 대체를 포함한다. 실서비스 큐·푸시·원장 쓰기는 이번 로컬 검증 범위 밖이다.

## 8. 나눌 돈 배분 제안

Spring이 인증한 사용자의 나눌 돈 **한 건**과 전체 블록을 `POST /internal/ai/waiting-funds/allocation/propose`로 보낸다. Job type은 `waiting_fund.allocation`이다. 모든 호출에 `X-Internal-Token`이 필요하다. [복사해서 쓸 요청·접수·조회 예시](WAITING_FUND_ALLOCATION.ko.md)

### 요청 필드

ID는 양의 정수, 잔액과 금액은 0 이상인 정수 원이다. 모두 Java long 범위다. 날짜는 KST 기준 `YYYY-MM-DD`다. 선택 필드는 null로 보낼 수 있다. 최상위에는 아래 네 키만 사용한다. 블록과 나눌 돈은 기존 조회 DTO에서 필요한 필드를 추려 보낸다.

| 경로 | 필수 | 값과 출처 |
|---|---|---|
| `userId` | 예 | 인증한 사용자의 ID. `sessionId`는 보내지 않는다. |
| `requestId` | 선택 | 논리 요청별 1~128자, 공백만 사용 불가. 2절의 `Idempotency-Key`와 같은 규칙 |
| `waitingFund` | 예 | [WaitingFundResponse](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/waitingfund/dto/WaitingFundResponse.java)의 `waitingFundId`와 **현재 잔액** `amount` 필수. `originalAmount`는 사용하지 않는다. `label`은 선택 문자열 1~255자 |
| `blocks` | 예 | [BlockResponse](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/block/dto/BlockResponse.java) 기반 배열 0~256개. 중복 ID 금지. 각 블록에 아래 배분 조건을 추가한다. |
| `blocks[].blockId`, `name`, `type`, `balance` | 예 | ID, 이름 1~255자, SPENDING·GOAL·FIXED 중 하나, 현재 잔액 |
| `blocks[].allocationAllowed` | 예 | Spring이 결정한 boolean. 배분 불가 블록은 false로 전달한다. |
| `blocks[].maxAllocatableAmount` | 선택 | 이번에 **추가로** 넣을 수 있는 상한. 0이면 제외, 생략·null이면 별도 상한 없음 |
| `blocks[].status`, `isDefault` | 선택 | SAFE·CAUTION·DANGER 중 하나, 기본 생활비 블록 여부 boolean |
| `blocks[].capacity`, `targetAmount`, `dueDate` | 선택 | 표시 기준 금액, 목표액, 사용 기간 종료일 또는 목표 기한. 금액 두 값은 배분 상한으로 쓰지 않는다. |
| `blocks[].rule` | 선택 | 객체. `monthlyAmount` 월 배분액, `monthlyTarget` 월 확보 목표, `payAmount` 납부액, `payDay` 매월 납부일(정수 1~31) 모두 선택 |
| `blocks[].dDay`, `nextPayDate`, `shortfallAmount` | 선택 | 목표·납부일까지 남은 정수 일수, 다음 납부일, Spring이 계산한 현재 부족액. 일부 납부가 있으면 이를 반영한다. 부족액은 참고값이다. |
| `waitingFund.userId`, `blocks[].userId` | 선택 | 포함할 경우 최상위 사용자와 같아야 한다. 원본 DTO에 소유자가 없으므로 Spring이 반드시 사전에 해당 사용자의 자료만 조회한다. |

이름과 라벨은 앞뒤 공백을 제거하고 제어 문자를 거부한다. 기존 `waitingFund.description`과 `blocks[].statusLabel`은 문자열 또는 null로 받을 수 있으나 모델에 넣지 않는다. 계좌·거래 식별자, 납부 상대방, 원장 메모는 보내지 않는다. 블록 버전은 Spring에서 관리한다.

### 응답과 검증

HTTP 202의 `jobId`, `status`, `statusUrl`, `pollAfterSeconds`를 사용한다. `GET /internal/ai/jobs/{jobId}?userId=123`은 2절의 공통 Job 스냅샷이다. `queued`·`running`이면 계속 조회한다. 채팅 질문·계획은 없다. 취소는 `POST /internal/ai/jobs/{jobId}/cancel?userId=123`이다.

| completed.result 필드 | 값 |
|---|---|
| `waitingFundId` | 요청한 나눌 돈 ID |
| `allocations` | 배열. 각 객체는 `blockId`와 양의 정수 원 `amount`만 포함한다. 같은 ID는 한 번만 나온다. |
| `allocatedAmount` | 서버가 검증한 추천액의 합계 |
| `remainingAmount` | 요청 시점의 `amount - allocatedAmount`. 양수이면 미배분액으로 표시한다. |
| `text` | 추천 이유 또는 빈 결과 안내 문자열 1~160자. 금액은 배열에서만 읽는다. |

잔액이 0이거나 배분 가능한 블록이 없으면 모델 호출 없이 `completed`, 빈 배열, 합계 0, 기존 잔액을 반환한다. 그 외에는 전액 배분을 우선하되 일부만 제안할 수 있다. 서버는 요청에 없는 ID, 금지·중복 블록, 상한·잔액 초과, 정수가 아닌 금액, 음수, 근거 없는 이유를 거부한다. 0원 행은 제외하며 유효한 양수 행이 하나도 없으면 실패한다. 모델이 제공한 합계나 잔액은 허용하지 않는다.

잘못된 요청은 422, 멱등 키 충돌은 409, LLM 미설정은 503이다. 접수 후 `INVALID_MODEL_RESULT`, `MODEL_TIMEOUT`, `MODEL_SEND_FAILED`, Worker 오류 등은 `failed`와 `result=null`로 끝난다. `cancelled`도 결과가 없다. 실패·취소 시 폴링을 멈추고 직접 배분을 유지한다. 기존 키 재전송과 새 제안 요청은 2절을 따른다.

### Spring 미리보기와 확정

1. 선택 중인 나눌 돈과 요청이 일치할 때만 추천 금액을 채운다. 빈 제안은 미리보기·확정 요청으로 넘기지 않는다.
2. 입력값이 달라질 때마다 `POST /api/v1/blocks/simulate`의 `changes[]`에 `fromWaitingFundId=waitingFundId`, `toBlockId=blockId`, `amount`를 매핑한다. `fromBlockId`는 생략한다. 목표 달성 예상일과 고정지출 영향은 Spring의 `items`를 쓴다. `blocked`면 확정을 막고 `requiresConfirm`이면 추가 확인을 받는다.
3. 사용자 승인 후 최신 소유권·잔액·배분 조건·버전을 다시 검사한다. `POST /api/v1/waiting-funds/{waitingFundId}/allocations`의 [AllocationRequest](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/waitingfund/dto/AllocationRequest.java)에 최종 금액과 미리보기 `blocks[].version`을 ID별로 넣는다. 남은 돈은 `leftoverTo=KEEP`이 기본이며 생활비로 보내는 `DEFAULT_BLOCK`은 사용자가 선택할 때만 쓴다. 버전 충돌은 새 미리보기와 재확인으로 처리한다.
