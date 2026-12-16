# 장기 기억 모듈

주 장기 기억인 [GeneralMemory 실행·관리](general.md), [Planner와 도구](agent.md), [검색과 임베딩](search.md), [DB 구조와 RDS 배포](rds.md), [구현 및 검증 보고서](report.md)를 참고한다. GeneralMemory를 켜면 삭제 작업은 `runtime.memory_coordinator`를 통해 실행한다.

## 기존 유휴 사건 기억

Fintris는 한 사용자가 여러 채팅방에서 이야기한 목표와 선호를 다음 채팅에서도 참고한다. 단기 대화 이력은 대화방별로 유지하고, 장기 기억에는 유휴 시점에 추출한 한국어 사건 요약을 저장한다. 예를 들어 여행방에서 제주 여행을 저축 목표로 정했다면 같은 사용자의 새 예산방에서도 그 목표를 찾을 수 있다.

## 모듈과 책임

| 위치 | 역할 |
|---|---|
| [chat_manager.py](../../app/agent/chat_manager.py), [chat_session.py](../../app/agent/chat_session.py) | 사용자 활동·Job 확인, 세션별 완료 대화 수집, 스냅샷 생성, 유휴 정리 취소와 재시도 |
| [contracts.py](../../app/modules/memory/contracts.py) | 소유자·스냅샷·사건 원본·질의·검색 결과 타입과 추출기, 저장소, 엔진 계약 |
| [service.py](../../app/modules/memory/service.py) | 기억 생성, 트랜잭션, 보관 한도, 검색 결과 소유권 재검사, 내부 관리 기능 |
| [extraction/llm.py](../../app/modules/memory/extraction/llm.py), [prompts.py](../../app/modules/memory/extraction/prompts.py) | 모델 호출을 주입받아 사건을 추출하고 앞서 언급한 사건을 정정 |
| [repository.py](../../app/modules/memory/repository.py) | SQLite 연결과 트랜잭션 경계, 사건 원본의 생성·조회·수정·삭제 및 보관 한도 조회 |
| [engines/vector/engine.py](../../app/modules/memory/engines/vector/engine.py), [encoder.py](../../app/modules/memory/engines/vector/encoder.py) | 사용자별 후보 검색, 인덱스 관리, 단어·글자 조각 인코딩과 코사인 유사도 |
| [factory.py](../../app/modules/memory/factory.py), [settings.py](../../app/core/settings.py), [runtime.py](../../app/core/runtime.py) | 환경 설정을 읽고 런타임당 하나의 서비스를 구성해 에이전트 관리자에 주입 |

```mermaid
flowchart LR
    chat["채팅 관리자"] --> memory["MemoryService"]
    memory --> extractor["LLMMemoryExtractor"]
    extractor -.-> worker["기존 llm.chat Worker"]
    memory --> repo["SQLiteMemoryRepository"]
    memory --> engine["VectorMemoryEngine"]
    repo --> records[("사건 원본과 스냅샷 처리 기록")]
    engine --> vectors[("벡터 인덱스")]
```

두 저장 영역은 같은 SQLite 파일에 있다. 서비스는 저장소에서 받은 트랜잭션을 엔진에도 전달한다. 추출은 기존 비동기 모델 호출을 이용하고, SQLite 작업과 벡터 계산은 작업 스레드에서 실행한다.

## 저장과 회수

```mermaid
sequenceDiagram
    participant Chat as 채팅 관리자
    participant Memory as MemoryService
    participant Extract as 사건 추출기
    participant Repo as 원본 저장소
    participant Engine as 검색 엔진
    Chat->>Memory: 유휴 세션 스냅샷
    Memory->>Repo: 처리했던 스냅샷인지 조회
    Memory->>Extract: 새 대화에서 사건 추출
    Extract-->>Memory: 사건 요약 목록
    Memory->>Chat: 쓰기 전 유휴 상태 재확인
    Memory->>Repo: 트랜잭션 시작 및 사건 원본 저장
    Memory->>Engine: 같은 트랜잭션에서 인덱싱
    Memory->>Repo: 한도 초과분 정리 및 커밋
    Memory-->>Chat: 처리한 스냅샷 확인
    Chat->>Memory: 소유자와 최신 채팅으로 검색
    Memory->>Engine: 해당 사용자의 후보 검색
    Engine-->>Memory: 관련 기억 ID 순서
    Memory->>Repo: 같은 소유자의 원본 조회
    Memory-->>Chat: 소유권과 범위를 확인한 요약문
```

