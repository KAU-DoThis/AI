# 초불이 채팅 변경 및 검증 결과

2026-12-13 KST · 로컬 AI `feat/agent-sqs-runtime` · 변경 전 `ff17103`

**전체 pytest 752개 통과, 1개 건너뜀, 실패 없음.** AI에서 절약 목표 제안 시 `savingGoalProposal.categoryId` 하나를 전송한다. 현재 Spring dev가 채팅 요청에 카테고리와 목표 목록을 보내지 않아 두 서버를 그대로 연결하면 절약 제안을 만들 수 없다. [최신 통합 가이드와 백엔드 소스 근거](COACH_CHAT_INTEGRATION.ko.md)를 함께 전달한다.

## 1. 구현 전후와 제거 범위

| 영역 | 변경 전 | 변경 후 |
|---|---|---|
| 초불이 | 자유 문자열과 강도, 여러 감정 단서 | 백엔드 기분 다섯 가지 중 하나를 최초 Job에 고정한다. 생략하면 neutral이다. |
| 블록 | 상태 코드와 라벨 보존 | 짧은 이유인 statusSubLabel도 요청부터 모델의 도구 결과까지 전달한다. 방 입장의 입력 필수 조건과 생성용 필드 목록은 유지한다. |
| 목표 조회 | 중첩 category와 금액 중심 | 평면형과 중첩형을 읽고 공식 기준·횟수·기간·실적·예상액·진행률과 식별·연결 정보를 그대로 전달한다. |
| 신규 목표 | AI에서 직전 3개월 기준액·목표액·기간·예상액과 연결 정보 검증 | 지출 카테고리와 중복만 검증한다. 카드와 수치, 승인, 등록은 백엔드가 담당한다. |
| 진행 | 금융 자료가 있으면 번호만 붙인 제목, 일부 경로는 모델이 쓴 제목과 안내 | 모든 채팅에서 서버가 도구와 실행 상태에 맞춘 한국어 제목과 문구를 사용한다. |

삭제한 파일은 없다. Moodlet 모델, 배열, intensity와 강도 정렬, 관련 전달·프롬프트·기존 테스트 예시를 제거했다. 독립 맥락 질문은 기존 한 번의 문장 생성과 검증을 유지하며 말투만 단일 기분으로 선택한다. `BASELINE_MONTHS`, `baseline()`, `GoalArguments`, 상세 제안 필드와 조건 검사, 연결 블록·후보 선택, 계산 전용 오류와 안내 문구를 삭제했다. ID만 갖는 `SavingGoalProposal`이 도구 인자와 최종 응답을 함께 검증한다.

일반 소비 분석의 달력 월, 기간 비교, 월평균·건당 평균, 개인 부담액, 취소·제외·자기이체 처리와 분류·반복 탐지는 유지했다. JobManager, ChatInbox, 완료 경계, 질문 재개, 기억 저장, SQS·Worker 통신과 방 입장 서비스에는 변경이 없다. 대기 시간·잠금·모델 호출·백엔드 역호출·신규 API를 추가하지 않았다.

## 2. 실제 기분 지침과 적용 경로

[MOOD_PROMPTS 원문](../../app/agent/mood.py)을 그대로 옮겼다.

| type | 시스템 메시지에 넣는 지침 |
|---|---|
| `happy` | 밝고 활기차게 말해. 확인된 성과를 자연스럽게 인정하고 좋은 습관을 이어가도록 격려해. 과하게 칭찬하거나 근거 없이 낙관하지 마. |
| `neutral` | 평소처럼 친근하고 자연스럽게 말해. 감정을 과장하지 말고 요청에 집중해 명확하고 실용적으로 설명해. |
| `worried` | 금융 상황을 걱정하는 마음으로 조심스럽고 차분하게 말해. 주의할 소비 습관이 보이면 실천할 방법을 함께 알려주고 과도한 불안을 일으키지 마. |
| `sad` | 금융 상황에 대한 아쉬움을 부드럽게 표현해. 사용자를 탓하지 말고 개선할 작은 행동을 제안해. 지나치게 우울하거나 무기력하게 말하지 마. |
| `angry` | 금융 상황에 대한 답답함은 가볍게 표현해도 돼. 확인된 과소비나 위험은 단호하고 직설적으로 경고하고 구체적인 개선 행동을 제안해. 수치를 과장하거나 사용자에게 화를 내거나 모욕하지 마. 죄책감을 유발하거나 행동을 강요하지 마. |

