# v1 Job 및 Worker 계약으로 전환

## 백엔드 변경

기존 room/chat/classify/classify-initial POST 경로와 도메인 입력은 유지한다. 기존 코드가 200 응답에서 인사·대화·분류 결과를 바로 읽었다면, 이제 202와 Location을 저장하고 종료 상태에서 `result` 또는 `error`를 읽어야 한다. chat 입력은 `text`다. Spring은 최초 요청 전에 requestId 또는 Idempotency-Key를 만들고 통신 오류 후 같은 입력에 같은 키를 다시 사용한다. 상태 URL의 userId/sessionId 쿼리를 이벤트·취소 요청에도 전달한다. 자세한 응답과 보관 기한은 [백엔드 API](BACKEND_API.md)에 있다.

`/internal/v1/initial-blocks`는 수신 확인이고, `/internal/v1/agent/events`는 inbox 접수다. 월간 보고서 이벤트 수락으로 보고서를 생성하지 않는다. `/health`의 agent_runtime 값은 in_memory다.

## 코드와 의존성

| 이전 위치·기능 | 대체 |
|---|---|
| `app/modules/llm`, 직접 OpenAI/Ollama Provider, `core/llm.py`, 동기 chat 어댑터·factory | 서비스가 구성한 표준 payload와 공유 비동기 RequestManager |
| `app/modules/model_queue`, 분류 전용 SQS 호출 및 응답 폴링 | Jeff와 LLM 요청 큐 각각 하나, 공용 결과 소비자 하나 |
| 작업 트리의 `app/modules/agent_queue`, `core/sqs_llm.py`, `core/agent_model_runtime.py`, 별도 SQS 패치 적용기와 예제 env | 런타임이 소유하는 `app/core/model_requests`, v1 프로토콜 |
| ChatJob·사용자별 worker 태스크·shield·별도 채팅 중복 캐시 | JobManager의 접수, 순서 제어, 단일 실행·취소 수명 |
| 중복 사용자 Agent stub | 실제 chat과 이벤트 수신이 공유하는 AgentManager와 UserSession |
| `workers/`, Worker 전용 요구사항·실행 안내 | 외부 저장소의 Worker와 이 저장소의 계약·예제 |
| Worker 내부 함수·직접 SDK HTTP 테스트 | v1 스키마, 모델 결과 검증, FakeSQS 왕복 및 실제 앱의 Job 폴링 테스트 |

기본 sLM 분류 프롬프트(v3)의 소비 카테고리 설명과 UNKNOWN 정책은 `app/services/classification_prompt.py`에 있다. 모델 PC의 프롬프트 선택·HTTP 호출은 서버 설치 대상에서 제거했다. 서버 의존성에서 openai와 ollama extra를 제거하고 JSON Schema 검증과 로컬 env 파일 로딩 의존성을 선언했다. 기존 pyproject 기반 설치를 사용하며 저장소에는 lockfile이 없었다.

## 환경변수

| 변경 | 설정 |
|---|---|
| 계속 사용 | FINTRIS_INTERNAL_TOKEN, AWS_REGION, JEFF_REQUESTS_URL, MODEL_REPLIES_URL, CHAT_IDLE_SECONDS, CLASSIFY_QUESTION_THRESHOLD, CLASSIFY_FUZZY_MIN_SCORE, JEFF_TIMEOUT, SLM_TIMEOUT, JEFF_COOLDOWN, SLM_COOLDOWN, JEFF_ASK_THRESHOLD |
| 요청 큐 이름 변경 | SLM_REQUESTS_URL → LLM_REQUESTS_URL. 모든 LLM 서비스가 이 요청 큐를 사용한다 |
| 모델 선택 | LLM_ALIAS, JEFF_ALIAS. 기본값 default, merchant-route를 Worker에 매핑한다 |
| 호출 및 SDK 한도 | MODEL_TIMEOUT, MAX_PENDING, SQS_WAIT_SECONDS, SQS_CONNECT_TIMEOUT, SQS_READ_TIMEOUT |
| 실행·보관 한도 | JOB_QUEUE_SIZE, JOB_CONCURRENCY, JOB_USER_LIMIT, JOB_TIMEOUT, JOB_CAPACITY, JOB_TTL, EVENT_LIMIT, EVENT_TTL, PLAN_LIMIT, PLAN_TTL |
| 서버에서 제거 | LLM_PROVIDER, LLM_BASE_URL, LLM_API_KEY, LLM_MODEL, LLM_TIMEOUT_SECONDS, LLM_MAX_TOKENS, LLM_TEMPERATURE, LLM_OUTPUT_MODE, CHAT_TIMEOUT_SECONDS, CHAT_LLM_TIMEOUT_SECONDS, APP_ENV, LOG_LEVEL 및 후보 패치의 AGENT_MODEL_TRANSPORT·전용 큐 설정 |
| Worker 소유 설정 | JEFF_URL, JEFF_MODEL, JEFF_PROMPT_FILE, SLM_URL, SLM_API_KEY, SLM_MODEL, SLM_PROMPT 등 기존 모델 실행 설정은 이 서버에서 읽지 않는다 |

운영 셸이나 기존 .env에 [새 예제](../.env.example)의 값을 병합한다. 분류 전용 모델 제한 시간은 각 단계의 JEFF_TIMEOUT/SLM_TIMEOUT이 정한다. env에 LLM 제공자 키를 넣는 단계는 없어졌다. AWS 자격증명은 boto3 기본 체인을 사용한다.

## 전환 순서

1. 외부 팀원이 v1 요청·응답 schema와 예제로 각 Worker의 별칭, 지원 기능 및 오류 처리를 구현한다. 도구 실행과 금융 변경은 모델 Worker의 역할에 포함되지 않는다. [Worker 계약](WORKER_PROTOCOL.md)
2. 환경별로 요청 큐 두 개와 결과 큐 하나를 할당하고 reply_to 허용 목록, IAM, visibility, DLQ redrive를 구성한다. 이전 소비자가 공용 결과 큐를 읽고 있으면 먼저 분리한다. 구버전·신버전 메시지를 같은 큐에 혼용하지 않는다.
3. 서버와 Docker는 단일 Uvicorn 프로세스·인스턴스로 실행한다. 배포 시 현재 Job이 끝날 시간을 확보한다. 재시작 후 이전 ID를 조회하면 404가 될 수 있다.
4. 백엔드의 202 폴링 및 오류 처리를 업데이트하고 room, 도구 왕복, Jeff → 분류, 시간 초과·늦은 응답을 실제 Worker로 점검한다.

로컬 회귀 테스트는 AWS나 모델 자격증명을 요구하지 않는다. 외부 Worker 자체의 추론, 요청 visibility 갱신, 결과 전송 후 요청 삭제, 실제 IAM·DLQ 동작은 Worker 팀과의 통합 검증 대상이다.
