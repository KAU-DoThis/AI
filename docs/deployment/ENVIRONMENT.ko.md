# 배포 환경변수 전체 목록

[실행서](INFRA_DEPLOYMENT.ko.md) · [원본 예시](../../.env.production.example)

서버가 읽는 설정과 내부 인증 변수 전체다. 예시 파일에 넣은 값은 운영 권장 시작값이며 로컬 기본값과 다를 수 있다. 빈 필수 항목은 실제 배포 시 주입한다. Dockerfile의 HF_HUB_OFFLINE=1, HF_HUB_DISABLE_TELEMETRY=1, TOKENIZERS_PARALLELISM=false, OMP_NUM_THREADS=4, PYTHONDONTWRITEBYTECODE=1, PYTHONUNBUFFERED=1은 런타임 라이브러리와 인터프리터에 적용된다.

| 이름 | 운영 예시 | 의미 |
|---|---|---|
| FINTRIS_INTERNAL_TOKEN | 빈 값 | Spring과 공유하는 내부 인증 토큰. 필수 비밀 |
| AWS_REGION | ap-northeast-2 | AWS 리전 |
| JEFF_REQUESTS_URL | 빈 값 | Jeff 분류 요청 큐 URL. 선택 |
| LLM_REQUESTS_URL | 빈 값 | LLM 요청 큐 URL. 대화와 사건 추출에 필수 |
| SEARCH_REQUESTS_URL | 빈 값 | 웹 검색과 문서 읽기 공통 요청 큐 URL. 선택 |
| MODEL_REPLIES_URL | 빈 값 | AI 전용 결과 큐 URL. 요청 큐가 있으면 필수 |
| JEFF_ALIAS | merchant-route | Jeff Worker의 모델 별칭 |
| LLM_ALIAS | gemma4:26b | LLM Worker의 모델 별칭 |
| SQS_WAIT_SECONDS | 10 | SQS long polling 초 |
| SQS_CONNECT_TIMEOUT | 3 | SQS 연결 제한 초 |
| SQS_READ_TIMEOUT | 15 | SQS 읽기 제한 초. long polling보다 커야 함 |
| MAX_PENDING | 128 | 프로세스의 미응답 모델 요청 한도 |
| MODEL_TIMEOUT | 60 | 모델 응답 대기 초 |
| JOB_QUEUE_SIZE | 128 | 대기 Job 상한 |
| JOB_CONCURRENCY | 8 | 동시 실행 Job 상한 |
| JOB_USER_LIMIT | 16 | 사용자별 Job 한도 |
| JOB_TIMEOUT | 120 | 대기 시간 포함 Job 제한 초. 사용자 답변 대기는 정지 |
| USER_ANSWER_TIMEOUT | 300 | 질문당 사용자 답변 허용 초 |
| JOB_CAPACITY | 2048 | 보관 Job 상한 |
| JOB_TTL | 3600 | Job 보관 초 |
| EVENT_LIMIT | 256 | 이벤트 보관 상한 |
| EVENT_TTL | 1800 | 이벤트 보관 초 |
| PLAN_LIMIT | 512 | 실행 계획 보관 상한 |
| PLAN_TTL | 86400 | 실행 계획 보관 초 |
| CHAT_IDLE_SECONDS | 1800 | 유휴 정리 문턱 초 |
| CHAT_MEMORY_PATH | 빈 값 | 기존 vector 사건 저장용 SQLite 경로. 빈 값으로 비활성화 |
| MEMORY_ENABLED | false | 기존 유휴 벡터 엔진 플래그 |
| MEMORY_ENGINE | vector | 기존 엔진 이름. MindMap 사용 시 선택되지 않음 |
| MEMORY_RECALL_SCOPE | user | 유휴 사건 회수 범위. user 또는 session |
| MEMORY_RECALL_LIMIT | 3 | 기존 vector 엔진 회수 수 |
| MEMORY_MAX_PER_USER | 256 | 사용자별 유휴 사건 상한 |
| MEMORY_MAX_TOTAL | 20000 | 전체 유휴 사건 상한 |
| MINDMAP_ENABLED | true | D8 유휴 사건 보조 엔진 활성화 |
| MINDMAP_DEVICE | cpu | D8 장치. cpu 또는 cuda. 현재 이미지는 CPU용 |
| MINDMAP_MODEL_PATH | /models/mindmap/selected.pt | 선정 체크포인트 파일 또는 해당 디렉터리 |
| MINDMAP_RECALL_LIMIT | 5 | D8 최대 READ 수 1~6 |
| GENERAL_MEMORY_ENABLED | true | 주 장기기억 사용 여부 |
| MEMORY_DB_TYPE | mysql | 주 기억과 D8 저장소. mysql 또는 sqlite |
| MEMORY_DB_PATH | /var/lib/fintris/general-memory.sqlite3 | 공용 SQLite 경로. mysql에서는 미사용 |
| MEMORY_DB_AUTO_CREATE | false | SQLite 개발용 자동 테이블 생성 |
| MEMORY_DB_HOST | 빈 값 | RDS의 DNS 엔드포인트. 필수 |
| MEMORY_DB_PORT | 3306 | MySQL 포트 |
| MEMORY_DB_NAME | fintris_ai | AI 전용 DB 이름 |
| MEMORY_DB_USER | fintris_memory | 서비스 계정명. 마이그레이션 파일에서는 별도 계정 |
| MEMORY_DB_PASSWORD | 빈 값 | DB 비밀번호. 필수 비밀 |
| MEMORY_DB_SSL_CA | /certs/global-bundle.pem | 컨테이너 내부 RDS TLS CA 번들 경로 |
| MEMORY_DB_POOL_SIZE | 4 | 엔진별 기본 풀 크기 |
| MEMORY_DB_MAX_OVERFLOW | 2 | 엔진별 추가 연결 수 |
| MEMORY_DB_POOL_TIMEOUT | 3 | 풀 획득 제한 초 |
| MEMORY_DB_CONNECT_TIMEOUT | 3 | DB 연결 제한 초 |
| MEMORY_DB_READ_TIMEOUT | 5 | MySQL 읽기 제한 초 |
| MEMORY_DB_WRITE_TIMEOUT | 5 | MySQL 쓰기 제한 초 |
| MEMORY_EMBEDDING_PROVIDER | qwen | 주 기억의 임베딩 방식. qwen 또는 hashing |
| MEMORY_EMBEDDING_MODEL | /models/qwen3 | Qwen 파일의 로컬 폴더 또는 로컬 Hub 캐시 모델명 |
| MEMORY_EMBEDDING_REVISION | 97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3 | D8 학습과 일치해야 하는 Qwen 리비전 |
| MEMORY_EMBEDDING_DEVICE | cpu | 주 기억 임베딩 장치 |
| GENERAL_MEMORY_RECALL_LIMIT | 5 | 기존 검색에서 Fact 상한 |
| GENERAL_MEMORY_TOPIC_LIMIT | 2 | 기존 검색에서 Topic 상한 |
| GENERAL_MEMORY_ACTIVE_PLAN_LIMIT | 3 | 기존 검색에서 계획 목록별 상한 |
| GENERAL_MEMORY_CONTEXT_MAX_CHARS | 8000 | 기억 Context의 문자 상한 |
| GENERAL_MEMORY_CONTEXT_MAX_TOKENS | 6144 | 기억 Context의 토큰 상한. 미지정 토크나이저에서는 UTF-8 바이트 수로 제한 |
| GENERAL_MEMORY_TOKENIZER_PATH | 빈 값 | 선택한 대화 모델의 로컬 tokenizer.json 경로. 미지정 가능 |
| GENERAL_MEMORY_WRITE_POLICY | classic | 저장 정책. auto는 classic, open은 완화 모드 |
| GENERAL_MEMORY_SEARCH_POLICY | dynamic | 검색 정책. auto는 Qwen에서 dynamic, Hashing에서 classic. wide와 all도 선택 가능 |
| GENERAL_MEMORY_BM25_CANDIDATES | 30 | 확장 BM25 후보 수 |
| GENERAL_MEMORY_VECTOR_CANDIDATES | 30 | 확장 벡터 후보 수 |
| GENERAL_MEMORY_RECENT_CANDIDATES | 10 | 확장 최근 후보 수 |
| GENERAL_MEMORY_AUTO_LIMIT | 15 | 자동 주입 수. 전체 제공 모드는 예산 우선 |
| GENERAL_MEMORY_TOOL_LIMIT | 20 | search_memory 도구 최대 반환 수 |
| GENERAL_MEMORY_SMALL_RECORDS | 15 | 동적 전체 제공 규모 상한 |
| GENERAL_MEMORY_MEDIUM_RECORDS | 100 | 동적 혼합 회수 규모 상한 |
| GENERAL_MEMORY_VECTOR_MIN_SCORE | 0.20 | 확장 검색 최소 벡터 코사인 |
| GENERAL_MEMORY_CONSOLIDATION_ENABLED | true | 기존 복잡한 의미 비교 경로 사용 여부 |
| GENERAL_MEMORY_CONSOLIDATION_TIMEOUT | 5 | 의미 비교 제한 초 |
| CHAT_INPUT_LIMIT | 256 | Job당 입력 메시지 수 한도 |
| CHAT_INPUT_CHARS | 32000 | Job당 누적 입력 문자 한도 |
| CHAT_PLAN_MAX_STEPS | 6 | 실행 계획 단계 한도 |
| CHAT_PLAN_USE_MODEL_TITLES | true | 모델이 쓴 계획명과 단계명을 Job과 계획 이력에 표시한다. false로 설정하면 서버가 정한 문구를 사용한다. |
| CHAT_MAX_MODEL_CALLS | 12 | Job당 모델 호출 한도 |
| CHAT_MAX_TOOL_CALLS | 12 | Job당 도구 호출 한도 |
| CLASSIFY_QUESTION_THRESHOLD | 0.7 | 가맹점 분류 추가 질문 기준 |
| CLASSIFY_FUZZY_MIN_SCORE | 90 | 문자열 분류 일치 기준 |
| JEFF_TIMEOUT | 5 | Jeff 제한 초 |
| SLM_TIMEOUT | 10 | 소형 모델 제한 초 |
| JEFF_COOLDOWN | 60 | Jeff 재시도 대기 초 |
| SLM_COOLDOWN | 60 | 소형 모델 재시도 대기 초 |
| JEFF_ASK_THRESHOLD | 0.2 | Jeff 추가 질문 판단 기준 |
