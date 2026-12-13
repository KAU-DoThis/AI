# Fintris AI 서버와 백엔드 연동 현황

2026-12-12 KST · 코드·명세·테스트 조사 · 개발 전 판단 자료

[폴링 계약 비교](#12-백엔드와-ai-서버의-api-계약-불일치) · [금융 입력](#4-ai-서버의-금융-데이터-입력-구조) · [도구](#5-전체-에이전트-도구-목록-및-구현-상태) · [절약 목표](#7-백엔드-절약-목표-기능-구현-상태) · [자동 분류](#9-거래-자동-분류-시스템) · [질문과 알림](#10-맥락-질문-및-알림-시스템) · [테스트](#13-관련-테스트와-실행-결과) · [AI 예시](#부록-a-ai-http-요청과-응답-실측-예시) · [백엔드 예시](#부록-b-백엔드-요청응답-dto-예시)

## 1. 조사 개요 및 요약

**가장 먼저 고칠 곳은 Spring의 AI 호출부다.** 백엔드 `main`과 `dev` 모두 채팅을 POST하자마자 최상위 `text`를 찾는다. 공식 AI `main`과 로컬 작업본 모두 이때 HTTP 202와 접수증을 보낸다. 따라서 AI가 정상 접수해도 현재 Spring 코드는 고정 문장과 `aiAvailable=false`를 반환할 수 있다. 완료된 `result.transfer`에도 도달하지 못한다. 별도로 저장소의 Compose 설정만으로는 새 채팅 핸들러가 활성화되지 않는다. **실제 배포 버전·환경·장애 발생 여부는 UNKNOWN**이다.

| 질문 | 판정 | 핵심 근거와 영향 |
|---|---|---|
| 채팅과 폴링이 이어지는가 | NOT_INTEGRATED | [Spring 호출부](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/coach/client/CoachAiClient.java#L38-L63), [공식 AI 접수부](https://github.com/KAU-DoThis/AI/blob/978c90b94d71678516c9cc323de2e9b3af3bde6b/app/api/v1/jobs.py#L18-L53). 40초 대기는 GET 조회를 대신할 수 없다. 12절 |
| 채팅에서 원장과 절약 데이터를 보는가 | NOT_IMPLEMENTED | Spring `CoachAiRequest`는 블록·나눌 돈만 추가한다. 로컬 채팅에 `transactions`를 더하면 422. 거래 조회 도구도 없다. 4–6절 |
| 소비 분석·절약 목표를 재사용할 수 있는가 | PARTIAL | 분석은 두 브랜치, 목표 생성·조회·취소·확정은 `dev`. 후보와 지난달 기준은 서로 다른 미병합 PR이다. 택시만을 추적하는 목표는 없다. 7–8절 |
| 거래가 자동 분류되어 반영되는가 | NOT_INTEGRATED | CODEF 동기화·블록 반영과 AI 분류 API는 각각 구현됐다. Spring의 분류 POST·Job 조회·결과 반영 경로가 없다. 9절 |
| 분류 실패 시 질문·푸시가 가는가 | NOT_INTEGRATED | AI가 질문 메타데이터를 만든다. 질문 조회·답변과 알림 발송 기반이 각각 PR에 있다. 질문 생성과 발송 호출이 비어 있다. 10절 |
| 거래 질문을 LLM이 쓰는가 | SPEC_ONLY | 기능명세 v2 F-15-2의 요구. 실제 질문 PR은 템플릿이며 채팅 `ask_user`는 별도 경로다. 11절 |

판정 단위는 표시한 버전과 기능이다. **IMPLEMENTED**는 해당 코드에 호출·실행 경로가 있음, **PARTIAL**은 일부 단계만 있음, **NOT_INTEGRATED**는 개별 구현 사이의 연결이 없음, **SPEC_ONLY**는 문서 요구만 확인, **NOT_IMPLEMENTED**는 조사 범위에 구현 없음, **UNKNOWN**은 접근·환경 한계로 확정 불가를 뜻한다. PR에서 IMPLEMENTED여도 기준 브랜치 반영과 배포를 뜻하지 않는다.

## 2. 조사 대상 저장소, 브랜치, 커밋

시작 시 로컬 `git status --short --branch`, `rev-parse HEAD`, 원격 HEAD·브랜치 목록을 확인했다. 요청된 두 GitHub 저장소는 별도의 임시 디렉터리에 복제했다. 두 복제본은 최초 상태가 clean이었다. 기존 체크아웃 전환·병합·커밋·DB 작업은 하지 않았다.

| 기준 | 브랜치와 커밋 | 조사 범위 |
|---|---|---|
| 로컬 AI, 이하 L | `feat/agent-sqs-runtime` · `198cae73a8297c6294249c8a0196d2bb2ab9f9ef` | origin은 `Songssh/fin-test`. 로컬 `main`은 `5ddac7a`. 조사 전 추적 수정 41개, 미추적 파일 33개(`-uall`). 후속 메시지·웹·질문·기억 등 **미커밋 코드 포함**. HEAD만으로 재현 불가 |
| [공식 AI](https://github.com/KAU-DoThis/AI/tree/978c90b94d71678516c9cc323de2e9b3af3bde6b), A | `main` · `978c90b94d71678516c9cc323de2e9b3af3bde6b` | `refactoring-ai-server` `c5347ad`와 app 차이 없음. 원격의 나머지 브랜치도 main에서 도달 가능. 옛 동기 라우터 파일이 남아 있어 실제 등록 기준으로 판정 |
| [Back_end main](https://github.com/KAU-DoThis/Back_end/tree/a22dedad8826f244941a1fde488e62576ec4ca41), M | `main` · `a22dedad8826f244941a1fde488e62576ec4ca41` | [#78](https://github.com/KAU-DoThis/Back_end/pull/78) 시점. 채팅·분석·동기화·반영 있음. 절약 서비스·시더·더치페이는 D와 차이 |
| [Back_end dev](https://github.com/KAU-DoThis/Back_end/tree/7b61c39c7424da28c7b2677e74cf99bc8f32f199), D | `dev` · `7b61c39c7424da28c7b2677e74cf99bc8f32f199` | 원격 기본 브랜치. [#89](https://github.com/KAU-DoThis/Back_end/pull/89) 반영. 백엔드 설명의 기본 기준 |
| [#92](https://github.com/KAU-DoThis/Back_end/pull/92), F | `fix/dev-반영-정리` · `f0848bb996f281f0da96dd263101024dbb8258b9` | open → dev. 직전 달 기준·횟수 목표, 목표형 블록 관리·월간 리포트 |
| [#96](https://github.com/KAU-DoThis/Back_end/pull/96), Q | `feat/맥락-질문` · `e17853051408939b64a5ae146a47a857e7689b74` | open → dev. [Issue #93](https://github.com/KAU-DoThis/Back_end/issues/93), 질문·규칙 |
| [#97](https://github.com/KAU-DoThis/Back_end/pull/97), C | `feat/절약-후보` · `deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76` | open → dev. [Issue #95](https://github.com/KAU-DoThis/Back_end/issues/95), 후보·제외·복구 |
| [#98](https://github.com/KAU-DoThis/Back_end/pull/98), N | `feat/알림` · `43588247965822c8d8656a6323302b8ea28b9600` | open → dev. [Issue #94](https://github.com/KAU-DoThis/Back_end/issues/94), 알림·푸시. D와 분기한 상태 |

**병합 이력 주의점** — [#90](https://github.com/KAU-DoThis/Back_end/pull/90) `feat/20-절약-횟수`(`0bb4730`)는 `feat/20-절약-목표`(현재 `7ef2d25`)에, [#91](https://github.com/KAU-DoThis/Back_end/pull/91) `feat/월간-리포트`(`7f21a4a`)는 횟수 브랜치에 병합됐다. D에 들어간 목표 브랜치 커밋은 `eb69aed`다. 이후 변경은 F와 D의 실제 차이로 확인했다. Q·C·F 각각 D보다 10·7·21커밋 앞서고, N은 D에만 41개, N에만 12개 커밋이 있다. 서로 조합한 코드를 현재 상태로 간주하지 않았다.

**근거 읽는 법** — Python은 별도 표시가 없으면 L 루트, Java는 D의 `src/main/java/com/dothis/fintris/` 아래다. `도메인/service/X.java`는 클래스 X, 같은 도메인의 Controller·DTO·Entity·Repository는 각각 `controller/`·`dto/`·`entity/`·`repository/` 아래 동명 Java 파일이다. 테스트는 `src/test/java/com/dothis/fintris/`의 대응 패키지다. SQL은 `src/main/resources/db/` 기준이다. 파일 뒤 숫자는 조사 당시 줄 번호다.

- AI 문서 [연동 계약](../BACKEND_API.md), [HTTP 예시](../BACKEND_API_EXAMPLES.md), [구조](../ARCHITECTURE.md), [이전 지침](../MIGRATION.md), [워커](../WORKER_PROTOCOL.md), [기억](../memory/README.md)을 실제 라우터·서비스·검증 코드와 대조했다.
- D `docs/FINTRIS_API명세_v4.md:864–975,1070`, `docs/FINTRIS_기능명세서_v2.md:345–366,475–512,522–543`, `docs/FINTRIS_기능명세서.md` 및 [스키마 PR #34](https://github.com/KAU-DoThis/Back_end/pull/34)를 참조했다. 문서의 호출 예시와 TODO는 실행 증거에서 제외했다.
- 백엔드 원격 브랜치 52개 tip의 `src/main/java`에서 `/internal/ai/jobs`, `/internal/v1/classify`, `/internal/ai/coach/room`, `/internal/v1/initial-blocks`, `statusUrl`, `needsQuestion`, `questionOptions`를 검색했다. 유일한 일치는 Q `ContextQuestion.java:54` 주석이다. D·M의 클라이언트·서비스와 관련 PR 변경분을 별도 추적했다.

## 3. 현재 전체 시스템 아키텍처

실선은 해당 코드 내부의 실행 경로, 점선은 누락된 연결 또는 계약 충돌이다. PR별 기능은 독립적으로 읽는다.

```mermaid
flowchart LR
  FE[앱] --> BE[Spring API]
  BE --> DB[(MySQL)]
  BE -->|동기화| CODEF[CODEF]
  BE -->|채팅 POST| AI[FastAPI]
  AI -.->|202를 최종 답변으로 해석| BE
  BE -.->|Job GET 누락| JOB[프로세스 내 JobStore]
  BE -.->|분류 POST 누락| AI
  AI --> JOB
  JOB --> CHAT[Planner와 ToolExecutor]
  JOB --> CL[규칙 및 분류기]
  CHAT --> MODEL[RequestManager]
  CL -->|모델이 필요할 때| MODEL
  MODEL --> QUEUE[작업별 SQS]
  QUEUE --> W[외부 워커]
  W --> R[공용 결과 큐]
  R --> MODEL
  CHAT -->|L 대화 기억| MEM[(SQLite)]
  BE -.->|질문 생성 누락| Q[PR 96 질문과 규칙]
  Q -.->|알림 발행 누락| N[PR 98 알림과 Expo]
```

1. Spring이 사용자 인증, 원장, 집계, 블록과 승인·변경을 소유한다. `global/config/WebConfig.java:12–19`의 공통 경로는 `/api/v1`이다. 아래 Spring 경로는 이 접두사를 생략한다. AI 내부 경로에는 붙이지 않는다.
2. L `app/main.py:13–39`, `core/runtime.py:38–75`, `services/handlers.py:29–71`에서 Job 처리기와 사용자별 채팅 엔진을 구성한다. 분류는 항상 등록하고 방·채팅은 LLM 큐가 있을 때 등록한다. L과 A 모두 단일 Uvicorn worker 구성이다(`Dockerfile` 끝줄). Job·순번·계획·중복 키와 대기 중 질문은 프로세스 메모리에 있다.
3. HTTP Job 하나가 여러 모델 요청을 만들 수 있다. `app/core/model_requests/manager.py:41–114,138–187`은 워커 요청마다 새 `request_id`와 기한을 만들고 pending 등록 후 전송한다. 공용 결과를 요청별로 검증·연결한다. `app/protocols/worker.py:210–220,290 이하`의 task는 `jeff.decide`, `llm.chat`, L의 `web.search`·`web.fetch`다. 외부 클라이언트가 SQS를 폴링하는 구조는 없다.
4. D `deploy/docker-compose.yml:38–40,90–105`의 agent 환경에는 기존 `LLM_PROVIDER`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`가 보인다. A·L의 `app/core/settings.py`는 `LLM_REQUESTS_URL`, `MODEL_REPLIES_URL` 등을 읽는다. 이 Compose만 적용하면 LLM 경로가 비고 방·채팅 접수는 503이다. 일부 큐만 잘못 지정하면 설정 검증에서 기동 실패할 수도 있다. `/health`는 큐·모델 성공을 검사하지 않는다. A `.github/workflows/deploy.yml:1–5` 및 `deploy/agent-deploy.sh:13–46`은 BE Compose의 agent 이미지만 교체할 수 있어 실제 태그와 추가 주입 여부를 별도 확인해야 한다.

## 4. AI 서버의 금융 데이터 입력 구조

### 4.1 Spring이 실제로 만드는 본문

D와 M의 `coach/controller/CoachRoomController.java:22–42`, `coach/service/CoachChatService.java:43–60`, `coach/client/CoachAiRequest.java:10–16`을 추적했다. `GET /coach/room`은 UUID와 고정 인사 중 하나를 서버에서 고른다. `POST /coach/room/messages`만 인증된 userId와 앱의 sessionId·text에 두 목록을 붙인다. `block/service/BlockService.java:63 이하`의 전체 유형 블록, `waitingfund/service/WaitingFundService.java:19–22`의 잔액 양수·생성순 자금이다.

**일반 채팅으로 넘어가는 거래는 0건이다.** 계좌·카드 목록, 거래 기간·페이지·최근 N건, 카테고리 지출 합계, 절약 후보·목표도 보내지 않는다. 블록 DTO에 붙는 목표 금액은 블록 속성이다. `saving_goals`의 목표 지출액과 구별해야 한다.

| 금융 객체 | Spring이 직렬화할 수 있는 필드 | L이 남기는 필드 |
|---|---|---|
| `block/dto/BlockResponse.java:21–43` | blockId, type, name, icon, color, balance, capacity, fillRate, isDefault, targetAmount, startDate, dueDate, dDay, rule, status, statusLabel, statusSubLabel, displayOrder, createdBy, version, categories | 필수 `blockId:int>0, name:str, balance:int`. 선택 `type, status, statusLabel` 문자열, `capacity, targetAmount` 0 이상 정수. categories·rule·version 등은 무시 |
| `waitingfund/dto/WaitingFundResponse.java:11–29` | waitingFundId, source, label, description, amount, originalAmount, createdAt | 필수 `waitingFundId:int>0, amount:int>=0`. 선택 `label, description` 문자열 |

**전송과 보존의 차이** — 고정지출 블록의 `rule.matchCondition`에는 수취처·계좌 식별자·금액 범위가 들어갈 수 있다(D `block/entity/BlockRule.java:15–47`, `BlockResponse.of:59–85`). 전체 BlockResponse를 직렬화하면 이 값도 HTTP 본문을 통과할 수 있다. AI의 BlockContext는 rule을 버리므로 채팅 도구·방 프롬프트에 해당 항목이 노출되지는 않는다. 전송 최소화를 원한다면 Spring에서 필요한 필드만 선택하는 것이 적절하다.

### 4.2 API별 실제 검증

표의 필드명은 외부 JSON 기준이다. `?`는 생략 가능하다. 경로별 본문·접수증·최종 결과는 부록 A에 있다.

| AI 입력 | 필수 / 선택과 제한 | 결과와 실사용 |
|---|---|---|
| POST `/internal/ai/coach/chat` | `userId` 양의 strict int, 공백만으로 구성할 수 없는 `sessionId` 문자열(원형 보존), `text` trim 후 1–8,000자. `requestId?`, `blocks?`·`waitingFunds?` 각 최대 128. L에는 `mood?`와 `moodlets?` 최대 8개. 최상위 추가 필드 금지 | 202 → `result.text, transfer`. `app/schemas/coach_chat.py:18–91`. `transactions` 추가 시 422 확인. 감정은 말투용 |
| POST `/internal/ai/coach/room` | `userId, sessionId, blocks, waitingFunds` 필수. 배열은 빈 값 허용, null·누락 불가. 명시적 길이 상한 없음. `requestId?`, 그 외 무시 | 202 → `greeting`, 서로 다른 `suggestions` 3개. `schemas/coach_room.py:15–80`, `services/coach_room.py:44–75`. ID·자금 설명 제외, 블록 이름·금액·상태 등과 자금 label·amount만 LLM 1회 호출. 방 기록·도구 없음. Spring 미호출 |
| POST `/internal/v1/classify` | `transactions` 1–1,000건, `requestId?, userId?`. 서버의 날짜 범위 제한 없음 | 202 → `result.results[]`. `schemas/classify.py:37–118`. Spring 미호출 |
| POST `/internal/v1/classify/initial` | 같은 행 구조, 1–5,000건. 의도는 첫 3개월 전체, 날짜·연속 3개월 입력 자체를 스키마에서 강제하지 않음 | 202 → `results[]`와 `recurring[]`. `schemas/classify.py:120–172`, `services/classify.py:41–56`. 임의 분할 시 반복 탐지 누락 가능. Spring 미호출 |
| POST `/internal/v1/initial-blocks` | snake_case `request_id` 1–128자, `user.user_id` 양수, `transactions` 필수(빈 배열 허용, 개수·기간 상한 없음). `user.nickname?, accounts?, existing_blocks?, categories?`, 추가 필드 허용 | HTTP 200 `received`. `schemas/initial_blocks.py:13–67`, `api/v1/initial_blocks.py:23–44`. 검증·수신 건수만 돌려준다. 저장·분류·구성안·중복 차단 없음 |
| POST `/internal/v1/agent/events` | `event_id,user_id,event_type,payload`, 이벤트 종류 initial_blocks/chat_message/monthly_report | 202 `EventReceipt`. `api/v1/agent_events.py:20–46`, `models/agent_event.py:9–40`, `agent/chat_manager.py:158–175`. 메모리 수신함·중복 확인. 금융 도구 실행이나 Job 생성으로 이어지지 않음 |

분류의 `TransactionIn`은 `transactionId:int, occurredAt:datetime, amount:int, direction:"OUT" 또는 "IN"`이 필수다. `merchantOrPayee?:str|null`(255), `accountType?:"CARD"|"BANK"|null`, `merchantType?:str|null`(100), `isCanceled?:bool=false`, `isOwnAccountTransfer?:bool=false`가 있다. 음수 허용, 별도 통화·계좌 ID·잔액·카테고리·개인 규칙 필드는 없다. 미지 필드는 버리고 중요 필드 누락 및 미지 키의 이름·건수만 경고한다. 같은 시각을 반환하며 야간은 전달된 시각의 hour를 사용한다.

초기 블록의 거래 행은 `transaction_id` 양수, `occurred_at` 일시, `amount` 양수 정수, `direction` IN/OUT 필수다. `linked_account_id?`(입력 별칭 `account_id`), `merchant_or_payee?, description?`를 받는다. `accounts` 등은 임의 객체 배열이고 별도 카드 스키마가 없다. 두 초기 API는 필드명, 금액 조건, 응답, 실행 목적이 모두 다르다.

### 4.3 스냅샷 수명과 장기 기억

```mermaid
sequenceDiagram
    participant B as Spring 또는 테스트 클라이언트
    participant J as JobManager
    participant A as AgentManager
    participant T as ToolExecutor
    B->>J: 최초 chat 본문과 스냅샷 S1
    J->>A: 최초 body와 ChatInbox
    A->>T: ToolContext에 S1 고정
    alt 작업 중 같은 사용자와 세션의 후속 chat
        B->>J: 추가 text와 선택적 S2
        J->>A: Inbox에 text만 추가
        A->>T: 최신 입력으로 재계획, 여전히 S1 사용
    else ask_user 명시적 답변
        B->>J: questionId와 answer
        J->>A: 동일 실행 재개
        A->>T: S1 사용
    end
    A-->>J: 최종 응답 하나와 최신 제안
    Note over J,T: 종결 뒤 새 Job에서 새 스냅샷 생성
```

- `CoachChatRequest.snapshot():60–68`에서 누락과 null은 모두 `None`, 빈 배열은 `[]`다. `get_blocks`와 `get_waiting_funds`는 각각 `available=false`와 `true`로 구분한다. 모델이 접근하는 재정 정보는 요청에 기초한 도구 결과다. `model_context()`는 감정 정보만 제공한다.
- `app/core/jobs/manager.py:89–153`, `inbox.py:7–35`에서 동작 중인 같은 사용자·세션의 Job은 최초 body를 유지하고 새 메시지의 텍스트만 append한다. 후속 금융 필드는 검증·멱등 비교 대상이지만 기존 컨텍스트에 덮어쓰지 않는다. `/answer`에도 갱신 필드가 없다. 종결 후 새 키로 요청하면 스냅샷을 새로 만든다. 이전 Job 자료가 자동 승계되지 않는다.
- `app/agent/chat_manager.py:100–146`의 `chat`은 사용자 엔진과 방별 대화 이력을 재사용하되 매 실행 `ToolContext(...,request.snapshot())`와 executor를 만든다. `modules/agent/tools.py:116–133`은 컨텍스트 사본만 핸들러에 준다. 최종 사용자·도우미 문장에 금액이 들어가면 이력에 남을 수 있다. 원장이나 도구 원본 전체가 영속적인 사용자 금융 상태로 전환되지는 않는다.
- L `app/agent/chat_manager.py:24–43,137–146,179–236`, `modules/memory/factory.py:9–18`, `service.py:46–119`에서 활성화·경로·LLM 조건 아래 쉬는 사용자 대화(기본 1,800초, 질문·답변 포함)를 요약해 SQLite 벡터 기억으로 보관한다. `modules/agent/contracts.py:78–86`, `planning.py:240`이 `context.recalledMemories`로 자동 제공한다. 기본 사용자 범위 3개, 세션 범위 선택 가능. 기억은 최신 잔액·ID·승인 증거로 쓸 수 없다(`services/coach_chat.py:120–147`).
- 검증 근거는 `tests/chat_addon/test_chat_addon.py:269,305`, `tests/test_job_api.py:88`, `test_chat_followups_api.py:32,80`, `test_chat_admission.py:64`, `test_ask_user.py:63`, `memory/test_chat_memory_api.py:33,83`이다.

## 5. 전체 에이전트 도구 목록 및 구현 상태

**L은 기본 4개, 검색 큐 설정 시 6개다. A는 금융 3개만 등록한다.** L `app/core/runtime.py:38–64`의 `Runtime.start` → `app/tools/fintris_chat.py:82–102`, A `app/core/runtime.py:26` → `app/tools/fintris_chat.py:80 이하`를 대조했다. 채팅 실행 자체에는 LLM 경로가 필요하다.

`PlanningAgent.run/_execute`(`app/modules/agent/planning.py:233–298`)가 DIRECT 또는 PLAN을 선택한다. DIRECT는 도구를 실행하지 않는다. PLAN은 단계별 필수 `tools`와 `optionalTools`만 `SimpleAgent.run_loop`에 허용한다(`simple_agent.py:53–116`). `ToolRegistry`·`ToolExecutor`(`tools.py:60–133`)는 등록·허용·입력을 확인하고 성공이면 `{"ok":true,"data":...}`, 실패면 `{"ok":false,"error":"코드"}`를 준다. 아래 출력은 data 기준이다. 결과 JSON 한도는 기본 32,000자다. L 기본 계획 6단계, 모델 12회, 도구 12회 예산이다.

| Registry 이름·기능 / 구현 위치 | 모델 입력 | 성공 출력·출처 | 등록 / Planner·실행 / 통과 테스트 |
|---|---|---|---|
| `get_blocks` 블록 조회 · `app/tools/fintris_chat.py:29–47` 동명 함수 | `{}`, 추가 키 금지 | `{available:bool,source:"current_request_snapshot",blocks:BlockContext[] 또는 null}`. 최초 요청 | A·L 등록 / 가능 / `tests/test_chat_planning_api.py:53,291`, `chat_addon/test_chat_addon.py:269` |
| `get_waiting_funds` 미배분 자금 조회 · 같은 파일 50–52 | `{}` | `{available:bool,source:"current_request_snapshot",waitingFunds:WaitingFundContext[] 또는 null}`. 최초 요청 | A·L 등록 / 가능 / `test_chat_planning_api.py:53–80`, `test_web_chat.py:50` |
| `propose_block_transfer` 이동 제안 · 같은 파일 13–26,35–42,55–79 | `from_block_id,to_block_id,amount` 서로 다른 양의 ID와 양의 원화 정수, `require_sufficient_balance?:bool=false` | `{status:"PROPOSAL_PREPARED",requiresUserConfirmation:true,transfer:{fromBlockId,toBlockId,amount},fromBlockName,toBlockName}`. 스냅샷에서 ID 유일성, 선택적 잔액 확인. DB 변경 없음 | A·L 등록 / 가능 / `chat_transfer/test_chat_transfer.py:121–186`, `test_job_api.py:88`, `test_agent_live_inputs.py:98` |
| `ask_user` 채팅 질문 · `app/tools/ask_user.py:8–24`, `app/core/jobs/manager.py:168–208` | `question` 1–512자, `options?` 최대 10개, 각 1–256자·중복 금지, `allowFreeText?` 기본 true, false면 선택지 필수 | `{questionId,question,answer}` 또는 `{questionId,question,interruptedBy:"user_message"}`. 현재 Job·사용자 답변 | L 등록 / 실행 중인 소유 Job에서 가능 / `test_ask_user.py:50–212`, `test_chat_admission.py:64–178` |
| `web_search` 공개 검색 · `app/tools/web.py:9–21,34–43` | `{query:str}` 1–256자, 공백만 불가 | `{results:[{url,title?,snippet?,source?,published_at?}],truncated:bool}`. `web.search` 워커 최대 20건 중 5건, snippet 512자로 제한 | L 검색 큐가 있을 때만 등록·가능 / `test_web_chat.py:50,127,180–195` |
| `web_fetch` 공개 페이지 수집 · 같은 파일 23–43 | `{url:str}` 검증된 공개 HTTP(S), 최대 2,048자 | `{url,requested_url,content,title?,content_type?,fetched_at?,truncated:bool}`. `web.fetch` 워커, 본문 6,000자로 제한. URL 차단·페이지 불가 구별 | L 검색 큐가 있을 때만 등록·가능 / `test_web_chat.py:143–174,207–222` |

웹 워커의 원본 스키마는 `app/protocols/worker.py:199–220,269–294`에 있다. 금융 정보·기억의 웹 전송 금지는 `services/coach_chat.py:120–125`의 프롬프트 지침이다. URL 검증과 별개로 모든 검색어에서 민감한 의미를 기계적으로 제거한다고 보장하지 않는다.

| 요청한 유사 기능 | 상태 / 실제 근거 |
|---|---|
| 거래 목록, 기간·카테고리·가맹점 필터, 지출 합산·분석 | AI 도구 **NOT_IMPLEMENTED**. Spring의 월별 조회·집계와 분류용 Python 함수는 별개다. 아래 6절 참고 |
| 절약 후보·목표 조회와 목표 제안, 실제 승인·저장 | AI 도구 **NOT_IMPLEMENTED**. `get_blocks`에서 목표형 블록은 볼 수 있다. 절약 목표, 후보, 거래 분류 저장은 다루지 않는다 |
| 장기 기억 조회 | L 자동 회수는 **IMPLEMENTED**. `MemoryService.recall_for/get` 등은 내부 서비스다. 명시적 Registry 도구·Planner 호출명은 **NOT_IMPLEMENTED** |
| 분류·반복지출 탐지 | AI Job과 서비스 함수는 **IMPLEMENTED**. 채팅 도구로 미등록. 입력 거래를 읽는 `find_recurring`이 Spring DB를 조회하지는 않는다 |

## 6. 거래내역 조회 및 소비 분석 기능

### 6.1 Spring에서 이미 계산하는 값

| 상태 | 경로와 처리 | 코드 근거 |
|---|---|---|
| IMPLEMENTED M·D | `GET /transactions`는 월(기본 이번 달), `linkedAccountId?, blockId?, filter=ALL/NEEDS_REVIEW/PROVISIONAL, page=0, size=30`(1–100)을 받는다. 최신순 날짜 그룹, 요약, 건수, hasNext. 상세 `GET /transactions/{transactionId}`. 임의 시작·종료일, merchant·category 필터는 해당 목록에 없다 | `transaction/controller/TransactionController.java:41–65`, `service/TransactionService.java:116–135`, `repository/TransactionRepository.java:86–122`, `dto/TransactionListResponse.java`·`TransactionResponse.java:20–76` |
| IMPLEMENTED M·D | `GET /analysis/spending?month=yyyy-MM`. 이번 달은 1일~오늘과 지난달 같은 일수(말일 보정), 다른 달은 달력 월 전체와 직전 월 전체를 비교한다. 총액·증감·카테고리별 금액과 건수·가장 많이 늘어난 항목과 시간대·반복지출 제공. 이전 기간 행이 없으면 비교 불가, 현재 행이 없으면 empty | `analysis/controller/AnalysisController.java:22–35` → `service/SpendingAnalysisService.java:44–125,157–175` → `transaction/repository/TransactionRepository.java:124–158` → `analysis/dto/SpendingAnalysisResponse.java:10–44` |
| IMPLEMENTED M·D | 반복 소비는 DELIVERY_DINING, CAFE, SHOPPING, LEISURE, LIVING 중 고정지출 가맹점을 빼고 4회 이상이면서 전체 기간 건수 20% 이상. 별도로 구독 가맹점 2곳 이상, 고정지출 탐지. 가맹점 그룹화는 이 내부 로직에 한정 | `analysis/service/RecurringSpendingFinder.java:21–112`, `transaction/service/RecurringPaymentDetector.java:19–100`, [#72](https://github.com/KAU-DoThis/Back_end/pull/72) |
| PARTIAL | `biggestIncrease.explanation`은 빈도·건당 금액을 비교해 템플릿으로 생성. D `excludedNote`는 null, C에 야근 제외 설명 추가. 명세의 `savingPotential`·AI 설명 호출은 SPEC_ONLY | `SpendingAnalysisService.java:122–145`의 TODO, `AnalysisController.java:28–31`, API v4:901–906, C의 동일 서비스 변경분 |

D `TransactionRepository.sumSpentByCategory`는 `[from,to)`의 OUT, 취소·제외가 아닌 거래를 카테고리별로 합산한다. 더치페이는 `coalesce(d.myShare,t.amount)`, 카테고리는 left join이다. `status=CONFIRMED` 필터는 없다. 미분류도 `UNCLASSIFIED`로 총액에 들어가지만 특정 categoryId 기준액에는 들어가지 않는다. M은 더치페이 내 몫 보정이 없다. **분류 연결 전에는 원장 총액이 맞아도 특정 카테고리 기준액은 0원이거나 과소 집계될 수 있다.** 사용자가 거래를 직접 고친 경우와 `devtools/service/DevDemoService.java:88–91`의 미리 분류된 시연 데이터는 구분해야 한다.

### 6.2 서로 다른 세 가지 반복 계산

- D `block/service/BlockProposalService.java:71–77,141–179`은 3개월 전 월초부터 가져온 출금으로 고정지출을 찾는다. `recent3mAvg`는 오늘에서 3개월 전부터 제외·고정 납부를 뺀 생활비 합을 3으로 나누고 100원 단위로 내린다. `RecurringPaymentDetector.detectInGroup`은 공백 제거 수취처, 중앙값 ±10%, 일자 차이 3일, 서로 다른 달 3개 이상 및 과다 반복 조건을 적용한다.
- L `app/modules/analysis/recurring.py:54–131`은 초기 분류 요청 전체에서 **연속된 달에 한 번씩** 반복된 FIXED 후보를 찾는다. 금액·일자 기준이 비슷해도 Spring과 결과가 같다는 보장은 없다.
- 소비 분석의 REPEAT는 줄일 수 있는 소비의 빈도·비중이다. FIXED나 절약 목표 생성용 기준 지출액과 혼용하지 않는다. Agent가 이 세 결과를 읽는 연결은 없다.

## 7. 백엔드 절약 목표 기능 구현 상태

### 7.1 브랜치별 범위

| 기능 | M | D | 별도 작업 |
|---|---|---|---|
| 소비 분석·월별 집계·반복 소비 | IMPLEMENTED | IMPLEMENTED | C에 맥락 안내 추가 |
| 절약 후보 생성·저장·목록·관심 없음·복구 | SPEC_ONLY | SPEC_ONLY | C IMPLEMENTED. 맥락 원천은 Q와 NOT_INTEGRATED |
| `GET /saving-goals/draft?suggestionId=` 설정 초기 데이터 | SPEC_ONLY | SPEC_ONLY | API v4:869,941–953. F·C에도 전용 핸들러 없음. `/{savingGoalId}`는 숫자 ID 조회 |
| 카테고리 금액 목표 생성·목록·상세·취소 | SPEC_ONLY | IMPLEMENTED | D의 제공 DDL과 엔티티 차이는 아래 참고. C가 후보 상태를 연결 |
| 지난달 기준·횟수 목표 | NOT_IMPLEMENTED | NOT_IMPLEMENTED | F IMPLEMENTED, D와 계산 계약 다름 |
| 진행률·예상액·기간 종료 확정·대기 자금 이동 | SPEC_ONLY | IMPLEMENTED | 연결된 블록으로의 자동 입금은 NOT_IMPLEMENTED. 별도 대기 자금 배분은 구현 |
| 절약 확정 알림 | SPEC_ONLY | SPEC_ONLY | N은 유형·정책만, 발행 연결 NOT_INTEGRATED |
| AI 전용 절약 DTO·제안 카드 | NOT_IMPLEMENTED | NOT_IMPLEMENTED | 조사한 관련 PR도 없음 |

### 7.2 후보를 계산하고 저장하는 곳 — C [#97](https://github.com/KAU-DoThis/Back_end/pull/97)

`saving/controller/SavingSuggestionController.java:23–49` → `service/SavingSuggestionService.java:57–141` → `SavingSuggestionFinder.java:42–133`. `GET /savings/suggestions` 때마다 `TransactionRepository.findSpent`로 이번 달과 앞 3개월 자료를 읽고, 더치페이 내 몫·반복 판정을 이용한다. **규칙과 기간별 통계로 다시 계산하고 DB에도 저장한다.** AI 호출은 없다.

| 분기 | 구현 동작 |
|---|---|
| INCREASED / REPEATED | 이번 달 1일~오늘과 지난달 같은 기간 비교. 6절의 5개 카테고리에서 증가분이 양수인 경우만 채택. 반복 판정을 함께 만족하면 REPEATED. `expectedSaving=max(0,이번 기간−이전 기간)`, `baseAmount`는 이번 기간 합, `baseCount`는 표시 문자열. 전월 0이면 이번 금액 전체가 증가분 |
| DUPLICATE | SUBSCRIPTION에서 공백 제거한 이름이 있는 가맹점이 2곳 이상이면 전체 금액에서 가장 큰 한 가맹점 합을 뺀다. 미분류는 후보에서 빠진다 |
| 조회와 상태 | 예상 절약액 내림차순. 진행 중 목표 카테고리를 건너뛴다. `SavingSuggestionRepository.findAllByUser_IdAndBaseMonth`와 `entity/SavingSuggestion.java:24–82`가 `saving_suggestions(user_id,category_id,base_month)` 유일 키로 행·ID·상태를 유지한다. 새 행 저장 또는 기존 행 갱신. DTO `SavingSuggestionListResponse.java:12–48`는 suggestions와 excluded를 구분 |
| 관심 없음 / 되돌리기 | `PATCH /savings/suggestions/{suggestionId}`에 `{"status":"DISMISSED"}` 또는 `{"status":"PENDING"}`. 이미 GOAL_SET이면 변경 거절. C `SavingGoalService.java:104–108`은 목표 생성 시 내 후보라면 GOAL_SET으로 바꾼다. 후보와 카테고리·월이 같은지 재검증하는 로직은 보이지 않는다 |
| 줄일 수 없는 거래 | C `transaction/entity/Transaction.java:148–156`의 `contextTag`가 `야근` 또는 `OVERTIME`이고 `savingIncluded=false`이면 후보 계산에서 제외. 이번 기간은 제외 내역에 거래 ID로 노출. `PATCH /transactions/{transactionId}/saving-exclusion`은 본문 없이 다시 포함한다(`TransactionController.java:77–83`). 임의 지출을 직접 '불가'로 지정하는 범용 API는 찾지 못했다. 사용자 관심 없음·후보 제외·원장 `excluded`는 서로 다르다 |

C의 제외는 후보 산식에 적용된다. D의 목표 기준·실제 금액 쿼리는 `savingIncluded`나 야근 태그로 줄이지 않는다. 기능명세 v2:543의 건당 평균×줄이는 횟수×기간 환산도 C의 증가분 산식과 다르다.

### 7.3 목표 생성부터 확정·배분까지 — D [#89](https://github.com/KAU-DoThis/Back_end/pull/89)

| 단계 | 구현 및 경계 | 근거(`saving/` 기준) |
|---|---|---|
| 생성 | `POST /saving-goals`. 필수 `categoryId:Long, targetAmount:Long`. 선택 `startDate, endDate`(ISO 날짜), `linkedBlockId, suggestionId`(Long). 기본 오늘 KST부터 `startDate.plusMonths(1).minusDays(1)`. 종료일이 시작일·오늘보다 이르면 거절. 시작일이 과거라도 종료 전이면 가능 | `controller/SavingGoalController.java:24–40`, `dto/SavingGoalCreateRequest.java:9–16`, `service/SavingGoalService.create:55–102` |
| 검증·저장 | 카테고리 존재, 0 ≤ 목표 < 기준, 사용자·카테고리당 ACTIVE 1개. 존재하고 삭제되지 않은 본인 GOAL 블록만 선택 가능. suggestionId는 D에서 저장만 한다. 가맹점·키워드·소비 유형 범위 없음 | `SavingGoalService.java:67–102,180–195`, `repository/SavingGoalRepository.java:12–23`, `entity/SavingGoal.java:28–116`. `activeKey` 유일성과 `@Version` |
| 기준·예상 | 시작 월 직전 달력 3개월의 카테고리 합계 ÷ 3 내림. 데이터 없는 달도 분모에 포함. 예상 `max(0,baseAmount−targetAmount)`. 기간 길이에 따라 기준을 환산하지 않음 | `service/SavingGoalCalculator.java:9–35,66–69`, `SavingGoalService.spent:172–177` → `TransactionRepository.sumSpentByCategory` |
| 목록·상세·진행 | `GET /saving-goals` → `savingGoals[]`, `GET /saving-goals/{savingGoalId}`. 진행 중이면 시작일~min(오늘, 종료일), 시작 전 0, 확정 후 실제액. `progressRate=floor(max(0,spent)×100/targetAmount)`, 100 초과 가능, 목표 0이면 null. 지출 소진율이다 | `SavingGoalService.java:105–123,142–170`, `SavingGoalCalculator.java:38–44`, `dto/SavingGoalResponse.java:11–59`, `SavingGoalListResponse.java:5` |
| 취소 | `DELETE /saving-goals/{savingGoalId}`. 본인 ACTIVE만 CANCELED, activeKey 해제. 목록 제외·이후 상세 404, 확정분 취소 불가 | `SavingGoalService.cancel:125–140,186–195`, `SavingGoal.cancel:96–100` |
| 확정 조건 | 매일 06:30 KST, 종료일이 오늘 전인 ACTIVE를 사용자·종료일별로 묶는다. 동기화 중이거나 연동 계좌 중 종료 다음 날 0시 이후 동기화되지 않은 것이 있으면 연기. 계좌 목록이 비면 allMatch는 참. 분류 Job 완료 여부를 보지 않음 | `service/SavingGoalScheduler.java:19–42`, `SavingGoalConfirmService.java:47–76`. D에서 `@EnableScheduling`은 조건부 `transaction/service/TransactionSyncScheduler.java:14–16`에 있어 두 스케줄러 설정을 함께 확인할 필요 |
| 확정액·이동 | 확정액 `max(0,기준−실제)`. 목표를 초과해도 기준 아래면 절약분 인정. 실제 이동액은 전체 확정액과 기본 생활비 가용 잔액 중 작은 값. 부족하면 비례 배분 후 나머지를 최대 항목에 합산. 양수면 생활비 차감, SAVING 나눌 돈과 `BlockTransfer` 기록. 이동이 0이어도 확정액을 저장할 수 있음 | `SavingGoalConfirmService.confirm:81–140`, `SavingGoalCalculator.scaleDown:46–64`, `SavingGoal.confirm:108–116`. `waiting_funds`·`block_transfers`·`saving_goals` |
| 배분 | `linkedBlockId`는 선호 연결이다. 확정 시 해당 GOAL로 자동 이체하지 않는다. `POST /waiting-funds/{waitingFundId}/allocations`에서 별도로 시뮬레이션·선택적 버전 확인·블록 입금 및 자금 차감. 확정 자금 잔액이 0이면 응답에서 ALLOCATED로 표시 | `waitingfund/controller/WaitingFundController.java:38–46`, `dto/AllocationRequest.java:12–31`, `service/WaitingFundAllocationService.java:45–95`, `SavingGoalService.status:151–158` |

```mermaid
flowchart LR
  S[후보 선택 또는 카테고리 직접 선택] --> U[사용자 금액과 기간 확인]
  U --> G[Spring 목표 검증 후 ACTIVE]
  G -->|기간 중 취소| X[CANCELED]
  G -->|종료 후 동기화 확인| A[실제액과 확정액 계산]
  A --> D[CONFIRMED]
  A -->|이동액 양수| W[생활비 차감 후 SAVING 대기 자금]
  W -->|별도 배분 API| B[선택 블록 입금]
  B -->|대기 자금 소진| V[응답 ALLOCATED]
```

**기준 변경과 DB 차이**

- F `SavingGoalController.java:30–42`, `SavingGoalCreateRequest.java:8–18`, `SavingGoalService.java:54–98`, `SavingGoalCalculator.java:13–54`는 직전 **한 달 전체**의 금액과 횟수를 사용한다. targetCount가 있으면 우선하고, 없으면 targetAmount가 필요하다. 횟수는 0 이상 기준 횟수 미만, 환산액은 `floor(baseAmount×targetCount/baseCount)`다. 두 값을 동시에 보내도 횟수가 우선한다. 최종 확정은 금액 기준이다. 별도 `/goals`는 목표형 블록 관리다.
- D `db/schema.sql:322–340`에는 `SavingGoal`의 `suggestion_id, waiting_fund_id, confirmed_at, active_key, version`과 대응 유일 키가 빠져 있다. 후보 테이블도 472–484행에 주석만 있다. C `db/upgrade/2026-12-01_saving-goals-columns.sql`, `..._saving-suggestions.sql`, `..._saving-exclusion.sql`에 보완 SQL이 있다. F `SavingGoal.java:52–58,80`의 baseCount·targetCount·actualCount는 별도 정합성 확인이 필요하다. `application.yaml:13`·`deploy/docker-compose.yml:29` 기본 validate 환경에서 D DDL만 적용하면 검증 실패 위험이 있다. 실제 DB 상태는 확인하지 않았다.

## 8. 초불이 절약 목표 제안의 구현 가능 범위

### 8.1 택시비를 줄이고 싶다는 요청

**지금 가능한 답변은 범위 확인과 사용자가 직접 준 숫자에 근거한 상담까지다.** 기존 블록 잔액이나 과거 대화만 보고 월평균을 주장할 수 없다. L 분류 실험에서 '카카오택시'는 `TRANSPORT`로 나왔다. `app/modules/classifier/data/merchants.csv:99–106`과 D `category/service/CategorySeeder.java:30–45`에서 같은 코드에 대중교통·기차 등도 들어간다. `SavingGoalResponse.CategoryItem`의 예시 이름 '택시'는 실제 시드 '교통'과 다르다. C의 5개 추천 범위에도 교통이 없다.

| 방안 | 재사용과 장점 | 필요한 변경·한계 |
|---|---|---|
| C의 기존 후보 사용 | 기준일, categoryId·suggestionId, 제외 여부, 추천 이유를 Spring이 관리. 채팅 설명과 앱 목록을 맞추기 쉽다 | C가 미병합이고 택시는 미포함. 후보 금액을 그대로 목표 기준액으로 쓰면 안 된다. GET에도 저장 효과가 있어 매 메시지마다 부를 필요가 없다 |
| **사용자 요청 카테고리의 집계 사용** | D의 `sumSpentByCategory`와 `SavingGoalCalculator` 재사용. 후보가 없어도 suggestionId 없이 목표 생성 가능 | Spring이 집계와 범위·기준일·진행 중 목표 여부를 전달해야 한다. '교통 전체를 줄일까요, 택시만 따로 볼까요?'를 먼저 확인 |
| AI에 원장 전달 후 직접 분석 | 특정 가맹점·키워드 예외를 유연하게 탐색할 수 있다 | 현재 입력·도구 모두 없음. 개인 정보, 토큰, 페이지 누락, 이중 계산, 제외·부분취소·더치페이 오차가 크다. 택시 전용 목표의 진행·정산 범위도 따로 필요하다 |

가령 **직전 세 달의 확정된 동일 범위** 지출이 78,000원·90,000원·84,000원이라면 D 기준은 84,000원이다. 42,000원으로 설정할 때 예상액은 42,000원이다. 이는 가상 계산이다. 교통 자료뿐이면 '교통비'로 표시하고 택시 단독 수치로 바꾸지 않는다. 또 '이번 달'은 기본 기간인 오늘부터 한 달과 다르다. 월초·월말을 명시하고 이미 42,000원을 넘겼다면 그 사실을 먼저 알려야 한다. D의 생성 검증은 이미 쓴 돈보다 작은 목표를 별도로 막지 않는다.

### 8.2 제안과 승인 분리

- **기존 구조** — L `app/services/coach_chat.py:48–117`이 최신 입력 버전의 유효한 이동 도구 결과만 취합한다. 마지막 거절·서로 다른 복수 제안은 transfer가 null이다. `schemas/coach_chat.py:71–91`은 `text, transfer`만 허용한다. D `CoachAiResponse.java:6–12`도 그 두 필드만 읽는다. `CoachMessageResponse.java:6–10`의 `Object card`는 재사용 여지가 있지만 `CoachChatService.propose:64–76`는 이동만 처리한다.
- **재사용** — D `coach/service/CoachProposalService.java:51–103,141–166`은 시뮬레이션, 제안 저장, 10분 만료, 소유자·상태·블록 버전 검증, 수락 시 변경을 분리한다. `CoachProposalController.java:24–71`에는 생성·조회·수락·거절·되돌리기가 있다. 이동 전용 from/to/amount와 이체 취소 로직을 절약 목표에 대입하면 의미가 달라진다.
- **최소 변경 제안** — 첫 버전은 Spring이 이미 계산한 한정된 통계 또는 후보와 기준 기간, categoryId, 기존 활성 여부를 선택적으로 채팅에 포함한다. 해당 값만 모델에 안전하게 제공할 수 있다면 별도 소비 분석 도구는 0개로 시작할 수 있다. 스냅샷 필드를 늘릴 때 DTO, `snapshot()`, 모델 노출 경로를 함께 합의한다. 필요 시 읽기 도구 하나로 제한한다. 원장 원격 조회나 AI 전용 후보 저장 API는 선행 조건이 아니다.
- **카드가 필요할 때** — AI가 직접 만든 새 아이디어는 후보 ID를 발급하지 않고 초안으로만 취급한다. 검증 가능한 구조가 필요하면 제안 도구 하나(가칭 `propose_saving_goal`)와 선택 응답 필드를 정의하거나, 기존 후보 선택을 Spring이 카드로 변환한다. AI·BE DTO와 FE 카드 타입의 변경이 필요하다. 대화 텍스트 파싱으로 실행하지 않는다. 블록 이동과 달리 카드 확정 시 기존 `POST /saving-goals`를 재사용할 수 있다. 저장된 제안 이력·만료가 별도로 필요해질 때만 독립 리소스를 검토한다.
- **금액 권한** — AI는 사용자의 의도·범위·초안 금액을 설명한다. FE는 대상, 기준 기간과 산식, 이미 쓴 금액, 목표 지출, 예상 절약액, 날짜·연결 블록을 보여주고 명시적 승인만 보낸다. Spring이 승인 시 분류 완전성, 소유권, 기준과 목표 유효성, 최신 예상액·중복·기간을 재검증한다. 미리보기와 달라지면 재확인을 권장한다. 현행 D는 기준액을 서버에서 계산하나 미리보기 차이를 비교하는 계약은 없다.
- **백엔드 변경 없이 가능한 선** — L 단독 상담·데모, D가 제공하는 분석/목표 화면에서 사용자가 직접 목표 생성. 현행 Spring 채팅을 통한 실제 AI 답변·원장 기반 수치·자동 카드 노출은 폴링과 데이터 계약 변경이 선행되어야 한다.

## 9. 거래 자동 분류 시스템

### 9.1 Spring의 실제 수집 경로

```mermaid
flowchart TD
  A[계좌와 카드 등록] --> B[첫 수동 또는 예약 동기화]
  B --> H[기본 최근 3개월]
  I[이후 동기화] --> J[마지막 동기화 하루 전부터]
  H --> K[CODEF 조회 및 중복 판정]
  J --> K
  K --> DB[(신규 거래 저장 및 취소 갱신)]
  DB --> CK[체크카드 중복 은행 출금 제외]
  CK --> R[동기화 대상 출금 재조정]
  R --> P{블록 확정 이후이며 유효한 출금인가}
  P -->|예| T[고정 조건 → 카테고리 → 기본 블록]
  P -->|아니오| X[미차감 또는 기존 차감 복구]
  DB -.->|미연결| AI[일반 또는 초기 분류 Job]
  AI -.->|결과 적용 누락| F[카테고리와 질문 결정]
  F -.->|재조정 필요| T
```

1. D `account/controller/LinkedAccountController.java:47 이하` → `account/service/LinkedAccountService.java:134–143`은 계좌·카드 등록을 저장한다. 등록 직후 AI 일괄 분류를 실행하는 호출이 없다. 신규 결제 시점의 실시간 webhook 경로도 조사한 코드에는 없다. 수집은 `POST /linked-accounts/sync`와 예약 작업이 담당한다.
2. `transaction/controller/TransactionSyncController.java:19–35` 및 `service/ManualSyncService.java:44–99`는 사용자별 중복 실행 방지, 최근 1시간 이내면 SKIPPED, 수동 비동기 실행, `GET /linked-accounts/sync-status`를 지원한다. `SyncStateRegistry`의 IDLE/IN_PROGRESS/DONE/FAILED 등은 CODEF 상태다. `TransactionSyncScheduler.java:14–27`의 기본 스케줄은 KST 06·13·20시다. 이 폴링에는 AI jobId가 없다.
3. `transaction/service/TransactionSyncService.syncUser:69–114`는 은행별, 카드사별로 호출하며 실패를 분리한다. `syncAccount:203–233`은 최초 오늘−3개월부터 오늘, 이후 lastSyncedAt 날짜−1일부터 조회한다. `syncCardInstitution:161–199`은 같은 카드사 중 하나라도 첫 조회면 3개월, 아니면 가장 오래된 시각 기준이다. `codef/client/CodefBankTransactionClient.fetchTransactions:29`, `CodefCardApprovalClient.fetchApprovals:29,71`에서 은행 내역·카드 가맹점과 업종을 받는다. 사용자가 요청한 원장 전체의 채팅 전달과는 무관하다.
4. `TransactionSyncService.java:246–325,350–403`은 은행의 계좌 ID·초 단위 시각·금액·desc3, 카드의 기관·승인번호·시각(승인번호가 없으면 카드·시각·금액·가맹점)으로 해시 키를 만든다. 동일 응답 내 중복에 순번을 붙이고 기존 키를 조회한다. `db/schema.sql:238–267`의 `UNIQUE(user_id,external_key)`도 적용한다. 카드 거절을 건너뛰고 취소·부분취소는 기존 행을 갱신한다. [#37](https://github.com/KAU-DoThis/Back_end/pull/37) 설명과 현재 은행 키가 달라 코드 기준으로 기재했다.
5. 새 CODEF 행은 `toEntity:275–287`와 `toCardEntity:389–403`에서 **CONFIRMED이면서 category와 classifiedBy가 null**일 수 있다. `Transaction.java:73–102`에 category·confidence·contextTag·classifiedBy·excluded·block·blockAmount가 존재한다. `classify_stage`는 SQL에만 있고 엔티티에 매핑되지 않는다. 미분류 인덱스·재분류 주석은 있으나 해당 행을 골라 분류 Job을 재제출하는 경로가 없다. `TransactionResponse.java:72–76`의 categoryUncertain도 category 존재·AUTO·confidence < 0.7 조건이라 미분류 전체를 포착하지 않는다.
6. `CheckCardDuplicateMatcher.java:22–84`가 같은 날짜·금액의 은행 출금과 카드 승인을 1분 이내 매칭한다. 자정 거래는 유일 후보 조건을 적용한다. 은행 쪽을 제외한 뒤 `TransactionSyncService.java:125–156`이 동기화 범위와 블록 확정 시각 중 늦은 시점부터 출금을 거래별로 조정한다. 충돌 시 최대 3회 시도, D는 변경된 더치페이도 재계산한다. 본인 계좌 간 이체 자동 판정은 `TransactionRepository.java:100–101`에 TODO다.

### 9.2 블록과 미확정 거래

`transaction/service/BlockReflectionService.java:19–25` → `BlockReflector.java:34–101` → `BlockTargetResolver.java:26–91` 순이다. [#53](https://github.com/KAU-DoThis/Back_end/pull/53)과 실제 코드를 비교했다.

- `blocksConfirmedAt`이 있고 그 시각 이상인 OUT, 취소·제외가 아닌 거래를 대상으로 한다. 거래의 `NEEDS_REVIEW` 여부를 보지 않는다. 첫 연동으로 가져온 과거 거래 중 확정 전 건은 차감하지 않는다.
- FIXED 수취처·금액·납부일·선택 계좌가 맞으면 우선하고, 다음은 카테고리 연결 블록, 마지막은 기본 생활비다. 미분류라도 조건이 맞으면 FIXED 또는 생활비로 간다. 대상이 없으면 미반영이다. 질문 전용 임시 블록은 없다. 차감은 `min(잔액,거래액)`이고 실제 차감액을 blockAmount에 기록한다. 해당 경로에 부족분을 나눌 돈에서 자동 보충하는 로직은 없다([Issue #59](https://github.com/KAU-DoThis/Back_end/issues/59)).
- 동기화의 `needsReconcile`은 반영 유무와 대상 여부 차이 또는 차감액 초과만 확인한다. **카테고리만 달라진 경우에는 이것만 재호출해도 기존 블록이 바뀌지 않을 수 있다.** D `TransactionService.changeCategory:73–79`처럼 `reconcile`을 명시적으로 호출해야 이전 실제 차감액을 복구하고 새 대상에 반영할 수 있다.
- `PATCH /transactions/{transactionId}/category` 본문은 `{"categoryId":4}`. 소유자·카테고리 확인 후 `Transaction.changeCategoryByUser:131–134`가 USER로 바꾼다. status 확정과 미래 규칙 저장은 이 메서드에 없다. `PATCH /transactions/{id}/review`는 NEEDS_REVIEW만 KEEP으로 확정하거나 삭제하고 CODEF 삭제는 거절한다(`TransactionService.java:85–103`). `ManualTransactionService.java:65–85`의 수동 입력도 별도 경로다.
- Q의 카테고리 답변은 USER 변경·확정·재반영까지 수행한다. D·M에서 AI 결과를 저장·확정하는 코드, 사용자 분류 규칙의 자동 적용 코드는 **NOT_INTEGRATED**다.

### 9.3 AI 실제 실행 순서

`app/api/v1/jobs.py:48–60` → `app/services/handlers.py:51–63` → `services/classify.py:18–56` → `modules/classifier/pipeline.py:69–160`. 일반·초기 모두 같은 분류기로 입력 순서대로 처리한다. 매 16건에서 제어권을 양보한다. Jeff와 sLM이 필요한 건별로 기다리므로 대량 입력 허용량이 기한 내 완료를 보증하지 않는다.

```mermaid
flowchart TD
  A[거래 한 건] --> B{본인 이체 또는 입금·음수인가}
  B -->|예| E[소비 제외]
  B -->|아니오| C[정규화 및 이름 유무]
  C -->|이름 없음| T{BANK인가}
  C -->|이름 있음| D{카드대금·현금·저축 등 제외 규칙}
  D -->|해당| E
  D -->|그 외| G{간편결제 단독 또는 사전·퍼지 결과}
  G -->|품목 불명| Q[UNKNOWN_ITEM]
  G -->|분류 적중| F[카테고리와 점수]
  G -->|미적중| K{BANK인가}
  K -->|예| M[개인 송금 금액 규칙]
  T -->|예| M
  T -->|아니오| L[LOW_CONFIDENCE]
  K -->|아니오| J{Jeff 경로}
  J -->|ask 또는 응답 실패| L
  J -->|slm 또는 Jeff 미설정| S{sLM 유효 코드}
  S -->|예| F
  S -->|아니오| L
  F --> W[신뢰도 후 야간 조건 확인]
```

| 순서 | 실제 분기와 수치 | 근거(`app/modules/classifier/` 기준) |
|---|---|---|
| 1 | 본인 계좌 이체부터 SELF_TRANSFER, stage 1, 신뢰 1, 제외. 그다음 IN 또는 음수는 코드 null, stage 1, 0.95, 제외. 정규화는 NFKC·소문자·법인 표기·지점명 등 처리. 이름이 비면 은행 송금 규칙 또는 즉시 LOW_CONFIDENCE | `pipeline.py:92–101`, `normalize.py:15–36` |
| 2 | CARD가 아닌 카드대금, 현금 인출, BANK 적금·학자금 등은 제외. PG 단독이면 UNKNOWN_ITEM. 상품 단서가 있으면 사전으로 진행 | `pipeline.py:102–110`, `rules.py:27–72` |
| 3 | `data/merchants.csv`의 긴 키워드 우선 contains/suffix와 짧은 영문 경계 검사. 정확 규칙 적중 stage 1, 0.9. 다음은 3자 이상 브랜드 자모 LCS 기반 퍼지, 기본 90점 이상, stage 2, `0.85×score/100`. 오픈마켓 키워드는 두 단계 모두 품목 질문으로 전환 | `dictionary.py:42–136`, `pipeline.py:112–119`. 기능명세 v2:366의 rapidfuzz·3단 임베딩은 해당 실행 경로에 없음. 기억 벡터와 무관 |
| 4 | 남은 BANK 출금은 10,000원 이상 PERSONAL_TRANSFER, 미만 ETC·stage 1·0.95. 이름이 없어도 은행은 이 분기. 여기까지의 명시적 질문은 모델을 거치지 않음 | `pipeline.py:121,138–145` |
| 5 | 남은 미판정 건만 Jeff에 `jeff.decide`. 이름·금액·방향·계좌 유형(미제공 시 CARD)·시각을 주고 ask 확률 ≥ 0.2이면 질문 경로. Jeff가 아예 없으면 sLM 직행, 켜진 Jeff 오류·휴식 중이면 sLM을 건너뜀 | `jeff_stage.py:12–46`, `pipeline.py:123–135`. Jeff는 카테고리·질문 문장 생성기가 아니다 |
| 6 | `slm` 경로에서 설정된 `llm.chat`만 가맹점명과 업종을 받아 허용 EXPENSE 코드 또는 미판정을 구조화해 반환한다. 성공 stage 4, 0.75 고정. 이름·업종 키의 프로세스 캐시(미판정 포함, 5,000 한도). 실패·미설정·잘못된 코드면 미판정으로 복귀 | `slm_stage.py:12–61`, `app/services/classification_prompt.py`. `merchantType`을 안 쓴다는 스키마 주석과 달리 sLM에서 사용 |
| 7 | 명시적 질문 우선, 없으면 confidence < 기본 0.7에 LOW_CONFIDENCE. 질문이 없고 DELIVERY_DINING의 시각이 22:00–04:59이면 LATE_NIGHT_FOOD. 신뢰도는 소수 셋째 자리까지 반환. 저신뢰 추정 코드가 남을 수도 있다 | `pipeline.py:24–39,69–90,148–160`. 질문 여부와 status를 별개로 처리 |
| 8 | 초기만 `find_recurring` 실행. 유효 양수 OUT을 브랜드 또는 정규화 이름으로 묶고 중앙값 ±10%, 연속 월 3회 이상·월 1회·일자 ±3일 등으로 탐지. `quiet_recurring`이 포함 거래의 질문 플래그·유형·선택지만 지운다. 상태·코드는 유지 | `app/modules/analysis/recurring.py:54–131`, `services/classify.py:41–56`, `tests/test_classify_endpoints.py:111–159`. NEEDS_REVIEW인데 질문이 없을 수도 있다 |

**예외와 지원 범위** — `isCanceled=true`만으로 일반 `_decide`가 중단되지는 않는다. 양수 취소 건에서 질문이 나온 사례를 재현했다. 초기 반복 탐지에서는 취소를 제외한다. 취소·중복 제외 여부를 Spring에서 유지해야 한다. `app/modules/classifier/categories.py:21–50`와 D `category/service/CategorySeeder.java:30–45`는 기본 지출 12개·이체 4개 코드가 대응한다. `GET /internal/v1/categories`와 D `GET /categories`는 조회용이다. 사용자별 카테고리 생성·규칙 입력·답변 학습을 AI 분류에 주입하는 계약은 없다. `userId`는 Job 범위에 쓰이고 `Services.classify`가 분류기에 넘기는 것은 거래 배열이다.

## 10. 맥락 질문 및 알림 시스템

### 10.1 누가 질문을 결정하고 무엇을 반환하는가

아래는 L TestClient에 가상 거래를 입력하고 모델 큐를 끈 결과다. `app/modules/classifier/pipeline.py:33–39,69–90,153–160`의 규칙과 일치한다. 모든 행은 `classifiedBy=AUTO`를 반환한다. `ClassificationOut`에는 질문 **문장 필드가 없다**.

| 예시 | categoryCode · confidence · status | needsQuestion=true일 때 questionType | questionOptions 순서 |
|---|---|---|---|
| 카드 네이버페이 38,000원, 품목 단서 없음 | null · 0 · NEEDS_REVIEW | UNKNOWN_ITEM | LIVING, FOOD, SHOPPING, ETC, DUTCH_PAY |
| 23시 배달의민족 | DELIVERY_DINING · 0.9 · CONFIRMED | LATE_NIGHT_FOOD | 야근, 약속, 그냥 |
| BANK 수취처 없음, 38,000원 OUT | null · 0 · NEEDS_REVIEW | PERSONAL_TRANSFER | DUTCH_PAY, GIFT, LOAN_OUT, ETC |
| 미등록 카드 가맹점, 모델 없음 | null · 0 · NEEDS_REVIEW | LOW_CONFIDENCE | FOOD, LIVING, SHOPPING, ETC. 추정 코드가 있으면 앞에 두고 중복 제거 |

예외로 9,000원 사전 미일치 은행 출금은 ETC·0.95, 질문 없음이다. 같은 네이버페이 예시에 `isCanceled=true`를 주어도 UNKNOWN_ITEM이 나왔다. 네이버페이에 실제 매장 단서가 있거나 은행 거래라도 사전에서 먼저 분류되면 분기가 달라질 수 있다. '직접 적기'는 옵션 목록에 들어가지 않는다. 자동 분류 실패와 맥락 질문은 일대일 관계가 아니다.

### 10.2 Q에서 가능한 작업과 빠진 작업

| 단계 | 판정과 실제 동작 | 근거 |
|---|---|---|
| 질문 생성 | **NOT_INTEGRATED**. Spring이 `needsQuestion`을 읽어 `ContextQuestion`을 생성·저장하는 호출이 없다. `questionOptions`는 Q 엔티티 주석에 등장한다. `questionType` 열·enum이 있다는 사실로 AI 응답 역직렬화를 추정할 수 없다 | [Issue #48](https://github.com/KAU-DoThis/Back_end/issues/48), Q `contextquestion/entity/ContextQuestion.java:31–69`, `repository/ContextQuestionRepository.java:13–28`, D `schema.sql:362–381` |
| DB·중복·재시작 | D에 `context_questions` DDL, Q에 JPA 매핑이 있다. user·transaction·type·options JSON·status·sentAt·answerTag·answeredAt. 거래당 유일 키, `existsByTransactionId` 선언이 있지만 생성자의 중복 처리 경로는 없다. 저장된 미답변 행은 영속 DB에서 재조회 가능하다. 재시작 실험은 UNKNOWN | `schema.sql:363–381`, Q `ContextQuestion.java:46–86`, `QuestionStatus.java:5–12`. PENDING/SENT가 open, ANSWERED/EXPIRED는 닫힘. 7일 주석·expire 메서드는 있으나 주기적 만료 호출은 미확인 |
| 목록·문장 | **IMPLEMENTED Q**. `GET /context-questions?status=PENDING`은 SENT도 포함해 최근 거래순. `GET /transactions`의 pendingQuestion은 최근 미응답 한 건. 저장된 코드 목록을 tag·label로 변환, 카테고리 이름이 없으면 tag 그대로 사용. 문장은 조회 시 날짜·금액·가맹점·유형으로 조합 | Q `controller/ContextQuestionController.java:31–39`, `service/ContextQuestionService.java:46–58,116–132`, `ContextQuestionText.java:24–57,99–110`, `transaction/service/TransactionService.java:141–150` |
| 답변 | **IMPLEMENTED Q**. `POST /context-questions/{questionId}/answer`에 `{"tag":"LIVING"}`. 소유권, open 상태, options 포함 검증. 닫힌 질문은 409. `allowFreeText=false`. 야간은 `tagContext`만, 나머지는 code→Category 조회 후 USER로 변경, `confirmReview` 및 `BlockReflector.reconcile`. 질문에 태그·시각·ANSWERED 저장, 결과 문구·거래·규칙 제안 반환 | Q `ContextQuestionController.java:41–49`, `dto/ContextAnswerRequest.java:7–9`, `ContextAnswerResponse.java:7–19`, `ContextQuestionService.answer:64–96`, `ContextQuestionText.java:61–79`. JPA 변경 감지 경로 |
| 규칙 제안·저장 | **IMPLEMENTED Q**. 같은 사용자의 동일 유형·조건·답인 이전 질문이 있고 기존 규칙이 없으면 두 번째부터 제안. 개인 송금은 수취인, 나머지는 가맹점+시간대. 이름이 없으면 제안 불가. 수락 시 `POST /context-rules`에 `{"questionId":56}`. 답한 질문에서 분류 카테고리 또는 야간 태그를 복사한다. `GET /context-rules`, `DELETE /context-rules/{ruleId}` 지원 | Q `ContextQuestionService.suggestRule:100–113`, `entity/RuleMatch.java:7–19`, `controller/ContextRuleController.java:24–46`, `service/ContextRuleService.java:32–77`, `ContextRuleRepository.java:10–17`, `ContextRule.java:26–54` → `context_rules`(`schema.sql:348–360`) |
| 다음 질문 생략 | **PARTIAL**. 규칙이 있으면 같은 규칙의 제안은 생략한다. 신규 거래에 규칙을 적용해 RULE로 확정하거나 질문 생성을 생략하는 처리기는 발견되지 않았다. Q와 C가 연결돼야 야근 답변→후보 제외도 이어진다 | Q `ContextRuleService`, `ContextQuestionService:105–113`, D `transaction/entity/ClassifiedBy.java:3–7`, C `Transaction.isSavingExcluded` |
| 해결 전 차감 | **IMPLEMENTED**인 현행 반영 규칙은 질문 상태와 독립적이다. 9.2절과 같이 고정 조건·카테고리·기본 블록으로 처리할 수 있다. Q의 야간 태그 답은 재차감하지 않는다 | `BlockReflector.shouldReflect:34–38`, Q `ContextQuestionService:80–91` |

**동시성 주의** — 거래 유일 키는 질문 행의 중복을 제약한다. 두 푸시 발행이나 동시에 들어온 답변의 한 번 처리까지 증명하지 않는다. Q의 `ContextQuestion`에는 명시적 `@Version`이 없고 답변 전 open 확인은 순차 재요청 방어다. 동시 처리 및 수동 분류로 질문이 불필요해졌을 때의 종료 정책은 추가 검증 대상이다.

**시간대 경계** — AI `pipeline.py:148–150`은 05:00부터 야간 음식 질문을 만들지 않는다. Q `RuleMatch.of:10–18`가 쓰는 Spring `analysis/service/TimeSlot.java:20–31`은 05:00–05:59도 NIGHT로 본다. 맥락 규칙을 분류 전에 적용할 경우 이 구간까지 같은 질문 규칙을 적용할지 정해야 한다.

### 10.3 N 알림 기반

- N `notification/service/NotificationService.notify:44–53`은 `notifications`에 저장하고 `NotificationCreated`를 발행한다. `notification/entity/Notification.java:25–50`의 refId에 대상 ID를 담을 수 있다. `controller/NotificationController.java:21–45`가 `GET /notifications` 및 `PATCH /notifications/{notificationId}/read`를 제공한다. 앱 내 목록 저장과 푸시 성공은 별개다.
- `push/PushEventListener.java:17–20`이 커밋 후 `PushDispatcher.dispatch:42–101`로 넘긴다. `PushPolicy.java:15–62,79–85`가 활성화·유형·조용한 시간·하루 5건·질문 빈도(하루 3건 모드 또는 21시 전 보류 등)·표시 정책을 판단한다. 긴급 유형은 한도 분기보다 먼저 처리한다. `ExpoPushClient.send:40–50`, `notification_logs`, 무효 토큰 제거, SENT/FAILED/SKIPPED/HELD 상태가 있다. `HeldPushScheduler.java:21–31`은 최근 24시간 HELD를 10분마다 다시 판단한다.
- `NotificationSettingController.java:20–35`의 GET/PUT `/notifications/settings`와 `PushTokenController.java:21–37`의 POST `/push-tokens`, DELETE `/push-tokens/{token}`가 `notification_settings`, `push_tokens`를 관리한다. 관련 SQL은 N `db/upgrade/2026-11-24_notification*.sql`이다.
- **실제 연결된 발행원**은 N `transaction/service/ManualSyncService.java:86–90` → `notification/service/BurnRateDetector.java:44–92`의 BURN_RATE다. `NotificationType.java:10,17`에 CONTEXT_QUESTION·SAVING_CONFIRMED가 있지만 이 둘을 발행하는 호출은 없다. D `SavingGoalConfirmService.java:140`도 TODO다. Q의 질문 상태를 N이 SENT로 바꾸는 연결도 없다. N의 푸시 한도는 AI 질문 생성 수 제한이 아니다.

### 10.4 두 질문 시스템을 섞지 않는 방법

| 항목 | L 채팅 `ask_user` | 거래 맥락 Q |
|---|---|---|
| 발생·식별 | 모델의 도구 호출, Job 안의 문자열 questionId | 분류 메타데이터로 생성해야 할 거래별 DB 행, Long questionId |
| 질문·선택지 | LLM 인자, 문자열 최대 10개, 자유 답변 설정 | Spring 템플릿과 기존 options JSON, tag·label, 선택 답변만 |
| 상태·재시작 | waiting_for_user, 메모리 Future, 기본 300초. 재시작 시 소실 | PENDING/SENT 등 DB 상태. 이미 저장된 질문은 DB 유지 시 재조회 가능 |
| 답변 효과 | `/internal/ai/jobs/{jobId}/answer`로 같은 대화 재개. 승인이나 원장 수정 없음 | `/api/v1/context-questions/{questionId}/answer`로 태그·카테고리·블록 반영 |
| 연결 | Spring에 중계 경로 없음 | Q에서 조회·답변 가능. 생성·푸시 연결 없음 |

## 11. LLM 질문 문장 생성 기능

**명세와 코드** — 기능명세 v2:489–493은 sLM 질문 작성·자유 답변 태깅·규칙 생략을 요구한다. 현재 `SlmStage.category`의 JSON Schema는 `category_code` 하나다. `ClassificationOut`은 유형·선택지만 내보내며 `ContextQuestionText.text`는 고정 문구를 쓴다. 채팅 질문 생성은 L에 구현되어 있지만 분류 서비스에서 호출되지 않는다. 별도 거래 질문 생성 서비스·Job은 **NOT_IMPLEMENTED**다.

| 선택안 | 이점 | 현재 코드에서의 비용·실패 영향 |
|---|---|---|
| 분류 안에서 `llm.chat`로 문장도 생성 | 동일 Job과 `Services.request`를 사용. Spring 호출 횟수가 늘지 않는다 | 규칙만으로 결론이 난 거래에도 모델 비용이 생긴다. 초기 최대 5,000건 순차 처리, 반복 질문 제거 전 생성 시 낭비. BE의 기존 규칙·중복·알림 정책을 모른다. 문장 실패가 분류 전체를 실패시키지 않도록 별도 예외 처리가 필요하다. 결과 DTO·BE 소비부 변경도 필요 |
| 분류 후 별도 서비스 또는 Job | Spring이 취소·반복·기존 규칙·중복·빈도·초기 이력을 먼저 걸러 실제 질문만 생성한다. 문장 실패가 분류 확정을 막지 않는다 | 입력·결과 계약, 상태 조회, 늦은 결과·중복 발행 제어가 추가된다. 텍스트는 현재 Q 엔티티에 없다. 앱과 푸시에서 문구를 일치시킬 저장·캐시 정책이 필요하다 |

**제안 순서** — 먼저 Q 템플릿만으로 질문 저장·답변과 N 알림을 끝까지 연결한다. 이후 문체 개선이 필요하면 실제 신규 질문으로 선별된 건만 별도 생성한다. 기존 `JobManager.register`, `Services.bind/request`, `llm.chat`과 공용 응답 소비자를 재사용할 수 있다. 새 SQS 큐는 필수 조건이 아니다. 신규 서비스 종류 등록과 BE 호출 계약은 추가해야 한다. 유형·선택지·금액·정답은 모델이 바꾸지 못하도록 고정하고 원문 적요·개인 수취인 등은 보내지 않는다. 실패·지연 시 한 번만 템플릿을 표시하고 답변 완료 후 도착한 결과는 폐기한다.

다음은 **제안 흐름**이다. 점선 단계는 미구현 연결이다.

```mermaid
flowchart TD
  T[신규 거래 저장] -.-> C[분류 Job 접수와 조회]
  C -.-> V[Spring에서 거래와 최신 상태 대조]
  V --> R{사용자 수정 또는 기존 규칙이 있는가}
  R -->|예| S[기존 결정 우선]
  R -->|아니오| A[분류 결과와 블록 재조정]
  A --> B{유효한 신규 질문인가}
  B -->|아니오| E[종료]
  B -.->|예| Q[거래당 한 질문 확보]
  Q --> M[기본 템플릿 또는 선택적 문장 생성]
  M -.-> N[앱 알림 한 번 저장 및 푸시 정책 적용]
  N --> U[사용자 답변]
  U --> D[태그 또는 카테고리 확정 및 규칙 제안]
```

## 12. 백엔드와 AI 서버의 API 계약 불일치

### 12.1 폴링 전환 확인

[Spring M 호출부](https://github.com/KAU-DoThis/Back_end/blob/a22dedad8826f244941a1fde488e62576ec4ca41/src/main/java/com/dothis/fintris/coach/client/CoachAiClient.java#L21-L60)와 [D 호출부](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/coach/client/CoachAiClient.java#L21-L64)의 `coach/` 차이는 예외 로그 처리뿐이다. [#55](https://github.com/KAU-DoThis/Back_end/pull/55)의 채팅·카드, [#73](https://github.com/KAU-DoThis/Back_end/pull/73)의 내부 토큰, [#75](https://github.com/KAU-DoThis/Back_end/pull/75)의 40초 대기는 확인했다. 이 변경에 202 후속 처리는 없다.

A에 `app/api/v1/coach_chat.py:26–33`의 동기 라우터 빌더가 남아 있고 Spring 주석도 이 파일을 가리킨다. 그러나 [A app/main.py:26–28](https://github.com/KAU-DoThis/AI/blob/978c90b94d71678516c9cc323de2e9b3af3bde6b/app/main.py#L26-L28)이 포함하는 것은 jobs, agent_events, initial_blocks 라우터다. L도 같다. **공식 main도 이미 폴링 방식이며, 사용자 답변과 진행 중 메시지 합류는 L에서 추가된 기능이다.**

```mermaid
sequenceDiagram
    participant F as 앱
    participant B as Spring M 및 D
    participant A as AI A 및 L
    F->>B: POST /api/v1/coach/room/messages
    B->>A: POST /internal/ai/coach/chat
    alt LLM 처리기 미등록
        A-->>B: 503 SERVICE_UNAVAILABLE
        B-->>F: 200 고정 문장과 aiAvailable=false
    else 정상 접수
        A-->>B: 202 jobId, statusUrl, Location
        B->>B: CoachAiResponse.text 누락 처리
        B-->>F: 200 고정 문장과 aiAvailable=false
        Note over B,A: 현재 코드에는 아래 GET이 없음
        opt 계약상 필요한 조회
            B->>A: GET statusUrl
            A-->>B: completed와 result.text 및 result.transfer
        end
    end
```

이는 호출 코드와 L 응답으로 추론한 정상 역직렬화 시나리오다. `@JsonIgnoreProperties(ignoreUnknown=true)` 때문에 접수 필드는 무시되고 text가 비면 Optional.empty다. 변환이 RestClientException으로 실패해도 같은 경로다. 실제 배포 로그나 Spring↔AI 실통신 결과로 단정하지 않는다.

### 12.2 비교표

| 항목 | Spring M·D에서 확인한 동작 | 현재 AI 계약과 판정 |
|---|---|---|
| 채팅 요청 | `CoachMessageRequest.java:8–11`의 sessionId·text 필수, 앱 최대 500자. userId는 인증 주체 Long. `CoachAiRequest`의 5개 필드만 POST | `/internal/ai/coach/chat` 경로·메서드와 기본 타입 일치. AI 최대 8,000자, 배열 128개 상한. BE가 재전송 키·감정은 보내지 않음. PARTIAL |
| 202와 응답 DTO | `CoachAiClient.chat:38–62`가 `retrieve().body(CoachAiResponse.class)`로 한 번에 읽는다. text 필수 취급, transfer의 fromBlockId·toBlockId·amount는 Long | A·L 모두 최상위 `jobId:str,status:str,statusUrl:str,pollAfterSeconds:int`와 `Location`, `Retry-After: 1`. L 채팅에는 `messageId:str,messageSeq:int,appended:bool` 추가. **최종** `result.text:str, result.transfer:object 또는 null`에만 기존 DTO 형태가 맞음. NOT_INTEGRATED |
| 상태 조회·소유 범위 | 조회 코드·Job 매핑 없음. 앱이 보낸 sessionId를 그대로 전달. 발급 내역을 저장·검증하는 코드 미확인 | `GET /internal/ai/jobs/{jobId}`. 최초 userId·sessionId 쿼리 조합 정확히 일치, 분류는 userId 선택, 미지정 시 쿼리도 생략. 부재·만료·범위 불일치 모두 404. NOT_INTEGRATED |
| 경과·오류·취소 | FE에는 `text, card, aiAvailable`와 공통 응답만. 비동기 진행·취소 API 없음 | `queued → running → completed/failed/cancelled`. L은 waiting_for_user와 재대기 가능. 조회 200이어도 failed면 `error.code`와 선택 `retryable` 확인. `POST .../cancel`은 같은 범위로 200 스냅샷, 폴링 중단만으로 취소되지 않음. NOT_INTEGRATED |
| 채팅 질문 | 답변 중계 없음. Q의 tag 답변은 호환되지 않음 | L `POST .../{jobId}/answer`, `questionId:str, answer:str` 1–2,000자. 허용 선택지 검증, 끝난 질문 409, 잘못된 답변 422, 정상 200 후 같은 Job 조회. A에는 /answer·waiting_for_user 없음 |
| 후속 메시지 | 매 메시지마다 새 POST, 수신 확인 번호·최종 답변 중복 방지 없음 | A는 키 중복이 아니면 별도 Job을 만들어 사용자별 직렬 실행. L은 같은 user·session의 살아 있는 채팅에 합류. acceptedInputSeq와 appliedInputSeq로 접수/반영 구별. 대기 중 일반 POST는 질문을 중단하고 재계획. NOT_INTEGRATED |
| 인증 | `global/config/properties/AiProperties.java:10–15`, `application.yaml:43–45`. 값이 있을 때만 `X-Internal-Token` 전송 | 모든 내부 접수·조회·답변·취소에 동일 헤더 필요. `app/core/internal_auth.py:12–30`, `main.py:16–19`. 누락·오류 401, 서버 미설정 시 기동 거부(의존성 자체는 503). 값 설정 여부 UNKNOWN. FE에 토큰 전달 금지 |
| 키·재시도 | `requestId`·`Idempotency-Key` 생성, 자동 재시도·재개 코드 없음 | 양쪽 AI 모두 선택 키 1–128자. 헤더와 본문이 다르면 422. 같은 (종류, 사용자, 세션, 키)와 정규화 본문이면 기존 접수 재사용, 달라지면 409. TTL·재시작 후 영속 보장 없음. L 재전송은 기존 메시지 ID와 현재 Job 상태를 돌려줌 |
| 타임아웃·설정 | 연결 3초·읽기 40초(서비스 주석의 15초는 과거 값). 배포 Compose에는 구 LLM 설정 | L 기본 Job 120초(큐 포함), 질문 대기 별도 300초 후 남은 기한 재개, 일반 모델 45초·Jeff 5초·분류 sLM 10초. 등록 조건 미충족 503. 현재 40초를 늘려도 접수·완료 분리는 해결되지 않음 |
| 방 입장 | `GET /coach/room`이 로컬 인사 생성. v4:1070의 `/coach/sessions`와도 차이 | `POST /internal/ai/coach/room` 202 제공. 게이트웨이에서 의도적으로 고정 인사를 유지해도 된다. NOT_INTEGRATED |
| 거래 분류·초기 블록 | `/linked-accounts/sync-status`는 CODEF용, `/blocks/proposals`는 BE 독자 계산(`BlockController.java:85–104`). AI용 거래 DTO·호출·저장 없음 | `POST /internal/v1/classify`, `/classify/initial`, `/initial-blocks` 입력은 4절. 분류는 202, 초기 블록은 200. `GET /internal/v1/categories`도 별도. NOT_INTEGRATED |

근거는 L `app/api/v1/jobs.py:14–114`, `app/schemas/jobs.py:5–111`, `app/core/jobs/manager.py:89–208,247–291`, `store.py:44–98`, A `app/core/jobs/manager.py:70–101`·`app/schemas/jobs.py:5–15`와 [A 라우터](https://github.com/KAU-DoThis/AI/blob/978c90b94d71678516c9cc323de2e9b3af3bde6b/app/api/v1/jobs.py#L18-L103)다.

### 12.3 운영 시 놓치기 쉬운 경계

- 상태 본문에서 `message`는 진행 문구일 수 있다. 최종 응답은 completed일 때만 `result`에서 읽는다. 422는 스키마·키·답안 오류, 429는 사용자 Job·입력 상한, 503은 미등록·종료 중·용량 한계일 수 있다. 409는 멱등 충돌 또는 질문 종료다. failed의 `JOB_TIMEOUT, USER_ANSWER_TIMEOUT, SERVICE_TIMEOUT, SERVICE_FAILED` 등과 구별한다.
- 횟수 제한과 보존 기본값은 L `app/core/settings.py:22–82`에 있다. 동시 실행 8, 큐 128, 사용자당 활성 16, 전체 보관 2,048, Job 종료 후 3,600초, 이벤트 1,800초·256개, 계획 86,400초, 채팅 Job 입력 256개·합계 32,000자. 사용자 대기는 실행 슬롯을 돌려주되 직렬 순서는 유지한다. 404이면 소유 범위·만료·재시작부터 확인한다.
- `GET .../{jobId}/events?after=0&limit=50`은 limit 1–100, nextCursor·hasMore·historyLost를 반환한다. 유실 시 최신 스냅샷의 lastEventSeq부터 다시 읽는다. `GET /internal/ai/users/{userId}/sessions/{sessionId}/plans`와 `GET /internal/ai/plans/{planId}?userId=…&sessionId=…`는 선택적인 계획 조회다. 기본 폴링 구현에는 필수가 아니다.
- SQS 요청은 `app/core/model_requests/transport.py:5–7`에서 SDK 총 시도 1회다. 모델 실패 시 Jeff·sLM 각각 기본 60초 휴식이 있다. SQS 재전달과 Spring의 HTTP 재시도는 별개의 문제다. 외부 워커의 실제 큐 재시도·DLQ는 UNKNOWN이다.
- **제안** — 서버가 발급받은 상대 statusUrl의 범위를 보존하고 알려진 AI 호스트로만 조회한다. 전송 결과를 잃었을 때 같은 키와 같은 원래 스냅샷으로 재시도한다. 새로 조회한 블록을 넣어 같은 키를 재사용하면 409가 가능하다. 완료된 failed Job을 같은 키로 재제출하면 기존 실패 상태만 돌아온다. 새 시도와 원장·카드의 중복 방지를 분리한다.

## 13. 관련 테스트와 실행 결과

| 대상 | 이번 조사에서 확인한 결과 | 검증한 범위·한계 |
|---|---|---|
| L 전체 `tests/` | **555 passed, 1 skipped** · 11.47초 | 임시 작업 디렉터리, 기존 .venv, bytecode·pytest 캐시·외부 플러그인 자동 로드 비활성, pytest_asyncio만 지정. `tests/memory/test_memory_service.py:270` Unix 파일 모드 테스트는 Windows 제외 |
| A `main` 전체 `tests/` | **446 passed, 2 failed** · 10.58초 | `tests/test_llm_integration.py:257`의 `test_room_service_uses_native_sdk_schema_and_closes_transport`, openai·ollama 두 경우. `CoachRoomService(llm=...)` 호출이 `app/services/coach_room.py:39`의 `(request_model,model)`과 불일치해 TypeError. 모의 HTTP로 실제 공급자 장애의 증거는 아니다 |
| D·F 순수 Java 절약 계산 | **D 5/5, F 6/6 통과** | 각각 해당 커밋 `saving/service/SavingGoalCalculator.java`와 `SavingGoalCalculatorTest.java`만 별도 임시 경로에서 JDK 25 `javac --release 21 -proc:none`으로 컴파일, JUnit Console 1.12.2·AssertJ 3.27.6으로 실행. 의존성은 Maven Central에서 임시 다운로드·체크섬 대조. Spring·DB를 사용하지 않음 |
| D Spring 테스트 | **환경 제약으로 실행 전 중단** | `build.gradle:1–16`은 Boot 4.0.5·Java 21, wrapper 9.5.1. 사용 가능한 Gradle 9.5.0의 격리된 오프라인 실행에서 Boot 플러그인 해석 실패. 이 결과를 기능 테스트 실패로 세지 않음 |
| 실제 외부 서비스 | **미실행** | 실제 사용자·운영 DB, CODEF·SQS·모델 제공자·Expo·배포 서버와 통신하는 E2E는 수행하지 않음 |

Python 실행은 각 저장소를 독립적인 import 루트로 두고 프로세스의 큐 주소·내부 토큰·기억 경로 상속을 제거했다. 테스트 전용 인증·임시 SQLite·FakeSQS를 썼다. 핵심 옵션은 `python -B -m pytest -q -p no:cacheprovider -p pytest_asyncio.plugin <tests> --tb=short --disable-warnings`다. A는 `--continue-on-collection-errors`도 지정했다.

- **단위 테스트** — `tests/test_classifier.py`, `test_recurring.py`, `test_jeff_stage.py`, `test_slm_stage.py`, `chat_transfer/test_chat_transfer.py`, `memory/test_memory_service.py`. 규칙·경계·캐시·모델 대체 동작·도구 결과·기억 엔진을 검증한다.
- **모의 통합** — `tests/conftest.py:25–39`, `tests/fakes.py`의 TestClient 및 FakeSQS. `test_job_api.py:24–235`, `test_classify_endpoints.py:38–159`, `test_coach_room_api.py:26–98`, `test_initial_blocks_api.py`, `test_chat_followups_api.py`, `test_ask_user.py`, `test_web_chat.py`, `test_worker_protocol.py`, `memory/test_chat_memory_api.py`. 실제 라우팅·상태 전이와 모의 워커 응답을 검증한다. 부록 A는 별도로 같은 환경에서 가상 요청을 재생했다.
- **소스만 검토한 Spring 테스트** — D `coach/service/CoachChatServiceTest.java:45–110`은 클라이언트를 모의 처리해 최종 DTO와 빈 응답을 검사한다. `CoachProposalServiceTest`, `SpendingAnalysisServiceTest`, `RecurringSpendingFinderTest`, `SavingGoalServiceTest`, `SavingGoalConfirmServiceTest`, `TransactionSyncServiceTest`, `TransactionServiceTest`, `BlockReflectorTest`, `BlockTargetResolverTest`, `CheckCardDuplicateMatcherTest`, `RecurringPaymentDetectorTest`도 존재한다. Q `ContextQuestionServiceTest.java:96–210`·`ContextQuestionTextTest`·`ContextRuleServiceTest`, C `SavingSuggestionFinderTest`·`SavingSuggestionServiceTest`, N `PushPolicyTest`·`PushDispatcherTest`·`ExpoPushClientTest` 등은 이번에 실행하지 않았다.
- **테스트 공백** — 실제 `CoachAiClient`가 202와 Location을 받는 HTTP 계약 테스트, 분류 수신부터 질문·푸시·재반영까지의 연결 테스트는 조사 범위에 없다. 구현 코드 중 D `SavingGoalScheduler`의 실제 예약 실행·DDL 검증, Q 질문 동시 답변, C 후보 동시 최초 조회의 전용 테스트도 확인하지 못했다. PR 작성자의 빌드 기록은 위 통과 수에 포함하지 않았다.

## 14. 재사용 가능한 기존 기능

| 목적 | 우선 재사용할 부분 | 경계 |
|---|---|---|
| 비동기 서비스 | A·L `jobs.py`의 접수·상태·이벤트·취소, `JobManager`와 `RequestManager`. D `ManualSyncService`의 FE 비동기 UX 경험 | CODEF 동기화와 AI 작업의 상태·수명·식별자를 분리 |
| 분류·블록 | `TransactionSyncService`의 신규·변경 구별, `category` 코드, AI 일반·초기 분류, `BlockReflector.reconcile`, Spring FIXED 탐지 | USER·RULE, 취소·중복 제외를 우선한다. 두 반복 탐지기가 같은 후보를 중복 생성하지 않게 한다 |
| 거래 질문 | `ClassificationOut` 3개 질문 필드, Q 템플릿·답변·규칙 CRUD, N `NotificationService.notify`와 푸시 정책 | 처음에는 문장 모델 호출 0회로 서비스 흐름 검증 가능 |
| 상담·목표 | D 월별 집계·목표 계산·승인 후 POST·대기 자금 배분, C 후보, L의 도구 결과 검증과 입력 버전 처리, 기존 카드 UI 계약 일부 | 분석 수치와 최종 변경은 Spring 소유. C·F·Q·N은 각 PR 반영 상태를 확인한 뒤 사용 |

## 15. 실제로 추가 구현해야 할 기능

다음은 조사 결과에 따른 **개발 제안**이며 이번 작업에서 변경한 기능은 없다.

| 우선순위·담당 | 최소 추가 범위 | 완료를 판정할 예 |
|---|---|---|
| P0 · BE·AI 운영 | 실제 agent 버전 선택, 워커와 요청·응답 큐 설정 정합성, 공통 202 접수·상태 조회 클라이언트, 소유 범위 및 멱등 키 보존 | 정상 202를 실패로 처리하지 않는다. failed·만료·취소·미등록을 구별한다 |
| P0 · BE·FE | 기존 채팅 DTO는 완료된 result에 적용. 장시간 처리의 앱 상태 조회·취소와 L에서 질문·답변·후속 입력 중계 | 한 Job에 여러 입력을 보내도 최종 답·이동 제안은 한 번. 새 입력 뒤 오래된 카드 미표시 |
| P1 · BE | 첫 연동·증분 분리, 커밋된 거래 식별자와 제출 작업 추적, 안전한 재처리, 결과 코드 매핑·충돌 처리·재반영 | 결과가 늦어도 USER 수정·결제 취소·체크카드 제외가 유지되고 중복 차감이 없다 |
| P1 · BE·FE | Q·N의 질문 생성·중복 처리·규칙 매칭·만료·알림 발행 연결과 답변 UI | 중복 동기화 후에도 거래당 질문 한 건. 야간 답변은 카테고리 유지. 동일 규칙 재사용 시 불필요한 질문 생략 |
| P2 · BE·AI·FE | 기준 산식과 데이터 완전성 합의, 한정된 통계 전달·검증된 목표 카드·승인 후 기존 목표 생성 | 교통과 택시를 구분하고 기준·예상액이 생성된 목표와 일치한다. 취소 시 원장 불변 |
| 선택 · AI·BE | 질문 문장 품질 개선, 가맹점 단독 목표, 자유 답변 태깅 | 템플릿 대비 효과를 측정한다. 문장 생성 실패로 분류·저장·답변이 막히지 않는다 |

## 16. 백엔드 및 프론트엔드 담당자와 협의할 사항

1. **실행 버전** — A의 5상태 계약과 L의 6상태·메시지 접수증 중 배포 기준을 정한다. 실제 큐·워커와 Job 소실 시 재시작 처리, FE 타임아웃·앱 복귀 시 조회 방법을 맞춘다.
2. **대화 상태** — 인증 주체와 세션·Job의 소유 관계를 누가 보관할지, `waiting_for_user`에서 선택 답변과 새 일반 메시지를 어떻게 구별할지 정한다. 이벤트 커서·메시지 번호·카드 ID를 섞지 않는다.
3. **분류 적용** — KST 발생 시각, 양수 취소·부분취소, 본인 이체 판단 주체, 미분류 조회 기준, 거래 수정 우선순위, 분류 지연 중 차감·정산 보류 기준을 정한다. 은행 desc3 마스킹은 D `TransactionSyncService.java:290–298`에 TODO다. 실제 전송 전 최소 필드와 마스킹 기준을 확인한다.
4. **질문 정책** — 초기 수천 건을 알림 대상으로 삼을지, 동일 가맹점·수취인 규칙, 일일 한도와 유효 기간, tag 코드(야근/OVERTIME), 답변 뒤 알림 읽음·미응답 질문 종료를 정한다. `DUTCH_PAY` 태그 선택만으로 정산 내역이 생긴다고 표시하지 않는다.
5. **절약 기준** — 직전 3개월 평균(D)과 지난달 전체(F), 후보용 동기간 증가액(C)의 라벨을 구분한다. 월 중간 시작, 빈 달, 분류율 부족, 필수 지출 제외, targetCount와 targetAmount 동시 전달, 기존 ACTIVE 충돌, 이미 목표를 넘긴 경우를 합의한다.
6. **카드와 확정** — 카테고리 전용 1차 출시 여부, 승인 전 수정 가능 항목, 분류·잔액 변동 시 재확인, 중복 승인 키, 확정 절약액과 실제 이동 가능액 차이, 연결 블록과 배분 동작을 FE 문구까지 맞춘다.

## 17. 최소 변경을 기준으로 한 향후 구현 계획

1. **호환성부터 확인한다.** 임시 환경에서 A 또는 L과 호환되는 가짜 워커를 사용한다. 401·422·503, 정상 202→200, Job 자체 실패, TTL 만료를 먼저 계약 테스트한다. 고정 방 인사는 유지할 수 있다. 짧은 요청은 Spring 내부에서 제한 시간 내 폴링하여 기존 FE 최종 응답을 유지할 수 있으나, 긴 작업·질문 대기에는 FE 비동기 계약이 필요하다.
2. **원장 흐름을 완성한다.** 수집 트랜잭션과 모델 대기를 분리한다. 초기 이력은 분석용으로 일괄 처리하고 기본적으로 과거 질문 푸시를 억제하는 안을 검토한다. 5,000건 초과와 120초 초과 시 Spring의 기존 반복 탐지를 유지하면서 일반 분류만 분할하는 선택지도 있다. 거래당 최신 상태를 재확인한 뒤 결과를 한 번 적용하고 블록을 조정한다.
3. **Q와 N의 기존 구현에 연결한다.** 질문 필요 여부와 저장 규칙부터 판정한 후 유일 키로 질문을 확보하고 새로 생성된 경우에만 알림을 발행한다. 템플릿과 선택 답변으로 한 바퀴 검증한다. 첫 연동·재동기화·취소·이중 응답·서버 재시작을 포함한다.
4. **절약 카드 한 종류를 검증한다.** C·F 반영 여부와 DDL을 확인한다. 기존 집계·서버 계산을 사용해 카테고리 기준으로 먼저 연결한다. 목표·후보 ID가 없는 요청도 기존 생성 API를 재사용한다. 가맹점별 범위, 별도 도구, 문장 생성 Job은 부족한 부분이 확인될 때 추가한다.

## 18. 조사 한계 및 미확인 사항

- 조사는 위 커밋과 당시 로컬 변경을 기준으로 했다. GitHub 목록과 관련 Issue·PR 본문, 대상 브랜치 소스·테스트·DDL까지 조회했다. 비공개 팀 문서, 실제 FE 구현, 배포 이미지·환경 오버라이드, 운영 로그·DB 적용 이력, 외부 워커의 구현·가용성과 모델 품질은 **UNKNOWN**이다.
- 백엔드 테스트 전체, 실제 Spring의 202 역직렬화, DB 동시성·스케줄러 실행·재기동, 대량 분류 지연, 단말 푸시 수신은 관찰하지 않았다. 미병합 브랜치를 조합해 빌드하지 않았다. 스키마에 열이 있어도 데이터가 생성된다고 판정하지 않았다.
- 예시는 모두 가상 데이터다. 운영 데이터·개인정보·환경변수 실제 값·인증 토큰을 수집하거나 기록하지 않았다. 이 보고서 외에 작업 디렉터리의 기존 코드·테스트·설정·DB 스키마를 변경하지 않았다.

## 부록 A. AI HTTP 요청과 응답 실측 예시

아래는 **L의 FastAPI TestClient에서 얻은 JSON**이다. 모델이 필요한 경우 기존 FakeSQS에 가상의 워커 답을 넣었다. 동적 ID와 시각은 이 테스트에서 생성됐다. 헤더의 인증 값은 생략했다. POST는 JSON, GET은 본문 없이 표기한 경로를 사용한다. 네 종류의 Job 모두 202의 `Location`은 본문 `statusUrl`과 같으며 `Retry-After`는 1초다. 조회 본문은 별도 표시가 없으면 전체다.

### A.1 일반 채팅

`POST /internal/ai/coach/chat`

```json
{
  "userId": 7,
  "sessionId": "room-a",
  "blocks": [
    {
      "blockId": 1,
      "name": "생활비",
      "balance": 150000,
      "type": "SPENDING"
    }
  ],
  "waitingFunds": [
    {
      "waitingFundId": 5,
      "amount": 10000
    }
  ],
  "text": "안녕"
}
```

HTTP 202

```json
{
  "jobId": "5a902e7c-18f1-4aed-a677-c8462887079a",
  "status": "queued",
  "statusUrl": "/internal/ai/jobs/5a902e7c-18f1-4aed-a677-c8462887079a?userId=7&sessionId=room-a",
  "pollAfterSeconds": 1,
  "messageId": "93555b5e-6954-4541-b36e-1cde633b67a0",
  "messageSeq": 1,
  "appended": false
}
```

`GET /internal/ai/jobs/5a902e7c-18f1-4aed-a677-c8462887079a?userId=7&sessionId=room-a` → HTTP 200

```json
{
  "jobId": "5a902e7c-18f1-4aed-a677-c8462887079a",
  "type": "coach.chat",
  "status": "completed",
  "activity": null,
  "progress": null,
  "details": null,
  "message": null,
  "plan": null,
  "interaction": null,
  "result": {
    "text": "안녕하세요!",
    "transfer": null
  },
  "error": null,
  "createdAt": "2026-12-12T04:47:01.650238+00:00",
  "startedAt": "2026-12-12T04:47:01.650238+00:00",
  "updatedAt": "2026-12-12T04:47:01.656751+00:00",
  "endedAt": "2026-12-12T04:47:01.656751+00:00",
  "lastEventSeq": 9,
  "acceptedInputSeq": 1,
  "appliedInputSeq": 1
}
```

이동 제안이 성공한 경우의 `result` 형태는 다음과 같다. 별도 DTO 예시이며 위 인사 응답과 다른 요청이다(`tests/test_job_api.py:88–122`).

```json
{
  "text": "‘생활비’에서 ‘여행’으로 5,000원 이동하는 제안이에요. 변경 내용을 확인해 주세요. 아직 잔액은 변경되지 않았어요.",
  "transfer": {
    "fromBlockId": 1,
    "toBlockId": 2,
    "amount": 5000
  }
}
```

### A.2 AI 방 입장

`POST /internal/ai/coach/room`

```json
{
  "userId": 7,
  "sessionId": "room-a",
  "blocks": [
    {
      "blockId": 1,
      "name": "생활비",
      "balance": 150000,
      "type": "SPENDING"
    }
  ],
  "waitingFunds": [
    {
      "waitingFundId": 5,
      "amount": 10000
    }
  ]
}
```

HTTP 202

```json
{
  "jobId": "e86eaca4-b487-4e20-bd37-a3a4a77ef186",
  "status": "queued",
  "statusUrl": "/internal/ai/jobs/e86eaca4-b487-4e20-bd37-a3a4a77ef186?userId=7&sessionId=room-a",
  "pollAfterSeconds": 1
}
```

`GET /internal/ai/jobs/e86eaca4-b487-4e20-bd37-a3a4a77ef186?userId=7&sessionId=room-a` → HTTP 200

```json
{
  "jobId": "e86eaca4-b487-4e20-bd37-a3a4a77ef186",
  "type": "coach.room",
  "status": "completed",
  "activity": null,
  "progress": null,
  "details": null,
  "message": null,
  "plan": null,
  "interaction": null,
  "result": {
    "greeting": "어서 와요!",
    "suggestions": [
      "블록 보기",
      "잔액 확인",
      "나눌 돈 보기"
    ]
  },
  "error": null,
  "createdAt": "2026-12-12T04:47:01.660751+00:00",
  "startedAt": "2026-12-12T04:47:01.660751+00:00",
  "updatedAt": "2026-12-12T04:47:01.662752+00:00",
  "endedAt": "2026-12-12T04:47:01.662752+00:00",
  "lastEventSeq": 8
}
```

### A.3 일반 분류

`POST /internal/v1/classify`

```json
{
  "userId": 7,
  "transactions": [
    {
      "transactionId": 1,
      "occurredAt": "2026-12-01T13:00:00",
      "amount": 38000,
      "direction": "OUT",
      "merchantOrPayee": "네이버페이",
      "accountType": "CARD",
      "isCanceled": false,
      "isOwnAccountTransfer": false
    }
  ]
}
```

HTTP 202

```json
{
  "jobId": "bc3a5e19-4b48-4be2-8e09-13cade6ac25e",
  "status": "queued",
  "statusUrl": "/internal/ai/jobs/bc3a5e19-4b48-4be2-8e09-13cade6ac25e?userId=7",
  "pollAfterSeconds": 1
}
```

`GET /internal/ai/jobs/bc3a5e19-4b48-4be2-8e09-13cade6ac25e?userId=7` → HTTP 200

```json
{
  "jobId": "bc3a5e19-4b48-4be2-8e09-13cade6ac25e",
  "type": "classify",
  "status": "completed",
  "activity": null,
  "progress": null,
  "details": null,
  "message": null,
  "plan": null,
  "interaction": null,
  "result": {
    "results": [
      {
        "transactionId": 1,
        "occurredAt": "2026-12-01T13:00:00",
        "categoryCode": null,
        "classifyStage": null,
        "confidence": 0,
        "classifiedBy": "AUTO",
        "status": "NEEDS_REVIEW",
        "excluded": false,
        "needsQuestion": true,
        "questionType": "UNKNOWN_ITEM",
        "questionOptions": [
          "LIVING",
          "FOOD",
          "SHOPPING",
          "ETC",
          "DUTCH_PAY"
        ],
        "matchedKeyword": "네이버페이"
      }
    ]
  },
  "error": null,
  "createdAt": "2026-12-12T04:47:01.714138+00:00",
  "startedAt": "2026-12-12T04:47:01.714138+00:00",
  "updatedAt": "2026-12-12T04:47:01.714138+00:00",
  "endedAt": "2026-12-12T04:47:01.714138+00:00",
  "lastEventSeq": 4
}
```

### A.4 초기 일괄 분류

`POST /internal/v1/classify/initial`

```json
{
  "transactions": [
    {
      "transactionId": 2,
      "occurredAt": "2026-12-01T13:00:00",
      "amount": 12000,
      "direction": "OUT",
      "merchantOrPayee": "카카오택시",
      "accountType": "CARD",
      "isCanceled": false,
      "isOwnAccountTransfer": false
    }
  ]
}
```

HTTP 202

```json
{
  "jobId": "30256102-1518-4452-974c-15a752fb96df",
  "status": "queued",
  "statusUrl": "/internal/ai/jobs/30256102-1518-4452-974c-15a752fb96df",
  "pollAfterSeconds": 1
}
```

`GET /internal/ai/jobs/30256102-1518-4452-974c-15a752fb96df` → HTTP 200

```json
{
  "jobId": "30256102-1518-4452-974c-15a752fb96df",
  "type": "classify.initial",
  "status": "completed",
  "activity": null,
  "progress": null,
  "details": null,
  "message": null,
  "plan": null,
  "interaction": null,
  "result": {
    "results": [
      {
        "transactionId": 2,
        "occurredAt": "2026-12-01T13:00:00",
        "categoryCode": "TRANSPORT",
        "classifyStage": 1,
        "confidence": 0.9,
        "classifiedBy": "AUTO",
        "status": "CONFIRMED",
        "excluded": false,
        "needsQuestion": false,
        "questionType": null,
        "questionOptions": [],
        "matchedKeyword": "카카오택시"
      }
    ],
    "recurring": []
  },
  "error": null,
  "createdAt": "2026-12-12T04:47:01.718300+00:00",
  "startedAt": "2026-12-12T04:47:01.718300+00:00",
  "updatedAt": "2026-12-12T04:47:01.718300+00:00",
  "endedAt": "2026-12-12T04:47:01.718300+00:00",
  "lastEventSeq": 4
}
```

위 한 건은 구조와 기간 강제 여부를 확인한 예다. 별도로 9·10·11월 10일에 각각 15,000원을 낸 카드 거래 세 건을 입력했을 때의 `result.recurring` 발췌다. `linkedAccountId`는 반환되지 않는다.

```json
[
  {
    "proposalKey": "fixed-1",
    "type": "FIXED",
    "name": "넷플릭스",
    "categoryCode": "SUBSCRIPTION",
    "balance": 15000,
    "rule": {
      "payDay": 10,
      "payAmount": 15000,
      "matchCondition": {
        "payee": "넷플릭스",
        "amountMode": "RANGE",
        "minAmount": 13500,
        "maxAmount": 16500,
        "dayWindow": 3
      },
      "alerts": {
        "shortageBefore3Days": true,
        "askFillFromOther": true,
        "paidConfirmed": false
      }
    },
    "foundFrom": "TRANSACTIONS",
    "reason": "지난 3개월 매월 10일 전후 넷플릭스에서 15,000원이 결제됐어요",
    "occurrenceCount": 3,
    "transactionIds": [
      19,
      20,
      21
    ],
    "lastPaidAt": "2026-11-10",
    "nextExpectedDate": "2026-12-10"
  }
]
```

### A.5 초기 블록 자료 수신

`POST /internal/v1/initial-blocks`

```json
{
  "request_id": "init-7",
  "user": {
    "user_id": 7
  },
  "transactions": [
    {
      "transaction_id": 2,
      "linked_account_id": 4,
      "occurred_at": "2026-12-01T13:00:00",
      "amount": 12000,
      "direction": "OUT"
    }
  ]
}
```

HTTP 200

```json
{
  "status": "received",
  "request_id": "init-7",
  "user_id": 7,
  "transaction_count": 1
}
```

### A.6 수신 전용 이벤트와 에이전트 상태

`POST /internal/v1/agent/events`

```json
{
  "event_id": "e1",
  "user_id": 7,
  "event_type": "initial_blocks",
  "payload": {
    "transactions": []
  }
}
```

HTTP 202. Job 접수증과 형식이 다르다.

```json
{
  "event_id": "e1",
  "user_id": 7,
  "agent_id": "ccc4f4c1-e58f-4e61-8ea8-510a0f84d297",
  "agent_created": true,
  "duplicate": false,
  "status": "queued",
  "pending_events": 1
}
```

`GET /internal/v1/agents/7` → HTTP 200

```json
{
  "user_id": 7,
  "agent_id": "ccc4f4c1-e58f-4e61-8ea8-510a0f84d297",
  "created_at": "2026-12-12T04:58:43.049039+00:00",
  "pending_events": 1,
  "status": "idle_stub"
}
```

### A.7 채팅 질문과 답변 재개

`POST /internal/ai/coach/chat`

```json
{
  "userId": 7,
  "sessionId": "room-b",
  "requestId": "b1",
  "text": "교통비 예산을 줄이고 싶어"
}
```

HTTP 202

```json
{
  "jobId": "4d043239-f7a5-4518-801b-9030385a70af",
  "status": "queued",
  "statusUrl": "/internal/ai/jobs/4d043239-f7a5-4518-801b-9030385a70af?userId=7&sessionId=room-b",
  "pollAfterSeconds": 1,
  "messageId": "cd0e6b62-9679-4fd5-841e-9876513ba1fd",
  "messageSeq": 1,
  "appended": false
}
```

`GET /internal/ai/jobs/4d043239-f7a5-4518-801b-9030385a70af?userId=7&sessionId=room-b` → HTTP 200, 질문 관련 필드 발췌

```json
{
  "jobId": "4d043239-f7a5-4518-801b-9030385a70af",
  "type": "coach.chat",
  "status": "waiting_for_user",
  "interaction": {
    "question": "교통비 전체를 줄일까요, 택시만 따로 볼까요?",
    "options": [
      "전체",
      "택시만"
    ],
    "allowFreeText": false,
    "type": "question",
    "questionId": "024ed2ed-d764-4cd2-be24-d820e8add499"
  },
  "result": null,
  "error": null
}
```

`POST /internal/ai/jobs/4d043239-f7a5-4518-801b-9030385a70af/answer?userId=7&sessionId=room-b`

```json
{
  "questionId": "024ed2ed-d764-4cd2-be24-d820e8add499",
  "answer": "택시만"
}
```

HTTP 200 발췌. 여유 슬롯에 따라 queued도 가능하다.

```json
{
  "jobId": "4d043239-f7a5-4518-801b-9030385a70af",
  "status": "running",
  "interaction": null,
  "result": null,
  "error": null
}
```

같은 statusUrl을 다시 GET한 최종 상태 발췌

```json
{
  "jobId": "4d043239-f7a5-4518-801b-9030385a70af",
  "status": "completed",
  "interaction": null,
  "result": {
    "text": "택시비 내역은 아직 볼 수 없어요. 지난달에 얼마나 쓰셨나요?",
    "transfer": null
  },
  "error": null
}
```

### A.8 진행 중 메시지·이벤트·취소

동일하게 `POST /internal/ai/coach/chat`을 두 번 사용했다. 첫 요청과 202 답변은 다음과 같다.

```json
{
  "userId": 7,
  "sessionId": "room-b",
  "requestId": "b2",
  "text": "예산을 같이 정해줘"
}
```


```json
{
  "jobId": "8c881939-6982-4f29-b9ae-40cf511521c4",
  "status": "queued",
  "statusUrl": "/internal/ai/jobs/8c881939-6982-4f29-b9ae-40cf511521c4?userId=7&sessionId=room-b",
  "pollAfterSeconds": 1,
  "messageId": "5e4c46b7-d428-49bf-bab0-944a163e91f6",
  "messageSeq": 1,
  "appended": false
}
```

첫 모델 응답을 보류하고 다음 입력을 보냈다. jobId가 같고 messageSeq는 2다.

```json
{
  "userId": 7,
  "sessionId": "room-b",
  "requestId": "b3",
  "text": "다음 달로 정해줘"
}
```


```json
{
  "jobId": "8c881939-6982-4f29-b9ae-40cf511521c4",
  "status": "running",
  "statusUrl": "/internal/ai/jobs/8c881939-6982-4f29-b9ae-40cf511521c4?userId=7&sessionId=room-b",
  "pollAfterSeconds": 1,
  "messageId": "979f7b1f-8e99-4ec1-b1c6-9580d1971a81",
  "messageSeq": 2,
  "appended": true
}
```

`GET /internal/ai/jobs/8c881939-6982-4f29-b9ae-40cf511521c4/events?userId=7&sessionId=room-b&after=0&limit=2` → HTTP 200

```json
{
  "events": [
    {
      "seq": 1,
      "at": "2026-12-12T04:55:53.266732+00:00",
      "type": "status",
      "data": {
        "status": "queued"
      }
    },
    {
      "seq": 2,
      "at": "2026-12-12T04:55:53.266732+00:00",
      "type": "input.accepted",
      "data": {
        "messageId": "5e4c46b7-d428-49bf-bab0-944a163e91f6",
        "messageSeq": 1
      }
    }
  ],
  "nextCursor": 2,
  "hasMore": true,
  "historyLost": false
}
```

`POST /internal/ai/jobs/8c881939-6982-4f29-b9ae-40cf511521c4/cancel?userId=7&sessionId=room-b`, 본문 없음 → HTTP 200 발췌

```json
{
  "jobId": "8c881939-6982-4f29-b9ae-40cf511521c4",
  "status": "cancelled",
  "result": null,
  "error": null,
  "acceptedInputSeq": 2,
  "appliedInputSeq": 1
}
```

### A.9 계획·카테고리 및 오류

`GET /internal/ai/users/7/sessions/room-b/plans` → HTTP 200. A.7의 모의 계획이 남아 있다.

```json
{
  "plans": [
    {
      "planId": "e8a93d80-c883-442f-9aaa-5bfea99f4ec9",
      "title": "블록 점검",
      "status": "completed",
      "currentStepId": null,
      "planRevision": 1,
      "createdAt": "2026-12-12T04:55:53.255882+00:00",
      "updatedAt": "2026-12-12T04:55:53.264733+00:00",
      "userId": 7,
      "sessionId": "room-b",
      "goal": "블록 점검",
      "createdJobId": "4d043239-f7a5-4518-801b-9030385a70af",
      "currentJobId": null
    }
  ],
  "hasMore": false
}
```

`GET /internal/ai/plans/e8a93d80-c883-442f-9aaa-5bfea99f4ec9?userId=7&sessionId=room-b` → HTTP 200

```json
{
  "planId": "e8a93d80-c883-442f-9aaa-5bfea99f4ec9",
  "title": "블록 점검",
  "status": "completed",
  "currentStepId": null,
  "planRevision": 1,
  "createdAt": "2026-12-12T04:55:53.255882+00:00",
  "updatedAt": "2026-12-12T04:55:53.264733+00:00",
  "steps": [
    {
      "stepId": "64c4c1df-cd07-4503-97db-608eeb1778bd",
      "title": "질문",
      "status": "completed",
      "summary": "도구 1개의 실행 결과를 확인했어요.",
      "startedAt": "2026-12-12T04:55:53.255882+00:00",
      "endedAt": "2026-12-12T04:55:53.264733+00:00"
    }
  ],
  "userId": 7,
  "sessionId": "room-b",
  "goal": "블록 점검",
  "createdJobId": "4d043239-f7a5-4518-801b-9030385a70af",
  "currentJobId": null,
  "revisions": []
}
```

`GET /internal/v1/categories` → HTTP 200, 16개 중 첫 항목 발췌

```json
[
  {
    "code": "FOOD",
    "name": "식비",
    "categoryType": "EXPENSE",
    "displayOrder": 1
  }
]
```

채팅 처리기 미등록 시 `POST /internal/ai/coach/chat` → HTTP 503

```json
{
  "detail": {
    "code": "SERVICE_UNAVAILABLE"
  }
}
```

유효한 채팅 본문에 `"transactions":[]`를 추가해 같은 경로로 전송 → HTTP 422

```json
{
  "detail": [
    {
      "loc": [
        "body",
        "transactions"
      ],
      "type": "extra_forbidden",
      "msg": "Extra inputs are not permitted"
    }
  ]
}
```

## 부록 B. 백엔드 요청·응답 DTO 예시

아래는 각 브랜치의 실제 Java DTO와 계산 규칙에 맞춘 **가상 예시**다. Spring 실행 캡처는 아니다. ID는 임의 값이며 카테고리 ID와 표시 순서가 같다고 가정하면 안 된다. Spring은 `global/api/ApiResponse.java:16–48`, `code/GeneralSuccessCode.java:9–12`, `handler/GlobalSuccessHandler.java:37 이하`의 공통 래퍼를 사용한다. B.1 뒤의 성공 응답은 중복을 줄이기 위해 **result 내부**만 표시한다. 날짜와 데이터는 시나리오별로 독립적이다.

### B.1 M·D 방과 채팅

`GET /api/v1/coach/room`, 본문 없음 → HTTP 200

```json
{
  "isSuccess": true,
  "code": "S200",
  "message": "요청에 성공했습니다.",
  "result": {
    "sessionId": "10000000-0000-4000-8000-000000000007",
    "greeting": "안녕하세요! 오늘은 뭘 도와드릴까요?"
  }
}
```

`POST /api/v1/coach/room/messages`

```json
{
  "sessionId": "10000000-0000-4000-8000-000000000007",
  "text": "요즘 택시비를 줄이고 싶어."
}
```

`CoachChatService.send`가 `POST /internal/ai/coach/chat`에 보내는 형태. 사용자가 블록 한 개와 미배분 자금 한 건을 가진 경우다. 서버 직렬화 설정에 따라 null 키는 생략될 수 있다.

```json
{
  "userId": 7,
  "sessionId": "10000000-0000-4000-8000-000000000007",
  "text": "요즘 택시비를 줄이고 싶어.",
  "blocks": [
    {
      "blockId": 1,
      "type": "SPENDING",
      "name": "생활비",
      "icon": "wallet",
      "color": "I",
      "balance": 150000,
      "capacity": 300000,
      "fillRate": 50,
      "isDefault": true,
      "targetAmount": null,
      "startDate": "2026-12-01",
      "dueDate": "2026-12-31",
      "dDay": null,
      "rule": {
        "monthlyAmount": 300000,
        "startDay": 1
      },
      "status": "SAFE",
      "statusLabel": "안전",
      "statusSubLabel": null,
      "displayOrder": 1,
      "createdBy": "USER",
      "version": 1,
      "categories": []
    }
  ],
  "waitingFunds": [
    {
      "waitingFundId": 5,
      "source": "OTHER",
      "label": "나눌 돈",
      "description": null,
      "amount": 10000,
      "originalAmount": 10000,
      "createdAt": "2026-12-01T09:00:00"
    }
  ]
}
```

AI가 A.1과 같은 접수증을 보낼 때 예상되는 현재 Spring 응답(HTTP 200)

```json
{
  "isSuccess": true,
  "code": "S200",
  "message": "요청에 성공했습니다.",
  "result": {
    "text": "초불이가 잠깐 자리를 비웠어요. 블록 옮기기는 블록 화면에서 할 수 있어요.",
    "card": null,
    "aiAvailable": false
  }
}
```

### B.2 D 동기화와 소비 분석

`POST /api/v1/linked-accounts/sync`, 본문 없음 → HTTP 202

```json
{
  "syncStatus": "IN_PROGRESS",
  "lastSyncedAt": null
}
```

`GET /api/v1/linked-accounts/sync-status` → HTTP 200

```json
{
  "syncStatus": "DONE",
  "lastSyncedAt": "2026-12-12T06:00:00",
  "failedCount": 0
}
```

`GET /api/v1/analysis/spending?month=2026-11` → HTTP 200. 가상 사례에서 교통만 사용했고 월 지출이 줄었다.

```json
{
  "period": {
    "from": "2026-11-01",
    "to": "2026-11-30"
  },
  "compareTo": {
    "from": "2026-10-01",
    "to": "2026-10-31",
    "label": "10월"
  },
  "totalSpent": 84000,
  "previousSpent": 90000,
  "changeAmount": -6000,
  "changeRate": -7,
  "categories": [
    {
      "categoryId": 4,
      "code": "TRANSPORT",
      "name": "교통",
      "count": 7,
      "amount": 84000,
      "changeAmount": -6000
    }
  ],
  "biggestIncrease": null,
  "recurring": [],
  "previousAvailable": true,
  "empty": false
}
```

### B.3 C 후보와 상태 변경

`GET /api/v1/savings/suggestions` → HTTP 200. 이번 달 카페 3회 30,000원, 지난달 같은 기간 2회 20,000원 사례다.

```json
{
  "suggestions": [
    {
      "suggestionId": 21,
      "category": {
        "categoryId": 3,
        "code": "CAFE",
        "name": "카페/간식"
      },
      "reason": "INCREASED",
      "reasonLabel": "지난달 같은 기간보다 +50%",
      "action": "3회 → 2회로 줄이기",
      "baseAmount": 30000,
      "baseCount": "이번 달 3회",
      "expectedSaving": 10000,
      "status": "PENDING"
    }
  ],
  "excluded": []
}
```

`PATCH /api/v1/savings/suggestions/21`

```json
{
  "status": "DISMISSED"
}
```

HTTP 200. 되돌릴 때는 같은 경로에 PENDING을 보낸다.

```json
{
  "suggestionId": 21,
  "status": "DISMISSED"
}
```

### B.4 D 절약 목표 생성·조회·배분

`POST /api/v1/saving-goals`. 교통 카테고리 직접 설정, suggestionId 생략. 월 중에 시작일을 월초로 지정한 경우다.

```json
{
  "categoryId": 4,
  "targetAmount": 42000,
  "startDate": "2026-12-01",
  "endDate": "2026-12-31",
  "linkedBlockId": 8
}
```

HTTP 201. `GET /api/v1/saving-goals/9`의 HTTP 200도 같은 DTO다. `GET /api/v1/saving-goals`는 `savingGoals` 배열에 이 객체를 담는다.

```json
{
  "savingGoalId": 9,
  "category": {
    "categoryId": 4,
    "code": "TRANSPORT",
    "name": "교통"
  },
  "baseAmount": 84000,
  "targetAmount": 42000,
  "expectedSaving": 42000,
  "startDate": "2026-12-01",
  "endDate": "2026-12-31",
  "status": "ACTIVE",
  "spent": 21000,
  "progressRate": 50,
  "linkedBlock": {
    "blockId": 8,
    "name": "여행"
  },
  "suggestionId": null,
  "confirmedSaving": null,
  "waitingFundId": null
}
```

진행 중 `DELETE /api/v1/saving-goals/9`는 본문 없이 보낸다. 취소 응답 예시(200)는 실제액 미확정 상태의 `spentSoFar` 규칙을 따른다.

```json
{
  "savingGoalId": 9,
  "category": {
    "categoryId": 4,
    "code": "TRANSPORT",
    "name": "교통"
  },
  "baseAmount": 84000,
  "targetAmount": 42000,
  "expectedSaving": 42000,
  "startDate": "2026-12-01",
  "endDate": "2026-12-31",
  "status": "CANCELED",
  "spent": 0,
  "progressRate": 0,
  "linkedBlock": {
    "blockId": 8,
    "name": "여행"
  },
  "suggestionId": null,
  "confirmedSaving": null,
  "waitingFundId": null
}
```

별도 사례로 취소하지 않은 목표가 만료되고 전액 이동 가능한 자금 42,000원이 생긴 경우, `POST /api/v1/waiting-funds/12/allocations`

```json
{
  "allocations": [
    {
      "blockId": 8,
      "amount": 42000,
      "version": 4
    }
  ]
}
```

HTTP 201, `waitingfund/dto/AllocationResponse.java` 및 `block/dto/TransferResponse.java:17–34`

```json
{
  "waitingFund": {
    "waitingFundId": 12,
    "amount": 0
  },
  "blocks": [
    {
      "blockId": 8,
      "balance": 142000,
      "status": "SAFE",
      "version": 5
    }
  ],
  "dailyGuide": null
}
```

### B.5 Q 맥락 질문·답변·규칙

DB에 질문이 이미 존재한다고 가정한 `GET /api/v1/context-questions?status=PENDING` → HTTP 200

```json
{
  "questions": [
    {
      "questionId": 56,
      "transactionId": 1,
      "type": "UNKNOWN_ITEM",
      "status": "PENDING",
      "text": "오늘 결제한 네이버페이 38,000원, 무엇을 샀어요?",
      "meta": "12월 1일 화 13:00",
      "options": [
        {
          "tag": "LIVING",
          "label": "생활/생필품"
        },
        {
          "tag": "FOOD",
          "label": "식비"
        },
        {
          "tag": "SHOPPING",
          "label": "쇼핑/의류"
        },
        {
          "tag": "ETC",
          "label": "기타"
        },
        {
          "tag": "DUTCH_PAY",
          "label": "더치페이"
        }
      ],
      "allowFreeText": false,
      "freeTextNotice": "적은 내용은 분류에만 쓰고 저장하지 않아요"
    }
  ]
}
```

`POST /api/v1/context-questions/56/answer`

```json
{
  "tag": "LIVING"
}
```

HTTP 200. 예시는 연결 계좌가 없는 수동 거래이며, 같은 조건의 이전 답변이 없고 블록 확정 전인 경우다.

```json
{
  "questionId": 56,
  "tag": "LIVING",
  "resultText": "생활/생필품으로 바꿨어요",
  "transaction": {
    "transactionId": 1,
    "linkedAccount": null,
    "occurredAt": "2026-12-01T13:00:00",
    "amount": 38000,
    "direction": "OUT",
    "merchantOrPayee": "네이버페이",
    "source": "MANUAL",
    "status": "CONFIRMED",
    "category": {
      "categoryId": 7,
      "code": "LIVING",
      "name": "생활/생필품"
    },
    "categoryUncertain": false,
    "classifiedBy": "USER",
    "contextTag": null,
    "contextTagLabel": null,
    "block": null,
    "excluded": false,
    "isCanceled": false,
    "inputMethod": "빠른 입력",
    "dutchPay": null
  },
  "suggestRule": null
}
```

반복 답변을 확인한 별도 사례에서 `POST /api/v1/context-rules`

```json
{
  "questionId": 57
}
```

HTTP 201. `contextquestion/dto/ContextRuleResponse.java:11–25`의 예다.

```json
{
  "ruleId": 3,
  "questionType": "UNKNOWN_ITEM",
  "target": "네이버페이 · 점심 11~15시",
  "answer": "생활/생필품",
  "createdAt": "2026-12-12T13:12:00"
}
```

### B.6 N 앱 알림

`GET /api/v1/notifications?category=QUESTION&page=0&size=20` → HTTP 200. 질문 알림 발행원이 없는 상태에서의 빈 목록 예다. `notification/dto/NotificationListResponse.java:14–46`에서 질문 알림이 있다면 항목의 refId는 질문 ID를 가리킬 수 있다.

```json
{
  "counts": {
    "WARNING": 0,
    "QUESTION": 0,
    "NEWS": 0
  },
  "groups": [],
  "retentionDays": 30,
  "hasNext": false
}
```
