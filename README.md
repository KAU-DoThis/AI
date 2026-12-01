# Fintris AI 서버

Spring이 초불이 room/chat 또는 거래 분류를 요청하면 서버가 Job을 접수합니다. 백엔드는 접수 응답의 `Location`을 폴링해 활동과 최종 결과를 읽습니다. 모델이 필요한 단계에서는 Jeff와 LLM 전용 요청 큐로 전송하고, 서버의 결과 소비자 하나가 두 모델의 응답을 연결합니다.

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
| `LLM_REQUESTS_URL` | room, chat 및 분류용 LLM 요청 |
| `JEFF_REQUESTS_URL` | 미분류 거래의 Jeff 라우팅 판단 |
| `MODEL_REPLIES_URL` | 이 런타임이 독점하는 공용 결과 큐 |
| `LLM_ALIAS`, `JEFF_ALIAS` | 상대 Worker가 구현한 모델 별칭 |

실제 연동에는 같은 리전의 서로 다른 Standard 큐, AWS 기본 자격증명 체인 및 v1 Worker가 필요합니다. 세 URL을 모두 비우면 규칙·사전·반복지출 분석을 사용할 수 있습니다. room/chat 접수에는 LLM 요청 큐와 결과 큐가 필요합니다. 큐와 보관 한도, 타임아웃 기본값은 [.env.example](.env.example)에 있습니다.

## 실행 범위

서버 인스턴스와 Uvicorn 프로세스는 각각 하나입니다. 한 결과 큐를 두 서버가 동시에 소비하면 다른 서버가 기다리는 응답을 지울 수 있습니다. 재시작하면 메모리의 Job, idempotency 기록, 계획, 대화와 pending이 사라집니다.

```sh
docker build -t fintris-ai .
docker run --env-file .env -p 8000:8000 fintris-ai
```

## 검증과 연동

```powershell
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\python -m app.protocols.schemas
```

테스트는 FakeSQS와 가짜 모델 응답으로 API 접수부터 결과 폴링까지 실행합니다. 실제 IAM, 큐 정책, 모델 매핑과 Worker의 visibility 연장은 외부 연동 환경에서 확인해야 합니다. 서버가 실행 중이면 `examples/chat_request.ps1`과 `examples/chat_transfer_test.ps1`로 접수 및 폴링을 실행할 수 있습니다.

- [서버 구조와 실행 수명](docs/ARCHITECTURE.md)
- [백엔드 API와 폴링 계약](docs/BACKEND_API.md)
- [Worker 구현 계약](docs/WORKER_PROTOCOL.md) · [JSON Schema](docs/worker/schemas) · [요청·응답 예제](docs/worker/examples)
- [이전 버전에서 전환](docs/MIGRATION.md)
