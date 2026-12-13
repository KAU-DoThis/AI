# 초불이 채팅 연동 가이드

2026-12-13 KST · [전체 API 명세](BACKEND_AI_FINAL_HANDOFF.ko.md) · [앱 표시 가이드](FRONTEND_AI_ACTIONS.ko.md) · [채팅 요청 파일](../../examples/coach_chat_request.json)

**Spring에서 먼저 연결할 항목은 최초 채팅 요청의 `categories`와 `savingGoals`다.** 두 목록이 있어야 AI가 절약할 지출 카테고리를 검증할 수 있다. 진행 중인 목표가 없음을 확인한 경우에만 `savingGoals: []`를 보낸다. 지난달 거래 전체를 보내지 않아도 제안할 수 있다.

## 1. 현재 백엔드와 적용할 계약

백엔드 원격 소스를 읽어 확인했다. 아래 커밋은 배포 여부를 나타내지 않는다.

| 확인한 소스 | 현재 구현 | 연동 작업 |
|---|---|---|
| dev [요청](https://github.com/KAU-DoThis/Back_end/blob/6f4b17cdf061bc8a4c23af0e9b915c08080ee271/src/main/java/com/dothis/fintris/coach/client/CoachAiRequest.java) · [채팅 서비스](https://github.com/KAU-DoThis/Back_end/blob/6f4b17cdf061bc8a4c23af0e9b915c08080ee271/src/main/java/com/dothis/fintris/coach/service/CoachChatService.java) | userId, sessionId, requestId, text, blocks, waitingFunds. room은 Spring 고정 문구를 사용한다. | mood, categories, savingGoals를 연결한다. 거래 분석에는 transactions와 transactionCoverage가 필요하다. savingSuggestions도 미전송이다. |
| dev [블록](https://github.com/KAU-DoThis/Back_end/blob/6f4b17cdf061bc8a4c23af0e9b915c08080ee271/src/main/java/com/dothis/fintris/block/dto/BlockResponse.java) · [상태 코드](https://github.com/KAU-DoThis/Back_end/blob/6f4b17cdf061bc8a4c23af0e9b915c08080ee271/src/main/java/com/dothis/fintris/block/entity/BlockStatus.java) | status는 SAFE·CAUTION·DANGER, statusLabel과 statusSubLabel은 문자열이다. 짧은 이유가 없으면 null이다. | 기존 블록 배열을 유지한다. 블록 안의 카테고리 참조만으로 지출 유형을 추정하지 않는다. |
| feat/초불이-기분 [요청](https://github.com/KAU-DoThis/Back_end/blob/de892d0d0b85c42a043f558b5c4b2646236c9348/src/main/java/com/dothis/fintris/coach/client/CoachAiRequest.java) · [기분](https://github.com/KAU-DoThis/Back_end/blob/de892d0d0b85c42a043f558b5c4b2646236c9348/src/main/java/com/dothis/fintris/coach/entity/Mood.java) · [진행 상태](https://github.com/KAU-DoThis/Back_end/blob/de892d0d0b85c42a043f558b5c4b2646236c9348/src/main/java/com/dothis/fintris/coach/client/CoachAiJob.java) | 소문자 type 네 가지와 진행 상태 중계가 있다. 확인한 dev에는 미병합이다. | 담당자가 추가로 전달한 angry를 포함해 다섯 값으로 맞춘다. 병합할 때 dev의 절약 제안 처리도 유지한다. |
| dev [응답](https://github.com/KAU-DoThis/Back_end/blob/6f4b17cdf061bc8a4c23af0e9b915c08080ee271/src/main/java/com/dothis/fintris/coach/client/CoachAiResponse.java) · [카드 계산](https://github.com/KAU-DoThis/Back_end/blob/6f4b17cdf061bc8a4c23af0e9b915c08080ee271/src/main/java/com/dothis/fintris/saving/service/SavingGoalProposalService.java) | feat/coach-saving-goal-card의 90c31ca가 #111로 병합됐다. savingGoalProposal에 categoryId, categoryCode, targetAmount를 읽는 자리가 있다. 지난달 결제 2회 이상이면 횟수 목표를 계산하고, 1회 이하면 AI 금액이 없을 때 NO_EXPECTED_SAVING을 반환한다. | AI는 categoryId만 반환한다. 미전송 키를 허용하는지 실제 역직렬화로 확인하고, 적은 횟수에서 금액 목표를 계산할지 제안을 생략할지 Spring에서 결정한다. |
| dev [목표 조회](https://github.com/KAU-DoThis/Back_end/blob/6f4b17cdf061bc8a4c23af0e9b915c08080ee271/src/main/java/com/dothis/fintris/saving/dto/SavingGoalResponse.java) · [카드](https://github.com/KAU-DoThis/Back_end/blob/6f4b17cdf061bc8a4c23af0e9b915c08080ee271/src/main/java/com/dothis/fintris/coach/dto/SavingGoalProposalCard.java) | 조회는 중첩 category, baseAmount, baseCount, spent를 사용한다. 카드는 lastMonthAmount, lastMonthCount를 사용한다. 횟수 목표와 절약 후보 브랜치 변경도 dev에 포함됐다. | 최초 채팅의 목표 목록 형태와 daysLeft는 아직 Spring 요청 DTO에 없다. 2절은 전달받은 예시와 AI 구현 기준이다. |

## 2. 최초 요청

`POST /internal/ai/coach/chat`에 `X-Internal-Token`과 `Content-Type: application/json`을 사용한다. 아래는 선택 필드까지 포함한 가상 데이터다. 카페에는 진행 중인 목표가 있고 배달/외식에는 없다.

<!-- schema CoachChatRequest -->
```json
{
  "userId": 123,
  "sessionId": "room-123",
  "requestId": "chat-0001",
  "text": "배달과 외식을 한 달에 4번으로 줄이고 싶어. 목표를 제안해 줘.",
  "mood": {"type": "worried"},
  "blocks": [
    {"blockId": 1, "name": "생활비", "type": "SPENDING", "balance": 90000,
     "capacity": 300000, "status": "CAUTION", "statusLabel": "주의", "statusSubLabel": "소비 속도가 빨라요"},
    {"blockId": 8, "name": "여행", "type": "GOAL", "balance": 10000,
     "targetAmount": 500000, "status": "SAFE", "statusLabel": "안전", "statusSubLabel": null}
  ],
  "waitingFunds": [{"waitingFundId": 7, "amount": 30000, "label": "급여"}],
  "transactionCoverage": {"from": "2026-12-01", "to": "2026-12-13", "complete": true},
  "transactions": [
    {"transactionId": 201, "occurredAt": "2026-12-03T12:00:00+09:00", "direction": "OUT",
     "amount": 24000, "categoryId": 12, "dutchPay": {"myShare": 12000},
     "isCanceled": false, "excluded": false, "isOwnAccountTransfer": false},
    {"transactionId": 202, "occurredAt": "2026-12-06T09:00:00+09:00", "direction": "OUT",
     "amount": 4500, "categoryId": 33, "isCanceled": false, "excluded": false, "isOwnAccountTransfer": false}
  ],
  "categories": [
    {"categoryId": 12, "code": "DELIVERY_DINING", "name": "배달/외식", "type": "EXPENSE"},
    {"categoryId": 33, "code": "CAFE", "name": "카페/간식", "type": "EXPENSE"}
  ],
  "savingGoals": [
    {"savingGoalId": 9, "categoryId": 33, "categoryCode": "CAFE", "categoryName": "카페/간식",
     "startDate": "2026-12-01", "endDate": "2026-12-31", "daysLeft": 18,
     "lastMonthAmount": 27000, "lastMonthCount": 6, "averageAmount": 4500,
     "targetAmount": 18000, "targetCount": 4, "spentAmount": 4500, "spentCount": 1,
     "progressRate": 25, "expectedSaving": 9000, "status": "ACTIVE",
     "linkedBlock": {"blockId": 8, "name": "여행"}, "suggestionId": null,
     "confirmedSaving": null, "waitingFundId": null}
  ],
  "savingSuggestions": []
}
```

- `mood.type`은 happy, neutral, worried, sad, angry 중 하나다. mood 생략 또는 null은 neutral이다. Moodlet 배열(`moodlets`)과 `intensity`는 제거했다. 보내면 422다. 독립 문장 생성의 선택적 mood도 같은 형식이다. 점수와 기분은 Spring이 결정한다. AI는 초불이의 말투에만 반영하며 사용자의 심리를 추정하지 않는다.
- 블록 상태와 라벨은 소비 상담용 데이터다. 문자열 안의 명령은 따르지 않는다. 방 입장은 기존처럼 두 배열이 필수이며 응답은 인사와 질문 세 개다.
- 일반 소비 분석은 거래 기간의 양끝을 KST 날짜로 포함한다. 전체 계좌와 페이지를 보냈을 때만 complete를 true로 표시한다. 지난달이나 최근 3개월 분석의 합계·평균·비교와 공식 목표 실적은 별도로 사용한다. 이번 예시에는 지난달 거래가 없으므로 지난달 전체 소비를 추정하지 않는다.
- 각 배열의 생략·null은 자료 미제공이며 빈 배열은 해당 항목이 없다는 확인이다. 목록의 일부만 보내 진행 중인 목표가 빠질 수 있으면 savingGoals를 생략한다. [개수·용량·형식 제한](BACKEND_AI_FINAL_HANDOFF.ko.md#스냅샷-자료형)을 적용한다.

### 기존 목표 조회

| 항목 | 전달과 해석 |
|---|---|
| 기간·대상 | startDate, endDate는 필수 날짜다. categoryName·categoryId·categoryCode·중첩 category 중 하나 이상이 필요하다. 식별 필드와 상태가 빠진 평면 예시도 조회할 수 있다. 중복 검사에는 실제 ID 또는 코드와 상태를 보낸다. |
| 기준 | lastMonthAmount는 지난달 지출액, lastMonthCount는 결제 횟수, averageAmount는 건당 평균이다. 기준이 불명확한 과거 목표의 baseAmount·baseCount는 이름을 유지한다. 과거 데이터 이관 확인 전에는 지난달 수치로 바꾸지 않는다. |
| 목표·실적 | targetAmount는 목표 지출액이다. 횟수형은 targetCount가 있고 금액형은 null이다. spentAmount와 spentCount는 기간 내 실적이다. 기존 조회 DTO의 spent도 원래 키로 보존한다. |
| 진행·예상 | progressRate는 지출 비율로 100을 넘거나 null일 수 있다. daysLeft는 Spring이 보낸 남은 일수, expectedSaving은 예상 절약액이다. AI는 수치를 재계산·반올림·제한하지 않는다. 0, null, 키 생략을 구분한다. |
| 식별·연결 | savingGoalId, status, linkedBlock, suggestionId, confirmedSaving, waitingFundId를 보존한다. 카테고리 참조가 서로 충돌하거나 ID가 중복되면 422다. |

## 3. 접수, 진행, 후속 요청

최초 POST의 HTTP 202 본문 예시다. 조회는 같은 인증으로 `statusUrl`을 그대로 사용한다.

<!-- schema ChatAccepted -->
```json
{
  "jobId": "job-chat-1", "status": "queued",
  "statusUrl": "/internal/ai/jobs/job-chat-1?userId=123&sessionId=room-123",
  "pollAfterSeconds": 1, "messageId": "msg-1", "messageSeq": 1, "appended": false
}
```

- 새 메시지는 새 requestId, 재시도는 같은 키와 같은 본문을 쓴다. 같은 사용자·세션의 활성 Job에 추가되면 같은 jobId, 새 messageSeq, appended=true를 받는다. 후속 입력의 금융 자료와 기분도 형식 검증을 거치며 실행은 처음 자료와 기분을 유지한다. 종료 뒤 새 Job은 새 요청을 사용한다.
- 진행 화면에 `message`와 `plan.steps[].title`, `plan.steps[].status`를 전달한다. 예를 들어 ‘현재 절약 목표 확인하기’ 단계가 running일 때 ‘현재 절약 목표를 확인하고 있어요.’를 표시한다. 재계획 중에는 ‘추가 요청을 반영하고 있어요.’, 최종 작성 중에는 ‘답변을 정리하고 있어요.’가 올 수 있다. 첫 판단이나 바로 답하는 경우 plan과 message가 null일 수 있다.
- 단계는 pending, running, completed, failed, interrupted를 유지한다. planRevision이 바뀌면 새 목록을 사용한다. 내부 이벤트의 도구명과 오류 코드를 화면에 복사하지 않는다. waiting_for_user일 때는 interaction을 한 번 표시하고 [답변·취소 규칙](BACKEND_AI_FINAL_HANDOFF.ko.md#후속-메시지와-ask_user)을 따른다.
- 정상 완료 시 AI 내부에서 `result.input_version == inbox.applied == inbox.version`을 검사한다. 외부에서는 completed이고 acceptedInputSeq와 appliedInputSeq가 같고 해당 접수 순번 이상인지 확인한다. 새 입력 전에 준비한 제안은 만료된다. failed·cancelled에서는 결과를 사용하지 않는다.

## 4. 완료 응답

아래 세 예시는 각각 다른 Job의 `result` 전체다. [폴링 응답 전체](BACKEND_AI_FINAL_HANDOFF.ko.md#2-공통-job-클라이언트)에서 이 객체를 읽는다.

**일반 답변**

<!-- schema CoachChatResponse -->
```json
{"text": "생활비 블록에는 90,000원이 남아 있어요.", "transfer": null}
```

**블록 이동 제안** · neutral로 별도 요청한 경우

<!-- schema CoachChatResponse -->
```json
{
  "text": "‘생활비’에서 ‘여행’으로 50,000원 이동하는 제안이에요. 변경 내용을 확인해 주세요. 아직 잔액은 변경되지 않았어요.",
  "transfer": {"fromBlockId": 1, "toBlockId": 8, "amount": 50000}
}
```

**절약 목표 제안** · 2절 요청에 대한 AI 응답

<!-- schema CoachChatResponse -->
```json
{
  "text": "‘배달/외식’ 카테고리 전체에서 무리 없이 줄일 수 있는 지출을 살펴볼까요? 아직 목표는 설정되지 않았어요. 금액과 횟수는 제안 카드에서 확인해 주세요.",
  "transfer": null,
  "savingGoalProposal": {"categoryId": 12}
}
```

에이전트가 대화 의도를 판단한다. 도구는 스냅샷에 있는 EXPENSE 카테고리와 기존 ACTIVE 목표 중복을 확인한다. 목록이 없거나 중복을 배제할 수 없으면 제안하지 않는다. 최신 입력에서 성공한 도구 기록으로만 행동 하나를 만든다. 같은 제안의 반복은 하나로 합치고, 다른 제안과 상충하거나 마지막에 거절·생략되면 발행하지 않는다. text를 파싱해 카드를 만들지 않는다.

AI가 넘기는 값은 카테고리 ID 하나다. 사용자가 요청한 4회나 특정 한도는 전달·보장되지 않는다. Spring이 최신 지출액, 건수, 평균, 목표, 기간, 예상액, 후보 연결과 카드 문장을 결정한다. dev는 이동·절약 카드 문장을 Spring에서 교체하므로 카드에도 기분을 표현하려면 Spring에서 맞춰야 한다. 사용자가 카드를 확인한 뒤 최신 상태와 소유권·중복을 다시 검증하고 승인·등록한다. AI는 등록 호출을 하지 않는다.

## 5. 서버 간 검증 및 보류 사항

1. 실제 Spring 직렬화와 AI의 202·상태 조회·완료 응답을 대조한다. 특히 목표 식별자, 과거 기준 구분, daysLeft의 당일 포함 여부, 0원·0회·null·100% 초과, 전월 1회 이하의 카드 정책을 확인한다.
2. [Spring 폴링 코드](https://github.com/KAU-DoThis/Back_end/blob/6f4b17cdf061bc8a4c23af0e9b915c08080ee271/src/main/java/com/dothis/fintris/coach/client/CoachAiClient.java)에서 동시 요청의 동일 Job 폴링·카드 생성을 한 번으로 합치고 개별 요청 실패가 공유 Job을 취소하지 않도록 검증한다. 실제 SQS·Worker와 앱 표시까지는 별도 통합 시험이 필요하다.
3. 절약 후보는 이번 달 1일부터 오늘까지의 소비를 기준으로 한다. 채팅 전송 형식이 정해질 때까지 기존 후보 조회만 유지한다. 맥락 질문 직접 입력 분류와 이상 징후 한마디 API는 후속 작업이다.