- **수집**. 완료한 Job의 사용자 입력, 후속 채팅, 사용자에게 표시한 질문·답변과 최종 응답을 모은다. 실패·취소된 Job은 포함하지 않는다. 최근 모델 대화의 기본 한도는 세션당 12턴·48,000자다. 이번에 요약할 RAM 버퍼는 이 범위를 넘어선 완료 대화도 보존한다.
- **추출**. 기본 30분간 사용자 활동이 없고 실행·대기 중인 채팅 Job이 없으면 정리한다. 추출기는 세션별 원문을 10,000자·48개 발화 조각 단위로 나눠 기존 LLM에 보내고 사건마다 최대 320자의 요약을 만든다. 제안과 승인된 거래를 구분하라는 지침을 사용한다. 저장할 사건이 0개여도 스냅샷 처리는 완료된다.
- **복귀와 장애**. 모델 요약 중 새 활동이 생기면 요약을 취소한다. 이미 시작한 DB 쓰기는 트랜잭션 단위로 끝내고 성공한 스냅샷의 앞부분만 RAM에서 제거한다. 요약, 원본 저장, 인덱싱이 실패하면 대화를 보존해 다음 유휴 정리 때 재시도한다. 미처리 수신 이벤트가 있으면 채팅 엔진을 해제한 뒤에도 이벤트 Inbox와 논리 에이전트 ID를 유지한다.
- **검색**. 최신 사용자 메시지로 최초 계획과 재계획 시 기억을 찾는다. 기본 벡터 엔진은 최근 4,000자의 단어와 2·3글자 조각을 4,096차원 희소 벡터로 인코딩한다. 코사인 유사도 0.22 이상을 점수순으로, 동점이면 최신 사건순으로 고른다. 최근 사용자 발화와 겹치는 항목과 중복 요약을 제외한다. 모델에는 기존 형식의 `context.recalledMemories` 문자열 배열을 보낸다.

## 금융 스냅샷과 메시지 생성

거래·범위·카테고리·목표·후보 원본과 도구 실행 기록은 기억 입력이 아니다. 사용자가 직접 입력했거나 화면에 표시한 최종 제안 문장의 금액·이름은 대화 요약에 남을 수 있다. 과거 요약은 현재 금융 상태나 승인 증빙으로 쓰지 않는다. 거래 맥락 질문 생성 Job은 대화방을 열지 않으며 질문·답변을 기억으로 보내지 않는다. 채팅 중 ask_user 대화와 구별한다.

## 소유권과 데이터베이스

서버가 요청에서 확정한 양의 정수 `user_id`가 소유자다. `session_id`는 출처이며 앞뒤 공백을 포함한 원래 값을 유지한다. 양의 정수 검증 후 SQLite에는 문자열로 바인딩하므로 큰 사용자 ID도 보존된다. 질의 본문이나 모델 출력에 적힌 식별자로 소유자를 지정할 수 없다.

엔진은 SQL 후보를 만들 때부터 해당 사용자의 데이터만 조회한다. `scope="session"`이면 출처 세션까지 일치해야 한다. 서비스는 엔진에서 받은 ID를 동일 읽기 트랜잭션 안에서 소유자와 함께 조회하고, 반환된 원본의 ID·소유자·요청 범위를 다시 확인한다. 읽기 실패는 오류 종류만 로그에 남기고 채팅은 빈 기억으로 계속한다.

| 테이블 | 내용과 키 |
|---|---|
| `memory_batches` | `(user_id, session_id, batch_id)` 기본 키. 마지막 완료 Job ID를 스냅샷 ID로 사용한다. 사건이 0건이거나 모두 삭제된 뒤에도 같은 스냅샷을 다시 저장하지 않는다. |
| `memories` | 정수 `memory_id`, 소유자, 출처 세션, 배치, 사건 순번, 요약문, UTC 생성·수정 시각, JSON 메타데이터. 배치와 순번 조합은 소유자·세션 안에서 유일하다. |
| `memory_vectors` | `(user_id, memory_id)` 기본 키와 동일 복합 외래 키, 인코딩한 벡터, 인코더 버전, 인덱싱한 원본의 수정 시각. 원본 삭제 시 외래 키로 해당 벡터도 정리한다. |

원본·인덱스·배치 키·한도 정리는 하나의 쓰기 트랜잭션으로 커밋한다. 먼저 해당 사용자의 초과분을 정리하고 전체 한도를 넘으면 사용자 구분 없이 가장 오래 생성된 사건부터 정리한다. 배치 키에는 대화 본문을 저장하지 않는다. 이 키는 멱등성을 위해 사용자 기억 전체 삭제 시까지 남는다.

## 설정과 내부 관리

