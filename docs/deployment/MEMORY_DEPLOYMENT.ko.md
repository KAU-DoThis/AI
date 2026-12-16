# 이중 장기기억 배포 사양

[배포 순서](INFRA_DEPLOYMENT.ko.md) · [실제 모델 결과](verification/CORE.ko.md) · [자원 원자료](verification/resources.json) · 기존 개선 보고서는 개발 저장소의 `docs/memory/improvement/SUMMARY.ko.md`에 있다.

## 배포 구성과 처리 순서

| 항목 | GeneralMemory | MindMap |
|---|---|---|
| 입력 | 현재 Job의 실제 사용자 발언과 확인된 답변 | 같은 사용자의 한 세션에서 유휴 시 확정한 대화 묶음 |
| 기록 | Planner memoryActions 또는 save_memory 후보를 최종 버전에서 한 번만 Commit | 기존 LLMMemoryExtractor가 사건을 추출하고 사건 순번과 Qwen 특징을 같은 배치로 저장 |
| 회수 | 프로필·현재 상태·취미·계획·경험, 하이브리드 검색 | 학습된 D8의 순차 READ/STOP으로 선택한 과거 사건 |
| 모델 전달 | context.memory의 userProfile, relevantFacts, activePlans, pastPlans 등 | context.recalledMemories에 순서가 있는 과거 요약 목록 |
| 배포 설정 | classic 저장, dynamic 조회, 최대 15건 | 최대 5회 READ, 모델의 STOP 우선 |

사용자마다 현재 발언과 실제 금융 스냅샷을 우선한다. 현재 상태는 유효한 주 기억을 과거 사건보다 우선한다. 거래 승인 및 실제 잔액 판단에는 어느 기억도 근거가 될 수 없다. 각 모델 점수를 서로 비교하지 않는다. 두 조회를 동시에 시작하고 주 기억을 먼저 배치한다. 같은 정규화 문장은 제거한다. 의역 중복은 남을 수 있다. 회상 결과는 Planner와 실행 Agent가 공유하며 별도의 회수 LLM은 없다.

동적 조회는 운영 예시 기준 15건 이하는 예산 내 전체, 16~100건은 최근·검색·관련 Topic과 자식·열린 계획을 조합하고 100건 초과는 BM25·벡터·시간·계획을 RRF로 통합한다. 후보 상한은 30·30·10, 도구 결과는 최대 20이다. 8,000자 및 6,144토큰 상한으로 완결된 항목만 넣는다. 처리 서버에 정확한 Gemma 토크나이저가 없으므로 현재는 UTF-8 바이트 수를 보수적인 대용치로 사용한다. Qwen 토크나이저로 Gemma 토큰 수를 계산하지 않는다. 동일 모델의 로컬 tokenizer.json을 검증한 경우에만 GENERAL_MEMORY_TOKENIZER_PATH로 지정한다.

일반 대화는 기존 Planner 1회와 DIRECT 답변을 사용한다. 유휴 정리는 AgentManager가 30초마다 확인한다. 기본 1,800초 이상 활동이 없고 실행·대기 중인 채팅이 없는 경우 UserSession.unarchived의 세션별 대화를 ConversationSnapshot으로 고정한다. 새 대화가 도착해 유휴 조건이 깨지면 저장 직전 다시 검사한다. 기존 LLMMemoryExtractor는 최대 48개 메시지·10,000자 단위로 동작한다. 후속 묶음만 기존 사건을 정정할 수 있다. 이 호출은 주 기억을 복사하는 작업이 아니다. 배치 키로 중복을 방지하며 추출 실패 시 같은 원문을 프로세스에 남겨 다음 정리에서 재시도한다. **유휴 처리 전의 원문은 영속화되지 않는다.** 비정상 종료 시 잃을 수 있다.

## 모델 선정과 실제 구현

