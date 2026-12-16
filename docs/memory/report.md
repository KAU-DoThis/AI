# GeneralMemory 구현 및 검증 보고서

작업 기준은 `feat/agent-sqs-runtime`의 `a203d3e`와 작업 시작 당시의 미커밋 파일이다. 운영 DB, AWS, 실제 `.env`와 `tools/mindmap`을 변경하지 않았다. Git 커밋과 푸시도 하지 않았다.

## 구현한 동작

[전체 아키텍처 Mermaid와 운영 절차](general.md) · [DB ERD와 RDS 인수인계](rds.md) · [에이전트 계약](agent.md) · [검색과 모델 검증](search.md)

```mermaid
flowchart LR
    Job["Coach Chat · JobManager"] --> Turn["AgentManager"]
    Turn --> Read["MemoryCoordinator"]
    Room["Coach Room"] -->|이름과 호칭| Read
    Read --> Primary["GeneralMemoryService"]
    Read --> Events["MemoryService · 유휴 사건"]
    Turn --> Decide["Planner"]
    Decide -->|DIRECT 또는 PLAN| Candidates["memoryActions"]
    Decide -->|PLAN| Tools["SimpleAgent"]
    Tools -->|save_memory| Candidates
    Tools -->|search_memory| Primary
    Candidates --> Seal["입력 버전 확정"]
    Seal --> Primary
    Primary --> Update["후보 검증 · 상태 변경 · 주제 갱신"]
    Primary --> Search["벡터 · BM25 · 시간 · RRF"]
    Primary --> DB[("SQLAlchemy Core · SQLite 또는 MySQL")]
    Events --> Legacy[("기존 SQLite")]
```

- **주 기억**은 호스트가 결정한 사용자 ID를 기준으로 공유한다. 프로필 키를 정확히 조회하고 관련 주제와 개별 사실, 현재 진행 중인 계획을 제한된 문맥에 넣는다. 방 입장에는 이름과 선호 호칭만 제공한다.
- **저장**은 Planner 또는 실행 도구가 후보를 제안하고 최종 입력을 확정한 뒤 수행한다. 서버가 발언 출처, 사용자 범위, 대상 버전, 허용 상태, 날짜와 민감정보를 검증한다. 중복은 유지하고 정정은 이전 사실과 새 사실을 연결한다. 해결·종료한 내용은 현재 요약에서 제외한다.
- **검색**은 해싱 또는 Qwen3의 유사도, 한국어·영어 BM25, 시간과 상태별 순위를 RRF로 결합한다. 관련성 하한과 한 단계 주제 확장을 적용한다. 인코더나 버전·차원이 다른 벡터는 비교하지 않는다.
- **호환성**은 기존 DIRECT/PLAN과 금융 도구 검증, 사용자별 직렬 실행, 질문 대기·재개, SQS 결과 검증 및 백엔드 Job 상태를 유지한다. 확정 전 입력은 재계획한다. 확정 후 입력은 새 Job으로 받으며 늦은 취소는 저장 결과를 기다린다. 기존 유휴 추출·재시도와 일반 기억은 독립적으로 켤 수 있다.
- **추가 LLM 호출**은 일반 대화, 프로필, 정확한 중복 및 명시적 변경에서 0회다. 주제나 대상이 없는 단일 사실과 기존 사실을 비교할 필요가 있으면 기존 큐로 최대 1회 추가한다. 기본 5초 제한이다. PLAN의 추가 도구 사용과 결과 해석은 기존 호출 예산을 소비한다. 유휴 추출 비용은 기존 설정에 따른다.

## 실제 DB와 배포

`memory_records`에 profile, topic, fact, plan을 함께 저장한다. 공통 소유권, 이력, 인덱스 참조를 복합 외래 키로 검증하기 위한 선택이다. `memory_user_state`에 사용자 버전과 삭제 세대, `memory_operations`에 본문 없는 요청 영수증, `memory_embeddings`에 벡터와 인코더 정보, `memory_revisions`에 변경 전 값을 둔다. Alembic은 `memory_schema_version`을 사용한다. 기존 세 테이블인 `memories`, `memory_vectors`, `memory_batches`는 유지한다.

