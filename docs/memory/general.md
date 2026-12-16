# GeneralMemory 실행과 유지보수

GeneralMemory는 사용자 단위로 기억을 관리한다. 같은 사용자의 다른 대화방에서 완료된 Job의 결과를 바로 조회할 수 있다. 일반 대화의 Planner 응답과 실행 Agent의 도구 호출 모두 같은 저장 경로를 사용한다. [기존 유휴 사건 기억](README.md)은 별도 설정과 저장소를 유지한다.

- [Planner, save_memory, search_memory](agent.md)
- [검색 순위, 인코더 설정, 성능과 재색인](search.md)
- [실제 테이블, ERD, Alembic, Docker MySQL, RDS 배포](rds.md)
- [구현 결과와 검증 범위](report.md)

## 구조

```mermaid
flowchart TD
    API["인증된 Coach Chat"] --> J["JobManager · ChatInbox"]
    J --> A["AgentManager"]
    R["Coach Room"] -->|이름과 호칭| C
    A -->|최초 입력과 재계획| C["MemoryCoordinator"]
    C --> G["GeneralMemoryService"]
    C -->|필요 시 보완| L["기존 MemoryService"]
    L --> LS[("유휴 사건 SQLite")]
    A --> P["PlanningAgent"]
    P -->|DIRECT 또는 PLAN| D["memoryActions"]
    P -->|PLAN| X["SimpleAgent · ToolExecutor"]
    X -->|search_memory| G
    X -->|save_memory| D
    D --> F["최종 입력 확인 및 확정"]
    F --> G
    G --> M["GeneralMemoryManager · 정책과 상태 전환"]
    G --> H["HybridRetriever · BM25와 벡터 및 시간"]
    H --> E["Hashing 또는 Qwen3"]
    G --> S["SQLAlchemy Core Repository"]
    S --> DB[("SQLite 또는 MySQL")]
    G -.->|필요한 경우에만 비교| Q["기존 SQS와 llm.chat Worker"]
    L -.->|유휴 사건 추출| Q
    P --> Q
    X --> Q
    A -->|완료 대화 누적과 유휴 감지| L
```

`app/modules/memory/general/`에는 에이전트, 금융 도구, HTTP나 SQS 계약을 넣지 않는다. 호스트가 사용자와 세션을 제공한다. 벡터와 DB 처리는 GeneralMemory 전용 스레드 풀에서 수행하며 비교 요청은 주입된 비동기 함수를 사용한다. 향후 MindMap은 `MemoryCoordinator`에서 별도 보조 조회와 삭제를 구현할 수 있다. 유휴 사건 추출기나 벡터 엔진을 교체해도 일반 기억의 원본, 설정과 처리 영수증은 독립적이다.

## 로컬 SQLite

