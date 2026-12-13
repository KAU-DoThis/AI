# Fintris 금융 에이전트 구현 결과

2026-12-12 KST · 로컬 AI 서버 · [백엔드 연동 명세](BACKEND_AI_FINAL_HANDOFF.ko.md) · [앱 표시 가이드](FRONTEND_AI_ACTIONS.ko.md)

**나눌 돈 AI 제안**은 [백엔드 팀 전달용 가이드](WAITING_FUND_ALLOCATION.ko.md)와 11절에 정리했다. 1~10절의 구현 범위와 테스트 수치는 이전 금융 에이전트 작업 기준이다.

## 1. 결과와 검증 범위

채팅 Job에서 사용자별 금융 자료를 조회·분석하고, 확인이 필요한 절약 목표 한 건을 제안할 수 있다. 거래 분류는 전액 취소 거래의 질문과 모델 호출을 차단한다. 거래 맥락 질문은 Spring이 필요하다고 판단한 거래 한 건에 대해 별도 Job으로 문장을 생성한다.

기준 브랜치는 `feat/agent-sqs-runtime`, 커밋은 `198cae73a8297c6294249c8a0196d2bb2ab9f9ef`다. 기존 미커밋 변경이 들어 있는 로컬 트리에서 작업했다. 작업 전 149개 파일의 SHA-256을 기준으로 이번 변경을 구분했다. 브랜치 변경, 초기화, 커밋, 푸시, 배포는 하지 않았다. [이전 현황 조사](CURRENT_INTEGRATION_AUDIT.ko.md)는 구현 전 기록으로 보존했다.