`GENERAL_MEMORY_ENABLED=false`가 기본이다. 기존 도구 계약과 운영 저장 정책을 유지하면서 배포 시 켤 수 있도록 선택했다. `MEMORY_ENABLED`는 유휴 사건만 제어한다. 로컬은 `sqlite`와 `hashing`을 기본으로 사용한다. [환경변수별 기본값과 실행 명령](general.md)을 참고한다.

인프라 담당자는 AI 전용 `fintris_ai` 스키마, 마이그레이션 계정과 런타임 계정 분리, CA 번들과 엔드포인트 검증, 보안 그룹, 커넥션 한도, 백업과 삭제 절차를 준비한다. `MEMORY_DB_TYPE=mysql`을 지정해 `python -m alembic upgrade head`를 먼저 적용한다. 서버는 MySQL 시작 시 DDL을 실행하지 않는다. 단일 프로세스에서 고유한 요청 키와 SQS 결과 큐를 사용하고 배포 직후 이름 등록·조회·정정·삭제를 스테이징에서 확인한다.

## 검증 결과

각 행은 별도 실행이다. 겹치는 테스트의 통과 수를 합산하지 않는다.

| 대상 | 실제 결과 | 실행 조건 |
|---|---|---|
| 기존 테스트 기준선 | 945 통과, 1 건너뜀 | Windows, 프로젝트 가상환경 |
| 기본 전체 pytest | **1,030 통과, 9 건너뜀, 실패 0** | 49.84초. Unix 권한 1개, MySQL 5개, 로컬 대화 모델 2개, Qwen 임베딩 1개가 기본 제외됨 |
| MySQL 및 실제 대화 모델을 켠 전체 pytest | **1,037 통과, 2 건너뜀, 실패 0** | 56.08초. 임시 MySQL 8.4.13과 로컬 Gemma 4 12B 사용. Unix 권한과 별도 Qwen 임베딩 테스트가 제외됨 |
| 실제 Qwen 임베딩을 켠 검색 테스트 | **9 통과, 실패 0** | 11.83초. 로컬 Qwen3-Embedding-0.6B 가중치와 별도 설치된 torch·transformers를 사용해 CPU에서 검증 |
| SQLite 및 MySQL 공통 계약 | 두 DB에서 각각 5개 통과 | 실제 Alembic과 DB 사용. 서비스 저장·조회·종료·삭제, 버전·이력·재전송, FK와 롤백, 동시 변경, 연결 응답 유실 및 교착상태 재시도. 장애 일부는 주입 방식 |
| 실제 대화 모델 품질 점검 | Gemma 4 12B, Qwen3.5 9B 각각 두 사례 통과 실행 확인 | 합성 대화, 로컬 Ollama, 실제 Planner 프롬프트와 JSON 스키마, FakeSQS, 임시 SQLite. 운영 Worker는 미사용 |
| 의존성 및 변경 검사 | `pip check`, `git diff --check` 통과 | DB 의존성을 프로젝트 가상환경에 설치 |

**발견하고 수정한 문제**에는 일시적인 섭취를 선호로 오인하던 한국어 활용형 검사, 기억 기능이 없는 서비스 구성에서의 예외, 로컬 모델이 처리하지 못한 정규식과 후보 누락이 있다. 정규식의 시작과 끝을 명시하고 서버가 공백 출력을 다시 검증한다. 기존 테스트의 검증 기준은 변경하지 않았다. Qwen3.5는 일부 실행에서 후보를 생략하거나 JSON 객체를 연속 출력한 적이 있다. 두 시나리오의 성공 실행만으로 운영 모델의 추출 정확도나 일관성을 보장할 수 없다.

## 요청한 대화 시나리오