1. `CoachChatRequest.mood.type`을 검증한다. `AgentManager.chat`이 최초 요청에서 문구 하나를 선택해 `AgentInput.system_context`에 넣는다. 명시된 기분 값은 모델 입력의 context.mood에도 전달된다. 점수와 기준은 Spring이 관리한다. 공통 지침은 사용자의 실제 감정 추정과 금융 판단·검증 기준 변경을 금지한다.
2. `PlanningAgent._decide`는 최초 판단과 재계획 때 매번 새 시스템 메시지에 같은 문구를 한 번 넣는다. `_execute`가 각 단계로 문구를 전달하고 `SimpleAgent.run_loop`가 단계의 시스템 메시지를 구성한다. 도구 실행 후 같은 메시지를 재사용한다. 회상·추가 입력·최종 재생성도 같은 기분을 쓴다.
3. 일반 답변은 모델 문장을 사용하며 기존 허위 완료·자료 범위 보호 규칙을 유지한다. 성공한 절약·이동 제안은 `ChatExecution.mood`와 검증한 실행 기록으로 서버가 문장을 만든다. 제안의 ID와 금액, 미승인 상태는 기분에 따라 달라지지 않는다. 거절·충돌 등 안전 안내는 공통 문구다.
4. 세션에는 사용자 원문과 최종 응답을, 장기 기억 요약에는 실제 대화와 필요한 질문·답변을 보낸다. 시스템 지침을 기록에 추가하지 않는다. 새 Job은 새 기분과 스냅샷으로 시작한다.

## 3. 금융 입력과 출력