- 개발 저장소의 선정 보고서 `tools/mindmap/training/REPORT.ko.md`, training/policy.py, encoding.py, evaluate.py, export_selected.py, loader.py 및 체크포인트 내부 메타데이터를 대조했다. v1은 순차 시험문항이 없어 제외됐다. fintris-recall-ko-v2의 selected.pt는 seed 11, epoch 2, D8이다. 기존 연구의 3개 seed 시험 성적은 엄격 성공 75.2±0.3%, 순차 52.1±4.5%다. 서비스 대화 정확도와는 다르다.
- D8은 470,468개 파라미터, 투영 폭 128과 순서가 있는 GRU, 벡터장, 종료 판단 헤드를 사용한다. 질문과 최근 발언을 정규화해 시작하고 선택 기억을 순서대로 반영한다. 각 READ 판단에서 Euler 8회를 진행한 후 코사인으로 후보를 고른다. 선택 ID를 제외하고 모델의 다음 벡터를 이어 쓴다. 종료 확률 0.35 이상, 후보 소진 또는 최대 6회에서 정지한다. 서비스 상한은 기본 5회다.
- 학습된 D8은 명시적 그래프 이웃을 쓰는 B_graph와 다르다. 필요한 관계는 사건 본문과 특징 벡터, 세션·배치·순번 및 선택 이력으로 표현한다. 임의 간선이나 별도 그래프 DB를 추가하지 않았다. 순서별 사용자 상태는 요청 안에서만 생성한다.
- Qwen3-Embedding-0.6B 리비전 `97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3`, 1,024차원, 왼쪽 패딩, 마지막 토큰, FP32 L2 정규화다. D8은 BF16, SDPA, 학습 시의 질문 접두사와 줄바꿈으로 연결한 사용자·초불이 역할을 재현한다. 상태가 반영된 일반 사건 열을 사용한다. 기존 추출기는 구조화된 사건별 관계·시점 레이블을 주지 않으므로 변경·취소는 추출 문장으로 보존하고 실제 사건 날짜를 등록 시점으로 대체하지 않는다. 저장하는 DB 시간은 UTC 배치·수정 시각이다.
- 기존 연구가 외부에서 불러오는 mindmap_mvp/pretrained_control/run.py는 현재 저장소에 없었다. 학습 코드와 체크포인트의 검증 가능한 계약을 재현하고 서비스의 D8 입력 길이는 최대 2,048토큰, 최근 이력은 마지막 6개 항목으로 한정했다. 긴 문장의 완전한 인코딩 일치는 미검증이다. 동일한 로컬 임베딩을 넣어 연구 Policy와 서버의 선택 순서·종료를 3개 질의 × 3개 후보 규모로 대조했고 9개 모두 일치했다.
- 프로세스에서 런타임 하나가 CPU 모델을 로드한다. 두 엔진의 장치가 같고 주 기억도 Qwen이면 하나의 BF16 가중치를 공유한다. 질의 접두사, 길이 및 영구 특징은 분리한다. 과거 FP32 주 기억 인덱스는 BF16 버전과 일치하지 않는다. 불일치 행은 벡터 순위에서 제외되어 키워드·시간 경로만 쓴다. 기존 서비스 전환 시 아래의 재색인을 검토한다.
- PyTorch weights_only, 고정 SHA-256, strict 가중치 검사, eval 및 inference_mode를 사용한다. 모델 실행은 작업 스레드에서 수행하며 질의 임베딩과 D8 추론 동안 DB 연결을 반환한다. 일반 기억과 보조 저장 실패는 독립 처리한다. 체크포인트가 없거나 손상된 경우 MindMap을 사용할 수 없고 다른 기능은 계속 동작한다. 일반 벡터 검색을 MindMap으로 표시하지 않는다.

## 모델 준비

현재 작업 폴더의 models에 필요한 파일만 준비했다. 대용량 파일은 Git 및 Docker 이미지에 포함하지 않는다. 배포 담당자는 신뢰할 수 있는 별도 모델 아티팩트로 전송하고 검증한다. 추가 생성이나 학습은 필요 없다.