**AI 구현 완료와 양쪽 서버 연결은 별개의 상태다.** [Spring dev](https://github.com/KAU-DoThis/Back_end/tree/7b61c39c7424da28c7b2677e74cf99bc8f32f199)의 기존 코치 클라이언트는 동기 응답을 읽는다. 202 이후 statusUrl을 조회하도록 변경해야 한다. 배포 상태를 시험하지 않았으며 백엔드·프론트엔드 코드를 수정하지 않았다.

### 참고한 백엔드 기준

| 확인한 소스 | 적용한 판단 |
|---|---|
| [dev 거래 조회·집계](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/transaction/repository/TransactionRepository.java)와 [카테고리 시드](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/category/service/CategorySeeder.java) | OUT·취소·제외 조건과 더치페이 내 몫을 반영했다. 지출 12개·이체 4개 코드는 동일하다. 실제 ID는 스냅샷에서 확인한다. |
| [목표 PR 89](https://github.com/KAU-DoThis/Back_end/pull/89), [dev 계산기](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/saving/service/SavingGoalCalculator.java), [PR 92](https://github.com/KAU-DoThis/Back_end/pull/92) | dev의 직전 3개 달력 월 기준을 사용한다. 조회 당시 열려 있던 92의 직전 한 달·횟수 목표는 적용하지 않았다. |
| [후보 PR 97](https://github.com/KAU-DoThis/Back_end/pull/97) | baseCount는 문자열 또는 null이다. 후보의 이번 달 기준액을 목표 기준액으로 복사하지 않는다. |
| [맥락 질문 PR 96](https://github.com/KAU-DoThis/Back_end/pull/96), [알림 PR 98](https://github.com/KAU-DoThis/Back_end/pull/98) | 기존 템플릿과 선택지·규칙·알림 흐름은 Spring 소유다. AI는 문장만 생성한다. |
| [거래 동기화 PR 37](https://github.com/KAU-DoThis/Back_end/pull/37), [DB PR 34](https://github.com/KAU-DoThis/Back_end/pull/34) | 실제 계좌 소유 판정·중복 제거·원장 저장은 Spring에서 처리한다. |

## 2. 처리 흐름

```mermaid
flowchart TD
    A[Spring 내부 요청] --> B[FastAPI 인증과 DTO 검증]
    B --> C[JobManager 접수와 멱등 처리]
    C --> D[202 및 상태 URL]
    C --> E[채팅 AgentManager]
    E --> F[Planner DIRECT 또는 PLAN]
    F --> G[SimpleAgent와 ToolExecutor]
    G --> H[현재 Job 금융 스냅샷]
    G --> I[ask_user 대기와 재개]
    G --> J[실행 기록 검증과 한 건 제안]
    F --> J
    J --> K[화면 문구와 채팅 기록]
    C --> L[거래 분류와 초기 반복지출]
    C --> M[독립 문장 생성]
    C --> N[방 입장]
    C --> T[나눌 돈 배분 제안]
    T -->|배분 가능| P
    T --> R
    F --> P[RequestManager와 PendingManager]
    G --> P
    L --> P
    M --> P
    N --> P
    P --> Q[SQS 요청과 공용 ResultConsumer]
    K --> R[Job 결과 폴링]
    L --> R
    M --> R
    N --> R
    D --> R
    R --> S[Spring이 사용자 승인과 최신 상태 확인 후 반영]
```

사용자별 엔진과 세션 내역, 직렬 실행, JobManager, 입력 재계획, 기존 Worker v1, 장기 기억 엔진은 유지했다. 방 입장과 채팅, 신규 문장 생성은 LLM 큐 설정이 필요하다. 채팅은 DIRECT 응답 또는 최대 기본 6단계의 PLAN이며 전체 기본 한도는 모델 12회와 도구 12회다. 문장 생성에는 이 루프가 없다.

## 3. 금융 자료와 계산

- 최초 채팅 요청의 blocks·waitingFunds에 transactions, transactionCoverage, categories, savingGoals, savingSuggestions를 추가했다. 미제공과 빈 배열을 구분한다. 거래 분류 전 TransactionIn과 분류·맥락 반영 후 TransactionContext는 별개다. 상세 타입·범위·예시는 [전달본 3절](BACKEND_AI_FINAL_HANDOFF.ko.md)에 있다.
- 중첩 category, dutchPay.myShare, block과 평면 categoryId·categoryCode를 지원한다. CategoryResponse.type과 categoryType을 모두 받는다. 입력끼리 ID와 코드가 충돌하거나 중복 거래가 있으면 422다. 시각은 오프셋을 KST로 변환하고 지역 시각은 KST로 해석한다. 신규 필드가 제공되면 오늘 날짜만 todayKst로 모델에 알려 준다.
- 최초 요청 시점의 날짜와 금융 자료는 후속 입력·질문 재개에도 고정한다. 새 Job은 같은 사용자라도 독립된 스냅샷을 갖는다. 튜플과 동결된 DTO를 공유해 도구마다 거래 전체를 깊게 복사하지 않는다. 가변 블록·대기금·도구 실행 기록은 기존 복사를 유지한다.
- HTTP 채팅 본문은 실제 수신량 기준 2MiB까지, 거래는 3,000건까지다. 카테고리 128개, 목표·후보 각 256개다. 기본 권장 기간은 직전 3개월과 이번 달이다. 초기 분류의 5,000건과 별도 한도다.
- NOT_PROVIDED, UNKNOWN, OUTSIDE, PARTIAL, COMPLETE를 구분한다. 거래가 일부면 observedSpending·observedCount와 관측 목록만 참고한다. 전체 합계·평균·비교를 비워 두고 최종 문구에도 범위 경고를 붙인다. 필터 범위가 완전하고 결과가 비었으면 0원·0건이며 건당 평균은 null이다.
- 합산은 취소·제외가 아닌 OUT에만 적용한다. dev의 coalesce(myShare, amount)를 따르고 isOwnAccountTransfer 또는 SELF_TRANSFER도 제외한다. dev의 집계 쿼리는 자기이체를 excluded에 의존하므로 해당 플래그가 누락된 경우 차이가 날 수 있다. 미분류·검토 중도 총액에는 넣고 별도 건수를 제공한다. 목표는 같은 categoryId만 합산한다.
- 건당 평균과 월평균은 정수 내림이다. 전체 달력 월을 포함할 때 월평균과 월별 0원 행을 제공한다. 월 전체의 비교는 같은 개수의 직전 달력 월, 월초부터 일부 날짜는 전달 같은 일수(말일 보정), 그 밖의 날짜는 바로 앞 같은 일수다. 양쪽 범위가 완전하고 직전 조건에 맞는 거래가 있을 때만 차이를 계산한다. 임의 기간 비교는 Spring 월별 API보다 넓은 AI 도구의 규칙이다.

### 자원 측정

Windows 로컬 Python 3.12에서 가상 거래 3,000건, JSON 884,053바이트로 8회씩 측정한 중앙값은 JSON 파싱·검증 20.48ms, 스냅샷 복사 0.001ms, 카테고리 집계 도구 실행 1.48ms였다. 한 번의 파싱에서 tracemalloc 기준 유지 약 5.6MiB, 순간 최대 약 11.2MiB였다. 네트워크·멱등 해시·SQS·동시 요청을 포함한 처리량 시험은 아니다. 입력 본문보다 파싱 메모리가 크고 질문 대기 중에도 자료를 보유하므로 보수적으로 제한했다. 최대치 요청을 대량으로 동시에 보낼 때 메모리와 대기열 설정을 별도 검증해야 한다.

## 4. 최종 도구와 사용법

ToolRegistry에 기본 10개와 선택적 웹 도구 2개를 등록한다. Planner는 같은 레지스트리의 이름과 설명으로 허용 목록을 만들며 단계별 도구 스키마를 Worker에 전달한다.

| 도구 | 인자와 동작 |
|---|---|
| get_blocks | 인자 없이 최초 블록·잔액 조회 |
| get_waiting_funds | 인자 없이 최초 나눌 돈 조회 |
| propose_block_transfer | from_block_id, to_block_id, amount, 선택 require_sufficient_balance. 이동 제안 한 건 |
| get_transactions | 아래 공통 필터 외 direction IN/OUT, sort NEWEST/OLDEST/AMOUNT_DESC/AMOUNT_ASC. 원금 기준 정렬·필터, spendingAmount로 내 몫 확인 |
| analyze_spending | 공통 필터의 금액은 실제 지출 기준. groupBy CATEGORY/MERCHANT/MONTH/WEEKDAY, orderBy COUNT/AMOUNT. 월별 그룹은 전체 달력 월 120개월까지 |
| get_categories | categoryId, categoryCode, categoryType으로 실제 ID와 지출·이체 유형 확인 |
| get_saving_goals | categoryId, categoryCode, status 선택. 전체 또는 ACTIVE의 지출액·소진율·연결 블록 조회 |
| get_saving_suggestions | categoryId, categoryCode, status 선택. 기본 PENDING, 명시적 DISMISSED·GOAL_SET 조회 가능 |
| propose_saving_goal | 필수 categoryId·targetAmount, 선택 startDate·endDate·linkedBlockId·suggestionId. 기준액과 예상액을 인자로 받지 않음 |
| ask_user | question, 선택 options·allowFreeText. 같은 채팅 Job에서 대기 |
| web_search | 공개 query. SEARCH_REQUESTS_URL 설정 시 사용 |
| web_fetch | 공개 url. 같은 선택적 Web Worker 사용 |

거래·분석 공통 선택 필터는 startDate, endDate, categoryId, categoryCode, merchantKeyword, minAmount, maxAmount, status, contextTag다. 날짜 양끝과 금액 경계를 포함하며 모든 필터를 함께 적용한다. 목록·그룹은 limit 기본 20, 최대 50, offset 기본 0이다. 페이지 항목은 JSON UTF-8 약 16,000바이트 안에서 줄이고 실제 내보낸 건수로 nextOffset을 계산한다. ToolExecutor 전체 제한 32,000자와 Worker 요청 본문 제한 256KiB도 유지된다. 많은 페이지와 긴 대화를 함께 전달하면 MODEL_REQUEST_TOO_LARGE가 발생할 수 있다.

**계획 예시**

- 지난달 배달/외식은 analyze_spending에 전달의 양끝 날짜와 DELIVERY_DINING을 지정한다. 자주 방문한 카페는 CAFE, MERCHANT, COUNT로 집계한다. 추가 거래가 필요하지 않으면 같은 목록을 다시 요청하지 않는다.
- 절약 상담은 소비와 진행 중인 목표, PENDING 후보를 대조한다. 여행 목표에 연결할 때는 GOAL 블록과 카테고리를 확인하고 모호한 금액은 ask_user로 묻는다. 조건부 제안은 optionalTools에 둔다.
- 야근 택시는 가맹점 키워드와 contextTag로 구분해 분석한다. 목표 카드에는 교통 전체를 명시한다. 인사·일반 대화는 DIRECT로 처리할 수 있다. 실제 선택은 모델이 담당한다.

## 5. 행동 제안과 하위 호환성

금융 도구에는 변경 권한이 없다. 절약 목표는 EXPENSE인 실제 카테고리, ACTIVE 중복 없음, 전달된 목표 목록, 유효한 날짜와 선택적 GOAL 블록, 같은 카테고리의 PENDING 후보를 검증한다. 후보 없이 직접 제안할 수 있다. 시작일은 오늘, 종료일은 시작일에 한 달을 더해 하루를 뺀 날짜가 기본이다. 종료일은 오늘과 시작일보다 이르면 안 된다.

`app/modules/analysis/spending.py`의 `BASELINE_MONTHS=3`과 `baseline`에 기준액 정책을 분리했다. 시작 월 직전 3개 달력 월 지출 합계 ÷ 3 내림이다. 기간 부족, 진행 중인 기준 월, 0원 미만 또는 기준액 이상의 목표, 불명확한 연결 조건은 거절한다. 예상 절약액은 기준액에서 목표 지출액을 뺀 값이다. 백엔드 변경 시 계산 함수·프롬프트·문서와 예시 회귀 테스트를 함께 바꾼다.

`app/services/coach_chat.py`의 행동별 처리기가 이번 Job의 최신 입력 순번인 ToolExecution만 사용한다. 최종 생략·거절이나 상충하는 성공 기록은 제안 없이 끝낸다. 같은 성공의 반복은 하나로 합친다. 이동과 목표가 둘 다 있으면 사용자에게 먼저 한 건을 고르도록 안내한다. 성공한 제안은 서버가 문구를 만들고 채팅 기록에도 같은 문구를 저장한다. LLM이 쓴 JSON은 행동으로 해석하지 않는다. 일반 응답과 블록 이동은 기존 text·transfer 두 필드를 유지하고 목표 제안이 있을 때만 savingGoalProposal을 추가한다. 사용자 승인과 최신 조건 검증은 Spring의 책임이다.

## 6. 분류와 메시지

전액 취소는 기존 로컬 사전 분류를 보존하되 excluded=true로 강제하고 모델·질문·반복 탐지를 생략한다. 제외 거래는 임계값이 높아도 질문하지 않는다. isOwnAccountTransfer=false인 BANK 거래는 기존 규칙·사전 이후 미일치 1만원 이상일 때 PERSONAL_TRANSFER로 이어진다. SELF_TRANSFER를 답변 선택지에 추가하지 않았다. 야간 배달 선택지는 야근·약속·그냥을 유지한다.

`POST /internal/ai/messages/generate`는 현재 CONTEXT_QUESTION만 지원한다. Services의 공용 Job 핸들러와 RequestManager를 사용한다. 질문 목적·말투를 전달해 LLM이 실제 한국어 문구를 한 번 생성한다. 질문 유형별 허용 표현, 길이, 한국어와 끝 물음표를 검증하고 서버가 검증한 금액과 제한된 결제 브랜드를 앞에 붙인다. 사전 문장을 임의로 골라 성공 처리하지 않는다. 문장 생성은 채팅·장기 기억·푸시와 독립적이다. Worker 비활성은 503, 잘못된 입력·미지원 유형은 422, 모델·전송·검증 오류는 failed, 취소는 cancelled다. 실패 시 Spring이 기존 템플릿으로 복구한다.

## 7. 개인정보와 제한

- 원장·임의 추가 필드·카드 및 계좌 식별자는 기본 프롬프트에 넣지 않는다. 금융 조회 결과는 선택된 모델 호출에 포함되므로 신뢰하는 Worker에서만 처리해야 한다. 명백한 지시문·링크·식별자 형태의 가맹점명은 숨기고 모든 이름을 데이터로 처리하도록 지시한다. 정규식은 모든 우회 표현이나 민감정보를 판정하지 못한다. Spring에서도 발송 전 마스킹이 필요하다.
- 웹 도구는 정규화한 입력과 금융 값·개인 기억을 대조한다. 신규 금융 자료 또는 회수한 기억이 있는 턴에는 사용자 메시지의 구절과 URL, 해당 턴 검색 결과의 URL로 출처를 제한한다. 안전한 검색도 거절될 수 있다. 복잡한 변형·추론까지 완전한 차단을 보증하지 않는다.
- 신규 금융 스냅샷이 있는 Job은 제목·단계명·진행 문구를 서버에서 정한다. 이벤트는 도구명과 상태만 포함한다. 422는 원본과 임의 키를 노출하지 않는다. 분류 경고 로그는 알려진 필드명 또는 other와 건수만 남긴다. 문장 생성에는 원시 거래 정보와 Moodlet 설명을 보내지 않는다.
- 장기 기억 입력에 전체 원장이나 도구 응답은 넣지 않는다. 사용자 발언·ask_user 대화·최종 제안 문구에 포함된 금액과 이름은 대화 요약에 남을 수 있다. 금융 자료와 제안 문구의 별도 보존·마스킹 정책은 운영 전 검토가 필요하다.

## 8. 테스트 결과

| 단계 | 결과 |
|---|---|
| 작업 전 기존 코드 | 555 passed, 1 skipped |
| 작업 후 전체 | **656 passed, 1 skipped** |
| 추가 회귀 검증 | 101개 통과 증가. 기존 테스트 삭제 없음 |
| 스킵 | Windows에서 기존 Unix 파일 권한 검사 `test_private_sqlite_permissions` 한 건 |

저장소의 가상환경과 pytest-asyncio로 별도 임시 작업 디렉터리에서 실행했다. 실제 SQS·운영 DB·사용자 원장·푸시는 사용하지 않았다. `tests/test_classifier.py`의 취소 거래 기대값은 기존 excluded=false에서 true로 수정하고 카테고리 보존과 질문 금지를 함께 검사한다. 요구사항 변경에 따른 기존 테스트 수정은 이 한 건이다.

- 금융 단위 검증은 3,000건 페이지, KST 경계, 원금과 더치페이 지출, 미제공·불완전·빈 달, 실제 카테고리 ID, 중복 목표·후보·블록·날짜·잘못된 금액, 제안 위조와 충돌을 포함한다.
- FakeSQS는 채팅 POST → Planner → 금융 조회 5개와 블록 조회 → 분석 → ask_user 대기와 답변 → 목표 제안 → 완료 폴링 및 동일한 대화 기록을 확인한다. 별도로 재계획·취소·조건부 생략·다른 Job과 사용자 격리·웹 전달 차단을 검증했다.
- 초기 실행에서 도구 문자열 검증의 유니코드 정규식이 Worker의 JSON Schema 검사를 통과하지 못했다. 제어문자 검사 위치를 DTO 검증기로 옮겨 해결했고 실제 등록 경로를 다시 통과했다.
- 일반·초기 각각 100건에 대해 순서와 건수, 네 유형 선택지, 취소와 자기이체, Jeff·LLM 실패를 검증했다. 문장 생성은 인증·멱등·취소·타임아웃·비활성·전송 실패·부적절한 문구·감정·채팅 무영향을 포함한다.
- 전달본 JSON 16개와 기존 API 문서에 새로 추가한 4개를 실제 모델로 검증했다. 목표 금액 계산, 일반·초기 분류 결과, 모의 Worker의 생성 문장도 예시와 대조한다.

## 9. 변경 파일 전체

작업 시작 시점 대비 신규 13개, 수정 19개, 삭제 0개다. 기존에 미커밋 상태였던 파일도 이 작업에서 달라졌다면 수정으로 센다.

| 구분 | 경로 |
|---|---|
| 신규 계산·도구 | `app/modules/analysis/spending.py`, `app/tools/finance.py` |
| 신규 스키마·서비스 | `app/schemas/finance.py`, `app/schemas/messages.py`, `app/services/messages.py` |
| 신규 테스트 | `tests/test_finance.py`, `tests/test_finance_chat_api.py`, `tests/test_finance_docs.py`, `tests/test_classify_batch.py`, `tests/test_messages.py` |
| 신규 문서 | `docs/integration/FINANCIAL_AGENT_IMPLEMENTATION.ko.md`, `docs/integration/BACKEND_AI_FINAL_HANDOFF.ko.md`, `docs/integration/FRONTEND_AI_ACTIONS.ko.md` |
| 수정 API·계약 | `app/main.py`, `app/api/v1/jobs.py`, `app/schemas/coach_chat.py`, `app/schemas/classify.py` |
| 수정 실행·도구 | `app/agent/chat_manager.py`, `app/agent/progress.py`, `app/tools/fintris_chat.py`, `app/tools/web.py` |
| 수정 서비스·분류 | `app/services/coach_chat.py`, `app/services/handlers.py`, `app/services/classification_prompt.py`, `app/modules/classifier/pipeline.py` |
| 수정 테스트 | `tests/test_classifier.py` |
| 수정 문서 | `README.md`, `docs/ARCHITECTURE.md`, `docs/BACKEND_API.md`, `docs/BACKEND_API_EXAMPLES.md`, `docs/WORKER_PROTOCOL.md`, `docs/memory/README.md` |

## 10. 다음 통합에서 확인할 사항

1. Spring이 동기 파서를 202 접수와 폴링으로 교체하고 원본 요청과 멱등 키, 후속 입력 순번, 질문·제안 상태를 저장해야 한다. 계좌 소유 판단, 분류 적용, 중복 방지와 액션 승인은 Spring에서 완성한다.
2. 미병합 PR의 기준 기간·횟수 목표·후보 필드·질문 저장·알림 생성 시점을 확정한다. SELF_TRANSFER 답변을 추가하려면 소비 제외와 블록 재반영을 함께 설계한다. 현재는 카테고리 전체만 추적한다.
3. 실제 모델의 도구 선택 정확도, 질문 표현 검증 통과율, 100건 순차 모델 호출의 시간과 대량 동시 Job 메모리를 스테이징에서 측정한다. 보수적인 한국어 검증은 자연스러운 다른 표현도 거절할 수 있다. 모델의 모든 자유 문장과 분류 정확도를 보증하지 않는다.
4. 문장 유형 확장, MindMap, 별도 금융 원장·역호출, 사용자 답변 학습, 실제 금융 변경·푸시 발송은 구현하지 않았다. 새 Worker·환경 변수·DB 마이그레이션은 요구하지 않는다. 백엔드·앱 중계 계약과 실서비스 배포는 별도 작업이다.

## 11. 나눌 돈 배분 제안

AI 서버 `7cbcda7`에서 시작했다. `POST /internal/ai/waiting-funds/allocation/propose`는 사용자 단위의 `waiting_fund.allocation` Job이다. 202로 접수하고 `statusUrl`을 폴링한다. [전체 계약](BACKEND_AI_FINAL_HANDOFF.ko.md#8-나눌-돈-배분-제안)에 요청 필드, 응답 검증과 실패 처리, 확정 흐름을 정리했다.

### Spring dev에서 확인한 처리 범위

- [WaitingFundController](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/waitingfund/controller/WaitingFundController.java)와 [WaitingFundAllocationService](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/waitingfund/service/WaitingFundAllocationService.java)에서 배분 확정 경로와 잔액 처리, 버전 검증을 확인했다. Spring이 승인 후 최신 자료로 재검증하고 저장한다. AI는 `WaitingFundResponse.amount`를 기준으로 추천한다.
- [BlockSimulationService](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/block/simulation/BlockSimulationService.java)는 소유권, 삭제 여부와 이동 후 잔액을 확인한다. 받는 블록의 `capacity`나 `targetAmount`는 강제 상한이 아니다. Spring이 `BlockResponse`에 배분 가능 여부를 추가하고 실제 한도가 있으면 금액도 준다.
- [BlockCalculator](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/block/service/BlockCalculator.java)는 납부일이 없는 달에 말일을 쓰고 오늘이 납부일이면 오늘을 포함한다. [BlockStatusJudge](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/block/service/BlockStatusJudge.java)의 고정지출 판정은 이번 달 부분 납부를 반영한다. 미리보기의 고정지출 부족액은 납부액과 잔액만 비교하므로 다를 수 있다. 전달된 `shortfallAmount`를 우선 참고하도록 했다.
- [ImpactCalculator](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/block/simulation/ImpactCalculator.java)는 목표까지 남은 금액에 30을 곱하고 월 확보 목표로 나눠 올림한 일수를 오늘에 더한다. 이미 채웠으면 오늘, 남은 돈이 있는데 유효한 월 목표가 없으면 예상일이 없다. AI는 날짜나 달성 여부를 확정하지 않는다.

### 구현과 검증

`app/schemas/allocation.py`는 기존 방 입장 DTO를 배분 전용으로 확장한다. `app/api/v1/jobs.py`와 `app/services/handlers.py`가 엔드포인트와 서비스를 등록한다. `app/services/allocation.py`는 잔액이나 대상이 없으면 빈 결과를 반환한다. 그 외에는 기존 Worker에 한 번 요청한다. 모델이 금액을 정하고 입력에서 근거를 찾을 수 있는 한국어 문장 중 추천 이유를 선택한다. 서버가 양수 배분 행과 이유를 대조하고 합계와 잔액을 계산한다. 별도 큐, 채팅 세션, 기억 읽기·쓰기, Spring 역호출, 금융 DB 접근은 없다.

기존 **656 passed, 1 skipped**에서 `tests/test_allocation.py`의 65개를 추가해 **721 passed, 1 skipped**를 확인했다. Windows에서 Unix 권한 검사 한 건을 기존과 같이 건너뛰었다. 두 문서의 JSON을 FakeSQS로 검증했으며 인증·멱등·취소·상한·잘못된 모델 출력·사용자 격리·채팅과 기억 보존을 포함한다.

운영 AWS와 실제 금융 자료는 사용하지 않았다. Spring과 앱의 연동, 실제 모델의 추천 품질과 지연 시간은 별도 검증이 필요하다. 소유자 ID가 없는 기존 DTO에서는 AI가 원장의 소유권을 독립적으로 확인할 수 없으므로 Spring의 사용자별 조회와 승인 시 재검증이 필수다.