채팅 목표의 필드별 의미는 [목표 조회 규칙](COACH_CHAT_INTEGRATION.ko.md#기존-목표-조회)에 정리했다. 실제 Spring 채팅 DTO에 목표 목록이 없어 담당자의 평면 예시와 기존 중첩 조회 DTO를 모두 받기로 했다. 기간과 카테고리 단서는 필요하다. 중복 판정이 어려운 일부 자료도 조회는 허용한다. ID·코드가 모두 없는 미종료 목표나 대상의 상태가 불명확하면 신규 제안을 보류한다. 과거 baseAmount·baseCount를 지난달 수치로 바꾸지 않는다. 목표 조회는 null, 미제공, 0, 100% 초과를 구분한다.

**최초 요청 전체**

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

**완료 Job의 result 전체** · 서로 다른 요청에 대한 예시다. HTTP 202 접수증과 폴링 응답은 [공통 Job 명세](BACKEND_AI_FINAL_HANDOFF.ko.md#2-공통-job-클라이언트)에 있다.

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

`propose_saving_goal`의 인자도 `{"categoryId": 12}`뿐이다. 사용자의 금액·횟수 요청은 대화 의도에만 반영한다. 프롬프트는 단순 상담·조회·취소 시 제안을 금지한다. 서버는 실제 스냅샷과 최신 입력 버전의 성공 기록을 검사한다. 모델이 직접 작성한 JSON이나 일반 문장으로는 행동을 만들지 않는다. 최종 거절, 조건부 생략, 제안 간 충돌 시 이전 제안을 발행하지 않는다. 후속 메시지가 들어오면 새 입력에서 제안 도구가 다시 성공해야 한다. 정상 완료 경계의 `result.input_version == inbox.applied == inbox.version` 검증은 유지된다.

## 4. 도구와 진행 상태

| 도구 | 역할과 변경 |
|---|---|
| get_blocks | 블록 ID·이름·유형·잔액·용량·목표액·상태와 두 라벨 조회. 문자열을 상담용 데이터로 다룬다. |
| get_waiting_funds | 최초 나눌 돈 스냅샷 조회 |
| get_transactions | KST 기간·카테고리·가맹점·맥락별 거래와 범위 완전성 조회 |
| analyze_spending | 일반 실지출·횟수·평균·그룹별 비교. 지난달 및 최근 3개월 분석 유지 |
| get_categories | 실제 ID와 EXPENSE·TRANSFER 유형 확인 |
| get_saving_goals | 새 평면형 및 기존 중첩형 목표의 공식 수치와 상태·연결 정보 조회 |
| get_saving_suggestions | 기존 후보 조회 유지. 기본 PENDING |
| propose_saving_goal | categoryId 하나로 실제 지출 카테고리와 진행 중 중복 검증 |
| propose_block_transfer | 출발·도착 블록과 금액을 검증해 승인 전 이동 제안 |
| ask_user | 꼭 필요한 정보를 질문하고 같은 Job 재개 |
| web_search, web_fetch | 구성된 경우 공개 검색과 본문 수집. 외부 전달 제한에 새 목표 금액과 블록 라벨 반영 |

공개 제목과 message는 내부 설명·도구 인자·모델의 제목·원문을 복사하지 않는다. 예를 들어 ‘소비 내역 살펴보기’에는 ‘어디에 얼마나 썼는지 살펴보고 있어요.’, ‘현재 절약 목표 확인하기’에는 ‘현재 절약 목표를 확인하고 있어요.’를 표시한다. 재계획에는 ‘추가 요청을 반영하고 있어요.’, 마지막 작성에는 ‘답변을 정리하고 있어요.’를 사용한다. 실제 도구가 동작하는 동안 해당 작업을 안내한다. 완료 시 채팅 message는 null이다. 단계 ID와 상태, 이벤트 구조는 그대로 둔다. 앱에는 message, plan.steps[].title, plan.steps[].status를 전달한다.

## 5. 검증한 사항

Windows · 저장소 가상환경 Python 3.12.9 · `.venv\Scripts\python.exe -X utf8 -m pytest -q --tb=short -rs` · 752 passed, 1 skipped. 기존 Unix 전용 `tests/memory/test_memory_service.py::test_private_sqlite_permissions`는 Windows에서 건너뛴다. 이전 조사 수치는 721 passed, 1 skipped였다.

- FastAPI와 FakeSQS로 다섯 기분, 기본값과 잘못된 입력, 문구 선택·중복 방지, 새 Job 재선택, 기분별 고정 제안 문장과 동일한 행동 데이터를 확인했다. 임시 SQLite 요약 요청과 세션에 기분 지침이 들어가지 않음을 확인했다.
- 목표의 두 입력 형태, 금액형·횟수형, 누락·null·0·소수 진행률·100% 초과, 과거 기준, 블록 상태의 실제 모델 요청 전달과 외부 전송 제한을 검사했다.
- 원장 없는 제안, 입력·응답의 초과 키 거부, 유형·ID·목록 부재·ACTIVE 중복, 실패·위조·상충·조건부 생략 차단을 검사했다. 승인·등록을 모의로 성공 처리하지 않았다.
- 최종 답변 대기 중 취소·카테고리 변경, 이전 제안 폐기, 접수·반영 순번, 완료 직전 새 Job, 질문과 재개, 상태·단계·이벤트·비공개 정보, 방 입장·분류·기억·일반 분석 회귀 테스트가 통과했다.
- 연동 문서에 스키마가 표시된 예시를 검증했다. 절약 응답은 도구와 최종 처리기의 실제 결과까지 대조했다. 채팅과 문장 생성에서 제거한 입력 키는 별도 로컬 스키마 검사로 거부를 확인했다.

## 6. 실제 서버 간 확인 사항

[백엔드 커밋별 차이와 확인 목록](COACH_CHAT_INTEGRATION.ko.md#1-현재-백엔드와-적용할-계약)을 참고한다. 원격 dev `6f4b17c`, 절약 카드 `90c31ca`, 기분 `de892d0`, 목표 횟수 `0bb4730`, 후보 `d00c86d`를 확인했다.

1. Spring에서 categories와 전체 진행 목표를 포함한 savingGoals, 기분 다섯 가지를 연결한다. 분석용 거래·기간과 후보 자료도 현재 미전송이다. 목표 목록의 최종 필수 키, daysLeft 규칙, 과거 목표 기준 표시는 미확정이다.
2. dev의 savingGoalProposal 키는 확인됐다. categoryId만 전송하는 계약에서 지난달 1회 이하 지출은 현재 카드 생성이 거절된다. 이 경우의 정책과 Spring이 덮어쓰는 카드 문장의 기분 표현은 백엔드 확인이 필요하다.
3. 같은 Job을 여러 번 폴링해 카드가 중복되거나 한 요청의 실패로 공유 Job이 취소될 가능성은 백엔드 작업으로 남았다. 실서비스 HTTP·SQS·실제 모델 문체, Spring 빌드와 앱 카드 승인·등록은 검증하지 않았다.
4. 신규 절약 후보 스키마, 맥락 질문 직접 입력 분류, 이상 징후 상세 한마디 API는 이번 범위에서 제외했다.

## 7. 변경 파일

추적 파일 37개 수정, 새 파일 3개 추가, 삭제 없음. 기존 미추적 조사 보고서와 이전 현황 감사 문서는 보존했다. 백엔드 수정, 커밋, 푸시, 배포는 하지 않았다.

- 수정 [README.md](../../README.md)
- 수정 [app/agent/chat_manager.py](../../app/agent/chat_manager.py)
- 수정 [app/agent/chat_session.py](../../app/agent/chat_session.py)
- 추가 [app/agent/mood.py](../../app/agent/mood.py)
- 수정 [app/agent/progress.py](../../app/agent/progress.py)
- 수정 [app/modules/agent/contracts.py](../../app/modules/agent/contracts.py)
- 수정 [app/modules/agent/planning.py](../../app/modules/agent/planning.py)
- 수정 [app/modules/agent/simple_agent.py](../../app/modules/agent/simple_agent.py)
- 수정 [app/modules/analysis/spending.py](../../app/modules/analysis/spending.py)
- 수정 [app/schemas/coach_chat.py](../../app/schemas/coach_chat.py)
- 수정 [app/schemas/coach_room.py](../../app/schemas/coach_room.py)
- 수정 [app/schemas/finance.py](../../app/schemas/finance.py)
- 수정 [app/schemas/messages.py](../../app/schemas/messages.py)
- 수정 [app/services/coach_chat.py](../../app/services/coach_chat.py)
- 수정 [app/services/handlers.py](../../app/services/handlers.py)
- 수정 [app/services/messages.py](../../app/services/messages.py)
- 수정 [app/tools/finance.py](../../app/tools/finance.py)
- 수정 [app/tools/fintris_chat.py](../../app/tools/fintris_chat.py)
- 수정 [app/tools/web.py](../../app/tools/web.py)
- 수정 [docs/ARCHITECTURE.md](../../docs/ARCHITECTURE.md)
- 수정 [docs/BACKEND_API.md](../../docs/BACKEND_API.md)
- 수정 [docs/BACKEND_API_EXAMPLES.md](../../docs/BACKEND_API_EXAMPLES.md)
- 수정 [docs/WEB_TOOLS_MOOD_REPORT.md](../../docs/WEB_TOOLS_MOOD_REPORT.md)
- 수정 [docs/integration/BACKEND_AI_FINAL_HANDOFF.ko.md](../../docs/integration/BACKEND_AI_FINAL_HANDOFF.ko.md)
- 추가 [docs/integration/COACH_CHAT_CHANGES_2026-12-13.ko.md](../../docs/integration/COACH_CHAT_CHANGES_2026-12-13.ko.md)
- 추가 [docs/integration/COACH_CHAT_INTEGRATION.ko.md](../../docs/integration/COACH_CHAT_INTEGRATION.ko.md)
- 수정 [docs/integration/FINANCIAL_AGENT_IMPLEMENTATION.ko.md](../../docs/integration/FINANCIAL_AGENT_IMPLEMENTATION.ko.md)
- 수정 [docs/integration/FRONTEND_AI_ACTIONS.ko.md](../../docs/integration/FRONTEND_AI_ACTIONS.ko.md)
- 수정 [examples/coach_chat_request.json](../../examples/coach_chat_request.json)
- 수정 [tests/memory/test_chat_memory_api.py](../../tests/memory/test_chat_memory_api.py)
- 수정 [tests/test_chat_followups_api.py](../../tests/test_chat_followups_api.py)
- 수정 [tests/test_chat_planning_api.py](../../tests/test_chat_planning_api.py)
- 수정 [tests/test_chat_replanning.py](../../tests/test_chat_replanning.py)
- 수정 [tests/test_coach_room_api.py](../../tests/test_coach_room_api.py)
- 수정 [tests/test_finance.py](../../tests/test_finance.py)
- 수정 [tests/test_finance_chat_api.py](../../tests/test_finance_chat_api.py)
- 수정 [tests/test_finance_docs.py](../../tests/test_finance_docs.py)
- 수정 [tests/test_messages.py](../../tests/test_messages.py)
- 수정 [tests/test_planning_agent.py](../../tests/test_planning_agent.py)
- 수정 [tests/test_web_chat.py](../../tests/test_web_chat.py)