| 파일 | 크기 및 검증 |
|---|---|
| models/mindmap/selected.pt | 1,891,015바이트. SHA-256 `778854d67a5177b833470d9c307ccd48d115be744a0bc30be1e0995bc3d40505` |
| models/qwen3/model.safetensors | 1,191,586,416바이트. 함께 필요한 파일은 config.json, tokenizer.json, tokenizer_config.json, vocab.json, merges.txt |
| 전체 7개 | 1,209,360,255바이트. 도구에 고정된 해시 7개 모두 대조 완료 |

기본 입력은 `tools/mindmap/training/artifacts/fintris-recall-ko-v2/selected.pt`와 `~/.cache/huggingface/hub/models--Qwen--Qwen3-Embedding-0.6B/snapshots/97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3`다. Python 3.11 이상에서 서버 소스 루트를 기준으로 실행한다. 변환 없이 복사하고 기존 파일이 다르면 덮어쓰지 않는다.

```sh
# 학습 아티팩트와 캐시가 있는 준비 호스트
python tools/prepare_memory_models.py --destination models
# 또는 공급받은 두 경로로 생성
python tools/prepare_memory_models.py --checkpoint /input/selected.pt --snapshot /input/qwen3 --destination models
# EC2에 각 디렉터리를 넣은 후
python3 tools/prepare_memory_models.py --destination /srv/fintris/models --verify-only
```

컨테이너에 /models로 읽기 전용 마운트한다. Qwen 경로는 /models/qwen3, D8 경로는 /models/mindmap/selected.pt다. 프로세스에서 모델 파일을 수정하지 않으며 Hub 네트워크 접근을 끈다. 실행 환경의 모델 버전 전환은 컨테이너 재생성이 필요하다.

## 데이터베이스와 삭제

```mermaid
erDiagram
    memory_user_state ||--o{ memory_records : owns
    memory_user_state ||--o{ memory_operations : deduplicates
    memory_records ||--o| memory_embeddings : indexes
    memory_records ||--o{ memory_revisions : tracks
    memory_records o|--o{ memory_records : topic
    memory_records o|--o{ memory_records : replaces
    mindmap_batches ||--o{ mindmap_events : groups
    mindmap_events ||--o| mindmap_nodes : embeds
    memory_user_state {
        string user_key PK
        text user_id
        bigint version
        bigint epoch
    }
    memory_records {
        string user_key PK,FK
        string id PK
        string topic_id FK
        string replaces FK
        string kind
        string status
        text content
    }
    mindmap_batches {
        string user_key PK
        string batch_key PK
        text user_id
        text session_id
        text batch_id
        bigint epoch
        datetime created_at
    }
    mindmap_events {
        bigint memory_id PK
        string user_key FK
        string batch_key FK
        int event_index
        text content
        datetime updated_at
    }
    mindmap_nodes {
        string user_key PK,FK
        bigint memory_id PK,FK
        string encoder
        blob features
    }
```

같은 MEMORY_DB 설정을 사용한다. memory_schema_version은 Alembic 관리용 별도 테이블이다. mindmap_batches와 memory_user_state는 사용자 키와 삭제 세대를 비교하는 논리적 연결이다. 주 기억이 한 번도 없으면 세대 0으로 조회할 수 있으므로 두 표 사이에 외래 키를 강제하지 않는다. 보조 사건 특징은 little-endian FP32 4,096바이트다. MEMORY_MAX_PER_USER와 MEMORY_MAX_TOTAL은 유휴 사건에 적용되며 오래된 사건과 노드를 정리한다. 중복 방지 배치 이력은 별도이므로 테이블 증가량을 관찰한다.