| 시나리오 | 확인 내용 | 근거 |
|---|---|---|
| 1. 이름 | 유휴 대기 없이 다른 방에서 조회, 재시작 후 유지, 이름과 호칭 분리 | `test_general_runtime.py`, `test_general_service.py`, `test_general_local_model.py` |
| 2. 취미 | 기타 연습에 F코드 어려움과 성공을 연결하고 이전 문제를 RESOLVED로 보존 | `test_general_service.py`. 실제 대화 모델은 취미 등록·다른 방에서 악기 회상까지 점검 |
| 3. 최신화 | 학원 수강만 종료하고 독학과 정정된 연습 장소를 우선 | `test_general_service.py` |
| 4. 일정 | 일정 변경, 연기 시 불확실한 날짜 제거, 이후 대기·완료·취소 | `test_general_service.py` |
| 5. 의미 검색 | 집세 질문에서 월세 사실을 회수하고 무관한 날씨 질문은 제외 | `test_general_retrieval.py`의 결정적 가짜 인코더와 별도 실제 Qwen CPU 실행 |
| 6. 재계획 | 도구 호출 후 이름 정정, 이전 후보와 뒤늦은 SQS 응답 무효화 | `test_general_runtime.py`, `test_general_jobs.py` |
| 7. 삭제 | 검색으로 대상 확인, 확정 후 삭제, 대기 중 유휴 추출 및 이전 요청의 재생성 차단 | `test_general_runtime.py`, `test_general_coordinator.py` |
| 8. 임의 추정 방지 | 여러 미완료 계획 중 대상을 특정하지 않은 성공 발언으로 완료 처리하지 않음 | `test_general_service.py` |

## 완료 구분과 한계

| 상태 | 범위 |
|---|---|
| 구현 및 검증 완료 | 채팅·방 입장 경로, 기억 도구, 저장 경계와 동시성, 두 DB와 마이그레이션, 검색·재색인·삭제, 해싱과 로컬 Qwen CPU, 합성 대화 테스트 |
| 구현 완료, 실제 환경 검증 필요 | 실서비스 Worker와 SQS, RDS 권한·TLS·장애 복구, 운영 트래픽에서의 풀 크기·검색 비용, GPU 추론 |
| 부분 구현 | 주제 요약은 유효한 사실을 최신순으로 조합한다. 의미 비교는 제한된 후보를 사용한다. 출처·민감정보·삭제 범위·응답 문구는 규칙 기반 검증과 모델 판단에 의존해 표현에 따른 오탐·누락이 가능하다. |
| 미구현 또는 요청 범위 밖 | MindMap·온라인 학습·자동 데이터 이관·외부 관리 API·다중 프로세스 Job 복구·두 DB 간 분산 트랜잭션 |
| 외부 환경 문제로 검증 불가 | Windows에서 Unix 파일 모드 테스트 1개. Docker 실행 파일이 없어 임시 로컬 MySQL을 사용했다. 실제 AWS 접근은 요청에 따라 제외했다. |

사용자별 전체 기억을 읽어 검색하므로 기록량에 따라 CPU와 메모리 사용량이 증가한다. 인덱스 생성 장애가 나면 키워드 검색으로 계속하고 명시적으로 재색인한다. 영수증과 이력의 보관 기한은 운영 전에 결정해야 한다. 확정 단계는 Job 취소 기한보다 길어질 수 있고, 프로세스가 종료되면 미확정 후보는 사라진다. COMMIT과 RAM 상태는 별개라서 재시도에는 같은 요청 키가 필요하다. 기존 보조 저장소의 자유 형식 요약은 개별 삭제 시 표현이 다르면 대응에 한계가 있다. 비활성 보조 저장소 재사용 전 잔존 데이터 점검과 삭제 복구 절차가 필요하다.

## 신규 파일 36개