| 환경 변수 | 기본값 | 용도 |
|---|---|---|
| `CHAT_MEMORY_PATH` | 로컬 `data/agent-memory.sqlite3`, Docker `/var/lib/fintris/agent-memory.sqlite3` | DB 파일. 명시적 빈 값은 기능 비활성화 |
| `CHAT_IDLE_SECONDS` | `1800` | 마지막 활동 이후 유휴 정리 대상이 되는 시간 |
| `MEMORY_ENABLED` | `true` | 사건 저장·회수 사용 여부 |
| `MEMORY_ENGINE` | `vector` | 검색 엔진. 미등록 이름은 시작 오류 |
| `MEMORY_RECALL_SCOPE` | `user` | 같은 사용자의 모든 세션. `session`은 현재 세션만 검색 |
| `MEMORY_RECALL_LIMIT` | `3` | 기본 회수 건수 |
| `MEMORY_MAX_PER_USER` / `MEMORY_MAX_TOTAL` | `256` / `20000` | 사용자별·전체 사건 보관 한도 |

서비스는 채팅 LLM이 구성된 런타임에서 초기화한다. 내부 Python 호출 예시는 다음과 같다. 실제 사용자 ID는 신뢰할 수 있는 요청 또는 관리 작업에서 가져온다.

```python
from app.modules.memory.contracts import ConversationSnapshot, MemoryQuery

memory = runtime.memory
snapshot = ConversationSnapshot(user_id, session_id, job_id, messages)
await memory.remember(snapshot)
matches = await memory.recall(MemoryQuery(user_id, "지난번 여행 목표", session_id=session_id))
room_matches = await memory.recall(MemoryQuery(user_id, "여행", session_id=session_id, scope="session"))
```

내부 관리자는 `await memory.get(user_id, memory_id)`, `update(user_id, memory_id, content)`, `delete(user_id, memory_id)`로 특정 원본을 관리할 수 있다. 수정 시 해당 인덱스도 갱신된다. `await memory.rebuild_user(user_id)`는 한 사용자의 저장된 원본으로 현재 엔진의 인덱스를 다시 만든다. `await memory.delete_user(user_id)`는 해당 사용자의 커밋된 원본·현재 인덱스·배치 키를 삭제한다. 활성 채팅에 아직 남아 있는 대화는 이후에 새로운 기억이 될 수 있다. 관리 작업은 내부 호출로 제공한다.

## 엔진 추가와 MindMap 연동

1. `engines/` 아래에서 `MemoryEngine`의 `initialize`, `index`, `search`, `remove`를 구현한다. 엔진은 서비스가 넘긴 트랜잭션을 사용하고 커밋은 서비스에 맡긴다. 검색 결과는 엔진 고유 순서의 `MemoryHit` 목록이며 점수는 선택 사항이다.
2. 그래프 엔진에서는 노드와 연결의 양 끝을 같은 `user_id`로 제약하고 탐색 시작점·인접 노드 조회·학습 데이터와 캐시 키에도 소유자 경계를 적용한다. 출처 세션 제한을 요청받으면 같은 세션의 사건만 후보로 사용한다.
3. 전용 인덱스 테이블과 버전 정보를 추가하고 `memories`의 복합 키에 연결한다. 엔진이 비활성인 동안 생성·수정한 원본을 돌아왔을 때 재인덱싱하는 절차도 구현한다. 벡터 엔진은 시작 시 누락된 행, 인코더 버전 변경, 원본 수정 시각 변경을 확인한다.
4. [팩터리](../../app/modules/memory/factory.py)에 엔진 이름을 등록하고 기존 원본으로 인덱스를 구축한 뒤 `MEMORY_ENGINE`으로 선택한다. 채팅 관리자·Planner·Job·Worker 계약은 공통 서비스 인터페이스를 계속 사용한다. 외부 저장소나 별도 학습 프로세스를 사용할 경우에는 해당 시스템과 SQLite 사이의 커밋·재시도 설계를 먼저 마련해야 한다.

## 배포와 한계

이번 테스트 버전은 새 테이블을 만들어 사용한다. 기존 DB에 남은 실험 테이블은 자동 변환·삭제하지 않으며 이전 사건은 새 검색에 나타나지 않는다. 배포 시 컨테이너가 같은 볼륨의 DB 파일을 열어야 한다. 저장 전 RAM에만 있는 대화는 프로세스 재시작 시 유실된다. [볼륨 설정](../../README.md#docker와-ec2의-채팅-기억-보관)

SQLite는 쓰기를 직렬화하며 기본 벡터 검색 비용은 해당 사용자의 보관 사건 수에 비례한다. 표현이 크게 다른 동의어는 놓칠 수 있다. 요약 품질은 연결한 모델의 출력에 의존한다. 장애 점검 시에는 Worker 응답 형식, DB 쓰기 권한, 볼륨 경로와 실패한 연산 종류를 확인한다. 본문이나 사용자 금융 정보를 로그에 추가하지 않는다.

[메모리 회귀 테스트](../../tests/memory)에서 사용자 간 격리, 다른 세션 회수, 엔진 교체, 재시도와 취소, 저장 후 재시작을 확인할 수 있다.
