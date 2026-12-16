# Fintris AI 서버

Spring이 초불이 room/chat, 거래 분류, 거래 맥락 질문 생성 또는 [나눌 돈 배분 제안](docs/integration/WAITING_FUND_ALLOCATION.ko.md)을 요청하면 서버가 Job을 접수합니다. 백엔드는 접수 응답의 `Location`을 폴링해 활동과 최종 결과를 읽습니다. 모델 호출은 Jeff 또는 LLM 큐로, 선택적 웹 검색과 페이지 수집은 Web Worker 큐로 보냅니다. 결과 소비자 하나가 모든 응답을 원래 요청에 연결합니다.

## 로컬 실행

Python 3.11 이상이 필요합니다. 아래는 Windows PowerShell 예시입니다.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[test]"
Copy-Item .env.example .env -NoClobber
# .env에 FINTRIS_INTERNAL_TOKEN과 사용할 큐 URL 입력
.\.venv\Scripts\python -m uvicorn app.main:app --env-file .env --workers 1 --port 8000
```

이미 `.env`가 있으면 필요한 항목을 기존 파일에 병합하세요. `/health`는 서버 기동 상태를, `/docs`는 HTTP 입력 모델을 보여줍니다. 내부 API에는 `X-Internal-Token`이 필요합니다.

| 설정 | 용도 |
|---|---|
| `LLM_REQUESTS_URL` | room, chat, 분류, 거래 맥락 질문 생성, 나눌 돈 배분 제안용 LLM 요청 |
| `JEFF_REQUESTS_URL` | 미분류 거래의 Jeff 라우팅 판단 |
| `SEARCH_REQUESTS_URL` | 선택적 채팅 도구 web_search와 web_fetch의 공용 요청 큐 |
| `MODEL_REPLIES_URL` | 이 런타임이 독점하는 공용 결과 큐 |
| `LLM_ALIAS`, `JEFF_ALIAS` | 상대 Worker가 구현한 모델 별칭 |
| `USER_ANSWER_TIMEOUT` | 채팅 도구 `ask_user`의 질문당 답변 기한(초). 기본 300 |
| `CHAT_INPUT_LIMIT`, `CHAT_INPUT_CHARS` | 한 채팅 Job의 최초·후속 메시지 수와 누적 본문 길이. 기본 256건·32,000자 |
| `CHAT_IDLE_SECONDS` | 사용자 에이전트가 마지막으로 활동한 뒤 유휴 정리 대상이 될 때까지의 시간. 기본 1,800초 |
| `CHAT_MEMORY_PATH` | 유휴 사건 요약용 SQLite 파일. 로컬 기본값은 `data/agent-memory.sqlite3`, Docker 기본값은 `/var/lib/fintris/agent-memory.sqlite3`이다. 빈 값으로 지정하면 유휴 사건 저장과 검색을 끈다. |
| `GENERAL_MEMORY_ENABLED` | `true`로 설정하면 Job이 완료될 때 사용자별 프로필·주제·사실·계획을 확정한다. 기본값은 `false`다. [실행 및 관리 방법](docs/memory/general.md) |

실제 연동에는 같은 리전의 서로 다른 Standard 큐, AWS 기본 자격증명 체인 및 v1 Worker가 필요합니다. 큐 URL을 모두 비우면 규칙·사전·반복지출 분석을 사용할 수 있습니다. room/chat, messages/generate 및 나눌 돈 배분 제안 접수에는 LLM 요청 큐와 결과 큐가 필요합니다. 웹 도구를 사용하려면 Web Worker를 준비하고 검색 요청 큐를 추가합니다. 큐와 보관 한도, 타임아웃 기본값은 [.env.example](.env.example)에 있습니다.

## 실행 범위

[GeneralMemory](docs/memory/general.md)를 켜면 채팅 중 확정한 기억과 요청 처리 기록이 SQLite 또는 MySQL에 남습니다. 완료 직후 같은 사용자의 다른 방에서 조회할 수 있습니다. [RDS 배포 가이드](docs/memory/rds.md)를 참고하세요.

서버 인스턴스와 Uvicorn 프로세스는 각각 하나입니다. 한 결과 큐를 두 서버가 동시에 소비하면 다른 서버가 기다리는 응답을 지울 수 있습니다. 재시작하면 Job, 멱등 키, 계획, 최근 대화와 진행 중인 모델 요청은 초기화됩니다.

채팅이 성공하면 사용자 입력·후속 메시지·최종 답변을 세션별로 메모리에 모읍니다. 사용자가 유휴 정리 대상이 되면 LLM이 누적 대화에서 기억할 사건을 추려 SQLite에 사건별 요약을 저장합니다. 한 대화에서 여러 사건을 추릴 수 있고 저장할 사건이 없을 수도 있습니다. 이후 같은 사용자의 새 대화방에서도 관련 사건을 기본 3개까지 찾아 참고합니다. `MEMORY_RECALL_SCOPE=session`이면 현재 대화방의 사건만 검색합니다. 요약 저장 전에 서버가 재시작되면 메모리에 있던 대화는 유실됩니다. [저장 범위·엔진 설정·관리 방법](docs/memory/README.md)

같은 사용자·세션의 일반 채팅은 활성 Job에 이어집니다. Spring은 사용자 메시지마다 고유한 멱등 키로 `/internal/ai/coach/chat`을 호출하고, 202 접수증의 `messageId`와 `jobId`를 저장합니다. 같은 Job은 한 번만 폴링하고 완료 시 최종 답변을 표시합니다. [채팅 연동](docs/BACKEND_API.md#진행-중-채팅에-메시지-보내기)

채팅 Planner는 바로 답하거나(`DIRECT`) 작업 목표를 세웁니다(`PLAN`). 계획 단계는 제목과 설명으로 구성합니다. 실행 Agent는 사용자 요청, 이전 답변과 조회 결과를 보고 등록된 도구를 선택합니다. 이미 확인한 자료로 충분하면 다시 조회하지 않습니다. 대상이 모호하거나 금액이 빠졌을 때는 작업 중 `ask_user`로 묻습니다. [계획과 실행 권한](docs/ARCHITECTURE.md#작업-중-사용자-입력)

Job이 `waiting_for_user`이면 Spring은 `interaction`을 표시합니다. `/answer`로 답하면 같은 단계에서 남은 작업을 계속합니다. 답변만으로 금융 제안이 생성되거나 승인되지는 않습니다. 같은 세션에서 일반 채팅이 먼저 들어오면 질문이 닫히고 같은 Job이 새 입력을 반영해 재계획합니다. 같은 사용자의 다른 세션에서 새 채팅이 접수되면 질문 대기 Job을 취소하고 실행 권한이 반환된 뒤 다음 채팅을 실행합니다. 방 입장만으로는 질문이 취소되지 않습니다. [답변 API](docs/BACKEND_API.md#작업-중-사용자-답변)

## Docker와 EC2의 채팅 기억 보관

컨테이너를 교체할 때 같은 SQLite 파일을 다시 열도록 데이터 디렉터리에 이름 있는 볼륨을 마운트합니다.

```sh
docker build -t fintris-ai .
docker run --env-file .env --mount type=volume,source=fintris-agent-memory,target=/var/lib/fintris -p 8000:8000 fintris-ai
```

EC2에서는 백엔드가 관리하는 `/opt/fintris/docker-compose.yml`의 기존 `agent` 서비스에 다음 볼륨을 추가하세요.

```yaml
services:
  agent:
    volumes:
      - agent-memory:/var/lib/fintris