- [alembic.ini](../../alembic.ini)
- [alembic/env.py](../../alembic/env.py)
- [alembic/script.py.mako](../../alembic/script.py.mako)
- [alembic/versions/gm_0001.py](../../alembic/versions/gm_0001.py)
- [app/modules/memory/coordinator.py](../../app/modules/memory/coordinator.py)
- [app/modules/memory/general/__init__.py](../../app/modules/memory/general/__init__.py)
- [app/modules/memory/general/actions.py](../../app/modules/memory/general/actions.py)
- [app/modules/memory/general/consolidation.py](../../app/modules/memory/general/consolidation.py)
- [app/modules/memory/general/contracts.py](../../app/modules/memory/general/contracts.py)
- [app/modules/memory/general/embeddings/__init__.py](../../app/modules/memory/general/embeddings/__init__.py)
- [app/modules/memory/general/embeddings/qwen.py](../../app/modules/memory/general/embeddings/qwen.py)
- [app/modules/memory/general/manager.py](../../app/modules/memory/general/manager.py)
- [app/modules/memory/general/policies.py](../../app/modules/memory/general/policies.py)
- [app/modules/memory/general/reindex.py](../../app/modules/memory/general/reindex.py)
- [app/modules/memory/general/repository/__init__.py](../../app/modules/memory/general/repository/__init__.py)
- [app/modules/memory/general/repository/database.py](../../app/modules/memory/general/repository/database.py)
- [app/modules/memory/general/repository/schema_v1.py](../../app/modules/memory/general/repository/schema_v1.py)
- [app/modules/memory/general/repository/sqlalchemy.py](../../app/modules/memory/general/repository/sqlalchemy.py)
- [app/modules/memory/general/retrieval/__init__.py](../../app/modules/memory/general/retrieval/__init__.py)
- [app/modules/memory/general/retrieval/hybrid.py](../../app/modules/memory/general/retrieval/hybrid.py)
- [app/modules/memory/general/retrieval/ranking.py](../../app/modules/memory/general/retrieval/ranking.py)
- [app/modules/memory/general/service.py](../../app/modules/memory/general/service.py)
- [app/tools/memory.py](../../app/tools/memory.py)
- [docs/memory/agent.md](../../docs/memory/agent.md)
- [docs/memory/general.md](../../docs/memory/general.md)
- [docs/memory/rds.md](../../docs/memory/rds.md)
- [docs/memory/report.md](../../docs/memory/report.md)
- [docs/memory/search.md](../../docs/memory/search.md)
- [tests/test_general_agent.py](../../tests/test_general_agent.py)
- [tests/test_general_coordinator.py](../../tests/test_general_coordinator.py)
- [tests/test_general_jobs.py](../../tests/test_general_jobs.py)
- [tests/test_general_local_model.py](../../tests/test_general_local_model.py)
- [tests/test_general_repository.py](../../tests/test_general_repository.py)
- [tests/test_general_retrieval.py](../../tests/test_general_retrieval.py)
- [tests/test_general_runtime.py](../../tests/test_general_runtime.py)
- [tests/test_general_service.py](../../tests/test_general_service.py)

## 수정 파일 22개

- [.dockerignore](../../.dockerignore)
- [.env.example](../../.env.example)
- [.gitignore](../../.gitignore)
- [Dockerfile](../../Dockerfile)
- [README.md](../../README.md)
- [app/agent/chat_manager.py](../../app/agent/chat_manager.py)
- [app/agent/chat_session.py](../../app/agent/chat_session.py)
- [app/core/jobs/inbox.py](../../app/core/jobs/inbox.py)
- [app/core/jobs/manager.py](../../app/core/jobs/manager.py)
- [app/core/jobs/store.py](../../app/core/jobs/store.py)
- [app/core/runtime.py](../../app/core/runtime.py)
- [app/core/settings.py](../../app/core/settings.py)
- [app/modules/agent/contracts.py](../../app/modules/agent/contracts.py)
- [app/modules/agent/planning.py](../../app/modules/agent/planning.py)
- [app/modules/agent/simple_agent.py](../../app/modules/agent/simple_agent.py)
- [app/modules/agent/tools.py](../../app/modules/agent/tools.py)
- [app/modules/memory/factory.py](../../app/modules/memory/factory.py)
- [app/modules/memory/service.py](../../app/modules/memory/service.py)
- [app/services/coach_room.py](../../app/services/coach_room.py)
- [app/services/handlers.py](../../app/services/handlers.py)
- [docs/memory/README.md](../../docs/memory/README.md)
- [pyproject.toml](../../pyproject.toml)