- 소유자 키, 실제 ID, 세션 범위, 세대를 검사한 뒤 읽는다. 추론 뒤에 다시 조회해 변경·삭제된 내용은 사용하지 않는다. 현재 검색은 학습 정책의 사용자 후보 안에서만 실행한다.
- 일반 삭제 시 기존 저장 내용과 이력으로 관련 사건을 제거하고, 처리 중인 원문·대기 Job·이력의 재사용을 막는다. 직접 출처를 완전히 역추적할 수 없기 때문에 **해당 사용자의 삭제 전 보조 배치 전체를 조회에서 제외**한다. 관련 없는 과거 사건도 가려질 수 있다. 남은 구세대 행은 사용자 전체 삭제 전까지 물리적으로 존재할 수 있다. 재색인도 현재 세대만 읽는다.
- 주 기억을 찾지 못한 명시적 삭제 요청도 MindMap이 켜져 있으면 과거 보조 배치를 차단한다. 삭제 성공을 임의로 응답하지 않는다. 전체 삭제는 신뢰한 호스트의 MemoryCoordinator.delete_user를 사용한다. 두 기능이 켜져 있을 때 양쪽을 정리한다. D8이 꺼져 있어도 주 기억 전체 삭제 시 같은 DB의 보조 배치를 정리한다. 두 기능이 꺼진 상태나 주 기억을 비활성화한 상태에서는 통합 삭제를 처리했다고 가정하면 안 된다. 별도 공개 삭제 API는 추가하지 않았다.
- 이미 보관된 구형 vector SQLite 자료를 자동으로 RDS에 복사하지 않는다. D8 운영 중에는 이 파일을 읽지 않는다. 오래된 데이터를 별도 정리하기 전에는 구형 엔진을 다시 켜지 않는다.
- MySQL 운영에서는 DB 파일 볼륨이 필요 없다. 로컬 SQLite는 MEMORY_DB_TYPE=sqlite, MEMORY_DB_AUTO_CREATE=true, MEMORY_DB_PATH=/var/lib/fintris/general-memory.sqlite3, `-v fintris-memory:/var/lib/fintris`를 사용한다. 볼륨을 보존하고 첫 기동 전 UID 10001 쓰기 권한을 확인한다. SQLite는 단독 인스턴스 시험용이다.

### 네 가지 스위치

MEMORY_ENABLED=false로 기존 유휴 벡터 저장을 끈 상태가 기준이다. MINDMAP_ENABLED=true이면 MEMORY_ENGINE=vector, MEMORY_ENABLED 또는 CHAT_MEMORY_PATH 설정과 관계없이 유휴 경로 하나만 MindMap으로 연결한다. 플래그 변경 뒤 컨테이너를 재생성한다.

| GENERAL_MEMORY_ENABLED | MINDMAP_ENABLED | 동작 |
|---|---|---|
| false | false | 장기기억 없음 |
| true | false | 주 기억만 사용 |
| false | true | 유휴 사건만 사용, LLM 요청 큐 필요 |
| true | true | 두 저장소 독립 기록·동시 조회 |

MM 장애 시 MINDMAP_ENABLED=false, MEMORY_ENABLED=false로 기동한다. 기존 저장 데이터는 유지된다. Qwen 장애까지 지속되면 MEMORY_EMBEDDING_PROVIDER=hashing으로 완화할 수 있으나 기존 Qwen 벡터와 차원이 달라 그대로 재사용하지 않는다. 데이터베이스 자체가 불안정하면 두 플래그를 끄고 채팅만 유지하는 방안을 택한다. 기능을 끄는 것은 삭제가 아니다.

기존 인덱스의 인코더가 달라진 경우에만 백업 후 별도 점검 시간에 사용자별 GeneralMemoryService.rebuild_user를 실행한다. 사용자별 재생성 전 삭제 세대 및 실제 DB 대상을 검증한다. 신규 배포에는 필요 없다. D8 전용 노드는 기존 벡터 엔진의 특징을 재사용하지 않는다.