volumes:
  agent-memory:
    name: fintris-agent-memory
```

기존 영속 볼륨이 있다면 `CHAT_MEMORY_PATH`를 그 안의 파일로 지정해 재사용할 수 있습니다. 호스트 디렉터리를 직접 마운트할 때는 컨테이너 UID 10001에 디렉터리 쓰기 권한이 필요합니다. 배포와 롤백 시 `deploy/agent-deploy.sh`는 같은 Compose 파일로 `agent`를 교체하므로 설정한 볼륨을 이어 씁니다. 볼륨을 삭제하면 저장된 기억도 삭제됩니다.

## 검증과 연동

```powershell
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\python -m app.protocols.schemas
```

테스트는 FakeSQS와 가짜 모델 응답으로 API 접수부터 결과 폴링까지 실행합니다. 실제 IAM, 큐 정책, 모델 매핑과 Worker의 visibility 연장은 외부 연동 환경에서 확인해야 합니다. 서버가 실행 중이면 `examples/chat_request.ps1`과 `examples/chat_transfer_test.ps1`로 접수 및 폴링을 실행할 수 있습니다. 두 조회 예제는 사용자 입력이 필요할 때 질문 스냅샷을 출력하고 반환합니다. 같은 Job에 답하는 HTTP 요청은 [연동 예시](docs/BACKEND_API_EXAMPLES.md#작업-중-질문에-답변)에 있습니다.

- [서버 구조와 실행 수명](docs/ARCHITECTURE.md)
- [백엔드 API와 폴링 계약](docs/BACKEND_API.md)
- [초불이 채팅 최신 연동 가이드](docs/integration/COACH_CHAT_INTEGRATION.ko.md) · [변경 및 검증 결과](docs/integration/COACH_CHAT_CHANGES_2026-12-13.ko.md)
- [백엔드 최종 연동 명세](docs/integration/BACKEND_AI_FINAL_HANDOFF.ko.md) · [앱 카드·질문 표시](docs/integration/FRONTEND_AI_ACTIONS.ko.md) · [금융 도구·테스트 보고](docs/integration/FINANCIAL_AGENT_IMPLEMENTATION.ko.md)
- [Worker 구현 계약](docs/WORKER_PROTOCOL.md) · [JSON Schema](docs/worker/schemas) · [요청·응답 예제](docs/worker/examples)
- [이전 버전에서 전환](docs/MIGRATION.md)