프로젝트 루트에서 Python 3.11 이상과 가상환경을 사용한다. 예시는 PowerShell용이며 현재 프로세스의 환경변수를 설정한다. 실제 인증정보를 소스나 문서에 넣지 않는다.

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[test]"
$env:GENERAL_MEMORY_ENABLED = "true"
$env:MEMORY_DB_TYPE = "sqlite"
$env:MEMORY_DB_PATH = "data/general-memory.sqlite3"
$env:MEMORY_DB_AUTO_CREATE = "false"
python -m alembic upgrade head
python -m alembic current
python -m uvicorn app.main:app --workers 1 --port 8000
```

앱 기동 전에 `FINTRIS_INTERNAL_TOKEN`을 안전한 방법으로 주입한다. DB와 검색은 LLM 큐가 비어 있어도 `Runtime.general_memory`에서 사용할 수 있다. HTTP 채팅과 방 입장은 기존처럼 LLM 요청 큐와 결과 큐가 필요하다. Alembic은 OS 환경의 `MEMORY_DB_*`만 읽는다. SQLite 개발 단계에서만 자동 생성을 켜서 별도 마이그레이션 없이 시작할 수도 있다. MySQL 운영 배포는 반드시 스키마를 먼저 준비한다. 기존 SQLite 데이터는 자동 이관하지 않는다.

## 설정 기본값

| 환경변수 | 기본값 | 선정 이유 |
|---|---|---|
| `GENERAL_MEMORY_ENABLED` | `false` | 기존 배포의 도구 계약과 저장 정책을 유지한다. 스키마와 운영 정책을 준비한 뒤 활성화한다. |
| `MEMORY_ENABLED` | `true` | 기존 유휴 저장을 유지한다. 비활성화해도 GeneralMemory를 사용할 수 있다. |
| `MEMORY_DB_TYPE` | `sqlite` | 로컬에서 별도 DB 서버가 필요 없다. 운영은 `mysql`을 선택할 수 있다. |
| `MEMORY_DB_PATH` | `data/general-memory.sqlite3` | 유휴 저장소와 파일을 분리한다. Docker 기본 경로는 `/var/lib/fintris/general-memory.sqlite3`다. |
| `MEMORY_DB_AUTO_CREATE` | `true` | SQLite 신규 설치만 바로 시작할 수 있게 한다. MySQL의 기동 단계는 구조를 조회한다. |
| `MEMORY_DB_HOST`, `MEMORY_DB_USER`, `MEMORY_DB_PASSWORD`, `MEMORY_DB_SSL_CA` | 빈 문자열 | 배포별로 주입한다. 루프백 외의 MySQL은 신뢰할 수 있는 CA 경로가 필요하다. |
| `MEMORY_DB_PORT`, `MEMORY_DB_NAME` | `3306`, `fintris_ai` | MySQL 기본 포트와 AI 전용 스키마를 쓴다. |
| `MEMORY_DB_POOL_SIZE`, `MEMORY_DB_MAX_OVERFLOW` | `4`, `2` | 전용 작업 스레드 4개와 짧은 추가 연결 여유를 두며 상한을 낮게 유지한다. |
| `MEMORY_DB_POOL_TIMEOUT`, `MEMORY_DB_CONNECT_TIMEOUT` | 각각 3초 | 풀 대기와 최초 연결 지연을 제한한다. SQLite에서는 파일 잠금 대기에도 연결 제한을 쓴다. |
| `MEMORY_DB_READ_TIMEOUT`, `MEMORY_DB_WRITE_TIMEOUT` | 각각 5초 | MySQL 통신이 끊겼을 때 무기한 기다리지 않는다. |
| `MEMORY_EMBEDDING_PROVIDER` | `hashing` | CPU에서 추가 모델 설치 없이 동작한다. 선택 가능한 `qwen`은 [별도 설치](search.md)가 필요하다. |
| `MEMORY_EMBEDDING_MODEL`, `MEMORY_EMBEDDING_DEVICE` | `Qwen/Qwen3-Embedding-0.6B`, `cpu` | 작은 다국어 모델을 GPU 없이 사용할 수 있다. |
| `MEMORY_EMBEDDING_REVISION` | `97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3` | 검증한 모델 버전을 고정해 다른 가중치와 비교하지 않는다. |
| `GENERAL_MEMORY_RECALL_LIMIT` | `5` | 자동 주입할 사실의 수를 제한한다. |
| `GENERAL_MEMORY_TOPIC_LIMIT` | `2` | 한 요청의 주요 주제와 연관 주제를 함께 제공한다. |
| `GENERAL_MEMORY_ACTIVE_PLAN_LIMIT` | `3` | 일정과 복수의 진행 중 목표를 보여 주면서 한 가지 결과로 단정하지 않도록 한다. 과거 계획 묶음에도 같은 상한을 둔다. |
| `GENERAL_MEMORY_CONTEXT_MAX_CHARS` | `3200` | 프로필·계획·사실·주제·유휴 사건을 합한 JSON 문자 수를 제한한다. 개별 자동 주입 본문은 480자까지다. |
| `GENERAL_MEMORY_CONSOLIDATION_ENABLED` | `true` | 충분히 겹치는 주제를 재사용하고 불명확한 비구조화 후보를 제한적으로 비교한다. 꺼도 정확한 중복과 명시적인 변경은 처리한다. |
| `GENERAL_MEMORY_CONSOLIDATION_TIMEOUT` | `5`초 | 추가 비교의 대기 시간을 제한한다. 한 Job에서 최대 1회다. |

## 저장과 갱신

모든 레코드는 `memory_records`에서 사용자 키와 ID로 식별한다. 세션은 출처로 보존한다. 일반 기억에 유휴 저장소의 건수 제한이나 자동 만료 정책을 적용하지 않는다. UTC 등록·수정 시각과 한국 달력 기준 사실 유효일 및 일정일은 독립적이다. 명시된 날짜를 검증할 수 없으면 해당 날짜가 포함된 제안을 거부한다. ‘다음 달’처럼 일자가 불분명한 일정은 내용에 표현하고 정확한 날짜를 비워 둔다.

| 종류 | 규칙 |
|---|---|
| Profile | `profile.name`, `profile.preferred_name`, `profile.conversation_style`, `profile.language`, `profile.job`만 지원한다. 소유자와 키마다 현재값은 한 개이고 이전 값은 변경 이력에 남는다. |
| Topic | 동적인 제목과 키워드를 쓴다. 같은 제목 또는 충분한 근거가 있는 유일한 주제만 재사용한다. 현재 유효한 자식의 최신 내용부터 최대 1,000자로 요약한다. 관련 사실이나 계획을 변경할 때마다 주제 버전과 수정 시각을 갱신한다. 읽기 시 날짜 경계를 다시 확인한다. 활성 자식이 없으면 ENDED, 모든 자식을 삭제하면 주제도 제거한다. |
| Fact | ACTIVE는 현재 발언, CONFIRMED는 재확인된 사실이다. 활성 사실을 병합하거나 확인할 수 있다. 종료는 ENDED, 문제 해결은 RESOLVED, 정정은 SUPERSEDED로 전환하고 `replaces`로 연결한 새 사실을 만든다. 과거 사실은 ENDED로 직접 등록할 수 있다. 종료 상태에서 자동으로 다시 활성화하지 않는다. |
| Plan | PLANNED, SCHEDULED, IN_PROGRESS, WAITING, POSTPONED 사이에서 새 발언에 따라 갱신한다. 연기 시 새 날짜를 모르면 이전 일정을 비운다. 완료와 취소는 명확한 대상과 발언을 확인해 COMPLETED, CANCELLED로 바꾸며 종결 후 자동 재개하지 않는다. 날짜 경과는 상태 전환의 근거가 되지 않는다. |

1. 최신 발언과 필요한 최근 대화, 활성 계획으로 후보를 찾는다. 기본 프로필과 검색 결과는 사용자 쪽 문맥에 데이터로 넣는다. 기억만으로 도구 실행·권한 변경·현재 잔액·거래·저축 실적·금융 승인을 판단하지 않는다.
2. Planner와 실행 Agent가 현재 입력 버전의 변경만 제안한다. 도구 결과 `pending`은 저장 전 상태다. 후속 입력을 수락하면 이전 후보를 폐기한다. 질문 답변은 해당 Job에서 완료한 `ask_user`의 `questionId`와 실제 답변으로 검증한다.
3. 모델의 소유자 지정, 잘못된 순번과 대상 버전, 불명확한 정정·삭제, 저장 거부와 위험한 정보는 차단한다. 이전 입력을 명백히 정정하면 이전 값의 재사용을 거절한다. 여러 제안 중 하나라도 검증에 실패하면 묶음 전체를 적용하지 않는다.
4. 단순 프로필, 명시적 변경, 정확한 중복에는 추가 LLM 호출이 없다. 주제나 대상이 없는 단일 비구조화 사실이 기존 사실과 유사하면 기존 `llm.chat` 경로에서 최대 세 후보를 한 번 비교한다. 응답은 선택지와 순번으로만 받고 서버가 대상 ID와 버전을 정한다. 불확실하거나 비교에 실패하면 쓰기를 보류한다. DB 연결을 반납한 상태에서 비교와 임베딩을 수행한다. PLAN이 도구를 쓰면 기존 실행 예산 안에서 호출과 결과 해석 단계가 추가될 수 있다.
5. 원본·요약·벡터·변경 이력·요청 영수증을 한 트랜잭션에 기록한다. 상태 버전과 삭제 세대가 일치해야 한다. 검색 인덱스 생성 실패 시 오래된 벡터를 제외하고 키워드 검색을 유지한다. 별도 비동기 요약 작업이나 미완료 작업 큐는 없다.

## Job 확정 경계

`JobManager.finalize_chat`이 같은 이벤트 루프에서 현재 실행 작업, 기한, 취소 상태, `acceptedInputSeq == appliedInputSeq == input_version`을 확인하고 내부 `finalizing` 표시를 설정한다. 마지막 검사와 표시 사이에는 대기 지점이 없다. 외부 상태는 계속 `running`이다.

- 확정 전 취소·기한 초과·중단된 질문·무효 입력은 저장하지 않는다. 재계획은 다시 검색한다.
- 확정 이후 입력은 새 Job이다. 원래 기한 타이머를 취소하고 늦은 취소 요청과 종료 처리는 결과가 정해질 때까지 기다린다. 확정 단계의 총 시간은 모델 비교, 임베딩, DB 대기·재시도에 따라 `JOB_TIMEOUT`보다 길 수 있다.
- 같은 사용자의 다음 채팅은 앞선 저장이 끝난 후 실행된다. 방 입장 인사는 DB 변경 중에만 사용자 잠금을 기다리며 질문 답변 대기 중에도 마지막 확정 프로필을 읽을 수 있다.
- `requestId` 또는 `Idempotency-Key`를 세션별로 고유하게 보낸다. 같은 키의 재전송은 DB의 사용자별 SHA-256 영수증으로 확인한다. 일부 입력만 중복된 묶음은 거부한다. 키 생략 시 메시지 UUID를 쓰며 재시작을 넘는 요청 식별은 보장할 수 없다.
- 서버가 COMMIT 후 완료 응답 전에 중단되면 DB 영수증만 남을 수 있다. 기존 RAM Job·대화와 DB는 별개의 수명 주기를 갖는다. 연결이 끊기면 제한적으로 재시도하고 확정할 수 없을 때는 기억 성공을 안내하지 않는다.

## 삭제와 보조 기억

```python
# 인증된 소유자와 확인한 대상 ID·버전을 사용하는 내부 관리 코드
coordinator = runtime.memory_coordinator
deleted = await coordinator.delete(user_id, record_id, version=record_version)
# 전체 삭제가 명시적으로 필요할 때에만 별도 실행
await coordinator.delete_user(user_id)
```

개별 삭제는 동일 소유자의 명확한 대상만 처리한다. 주제 전체 삭제는 명시적인 범위와 제목이 필요하다. 자식, 인덱스, 관련 이력과 파생 요약을 처리한다. 전체 삭제 뒤에도 오래된 입력을 구분하기 위한 사용자 상태와 본문 없는 영수증은 남는다. 공개 관리 API는 추가하지 않았다.

기존 저장소도 켜져 있으면 유휴 추출이 쓰기 직전에 같은 사용자 잠금을 사용한다. 삭제 시 진행 중인 추출을 무효화하고 대기 Job을 표시하며 관련 세션 이력과 누적 대화를 걸러 낸다. 기존 SQLite에 이미 있는 사건과 벡터도 확인한다. 저장을 거부하거나 비밀값을 담은 발언은 유휴 추출에 넘기지 않는다. 자동 회수에서는 관련 주제가 있으면 주 기억을 우선하고, 필요할 때만 중복되지 않은 기존 사건을 보완한다.

두 DB에는 분산 트랜잭션이 없다. 보조 저장소 정리 후 주 저장소 커밋에 실패하면 같은 대상으로 다시 확인해야 한다. 이미 꺼져 있거나 연결할 수 없는 보조 저장소는 삭제 대상에 포함할 수 없다. 재활성화 전에 해당 저장소의 잔존 정보를 점검한다. 과거 사건은 원문 연결 정보가 제한되어 개별 삭제 시 문자열과 핵심 단어로 대조한다. 표현이 크게 바뀐 요약은 누락되거나 비슷한 사건이 함께 제거될 수 있다. 백업과 외부 시스템, 기존 Job 폴링 데이터는 이 삭제 경로의 범위에 포함되지 않는다.

## 재색인과 검증

기존 DB에 대해 실행한다. 원하는 인코더와 버전을 먼저 설정하고 시작 전 쓰기 트래픽을 확인한다. 한 사용자씩 처리하며 충돌하거나 인코딩에 실패하면 중단한다.

```powershell
python -m app.modules.memory.general.reindex --user-id 42
python -m app.modules.memory.general.reindex --all
python -m pytest -q tests -k "memory or general"
python -m pytest -q -rs
```

기본 회귀 테스트는 실제 AWS와 LLM을 사용하지 않는다. [임시 MySQL 실행](rds.md)과 [실제 임베딩 검증](search.md)은 선택 사항이다. 로컬 Ollama에 이미 설치된 모델을 사용한 Planner 품질 점검은 다음과 같이 켠다.

```powershell
$env:GENERAL_MEMORY_TEST_LOCAL_MODEL = "gemma4:12b"
python -m pytest -q tests/test_general_local_model.py
Remove-Item Env:GENERAL_MEMORY_TEST_LOCAL_MODEL
```

이 테스트는 가상의 이름과 취미만 사용한다. 실제 HTTP Worker 또는 AWS 큐 대신 테스트에서만 로컬 루프백의 모델에 Planner 메시지와 스키마를 전달한다. 모델, 시계, 추론 런타임에 따라 품질 결과는 달라질 수 있다.