## 로컬 실측과 한계

Windows x86-64, AMD 12물리·24논리 코어, torch 2.15.0+cpu, transformers 4.57.3. 모드마다 새 Python 프로세스에서 앱과 Runtime을 시작했다. 가짜 큐와 임시 SQLite를 사용하고 실제 모델을 CPU에서 실행했다. Gemma 및 외부 Worker 메모리는 포함하지 않는다. 수치는 호스트의 RSS이며 Linux 컨테이너 상한과 다르다.

| 구성 | 시작 시 MiB | 실제 추론 후 MiB | 관찰한 peak MiB | 시간 |
|---|---:|---:|---:|---|
| 서버 기본 | 58.29 | — | 미측정 | 런타임 기동 13ms |
| GeneralMemory | 77.98 | 2,682.54 | 3,802.81 | 최초 FP32 Qwen 질의 8.29초, 직후 2,674.45 MiB |
| MindMap | 395.76 | 1,263.19 | 1,263.19 | D8 준비 2.27초, Qwen 로드 5.39초 |
| 동시 사용 | 395.20 | 1,274.09 | 1,274.09 | D8 준비 2.49초, 공유 BF16 Qwen 로드 5.53초. 총 기동 8.53초 |

모델 준비 시간에는 첫 torch import와 파일 검증이 포함된다. 메모리 매핑으로 시작 시 RSS와 실제 질의 후 값은 다르다. 주 기억 단독은 FP32, 동시 사용은 BF16 공유이므로 단순 합산할 수 없다. 두 엔진의 운영 예시와 동일한 CPU 장치, 주 기억 1건과 사건 4건에서 반복 5회 평균을 측정했다.

| 경로 | 벽시계 평균 | 프로세스 CPU 시간 평균 | D8 연산 평균 |
|---|---:|---:|---:|
| 주 기억만, 소규모 전체 주입 | 1.07ms | 0ms로 계측됨 | 해당 없음 |
| 보조 단독 | 76.04ms | 775.0ms | 3.12ms |
| 동시 조회 | 69.97ms | 784.37ms | 3.13ms |

CPU 시간은 여러 스레드의 합이며 Windows 계측 해상도와 다른 런타임 스레드가 포함된다. OMP_NUM_THREADS=4를 지정했어도 호스트 전체 코어 사용을 4개로 강제한 결과가 아니다. 샘플이 작아 동시 조회의 우위를 주장할 수 없다. Docker CLI, 대체 컨테이너 엔진과 WSL 배포판이 없어 이미지 크기는 미측정이다. EC2 2 vCPU·8 GiB와 4 vCPU·16 GiB는 각각 최소 시험 환경과 권장 시작 사양이며 동시 처리량은 Linux에서 별도 확인한다.

## 검증 결과와 배포 이후 과제

전체 pytest **1,129 통과, 7 건너뜀**. 실제 Gemma·Qwen과 D8이 포함됐다. 로컬 MySQL 8.4.4 별도 실행에서 저장소 관련 14개가 통과했다. 겹치는 테스트는 합산하지 않는다. 여기에는 앞서 건너뛴 MySQL 6개가 포함되고 Windows에서는 Unix 파일 권한 1개가 남았다. 기존 마이그레이션 테스트는 기대 리비전을 mm_0002로 변경하고 새 테이블의 실제 존재도 검사했다.

[최종 대화 기록](verification/CORE.ko.md)은 7/9다. 일시적인 Worker 500과 다단계 사건의 이른 STOP이 원인이었다. 핵심 재검증 3/3을 별도로 남겼다. 이후에는 의미상 중복과 요약 과장, 삭제 시 관련 없는 경험까지 가려지는 문제, 보조 사건별 출처 연결, 재시작 직전 미보관 세션 보호 및 Linux 부하 검증 순으로 개선한다. 평가 자료만으로 전체 서비스의 기억 정확도를 보장하지 않는다.
