# GeneralMemory DB 구조와 RDS 배포

대상은 AI 전용 `fintris_ai` 스키마다. 기존 백엔드와 RDS 인스턴스를 공유할 때도 데이터베이스, 계정, 접근 권한을 분리한다. 앱은 백엔드 테이블을 읽거나 변경할 필요가 없다. 아래 명령은 배포 담당자가 환경을 지정한 뒤 실행한다. 이 문서 작성 과정에서 운영 RDS에 접속하거나 AWS 리소스를 변경하지 않았다.

## 배포 전 합의할 항목

| 담당 | 확인 사항 |
|---|---|
| DB | MySQL 8.4 호환성, 전용 스키마와 계정, 연결 한도, 백업 및 복구 훈련, 보관 기간 |
| 네트워크 | 쓰기 가능한 RDS 엔드포인트 DNS, 포트, 앱과 마이그레이션 작업의 접근 경로, CA 파일 마운트 |
| 서비스 | 설정 주입, 단일 런타임 운영, 요청별 안정적인 `requestId`, 삭제 요청 처리와 재시도 주체 |
| 배포 | 마이그레이션 선행, 상태 확인, 두 세션 간 조회 시험, 장애 시 기능 플래그 및 이전 이미지 복귀 절차 |

### 인프라 설정

1. 관리자가 전용 스키마를 준비한다. 기본 문자 집합은 `utf8mb4`, 정렬 방식은 `utf8mb4_bin`을 사용한다. 기존 스키마에 같은 이름의 테이블이 있다면 먼저 소유 서비스와 구조를 대조한다.
2. 런타임에는 `fintris_ai`에 한해 `SELECT, INSERT, UPDATE, DELETE`를 부여한다. 별도 배포 계정에는 같은 범위에서 초기 마이그레이션에 필요한 `CREATE, INDEX, REFERENCES` 등을 추가한다. 이후 변경의 권한은 해당 리비전 SQL을 검토해 결정한다. 서버 구동에 관리자 계정을 쓰지 않는다.
3. RDS 보안 그룹에서 앱과 마이그레이션 작업의 보안 그룹만 DB 포트 접근을 허용한다. 공용 인바운드를 열지 않는다. [RDS 보안 그룹 안내](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Overview.RDSSecurityGroups.html)
4. [AWS 리전별 RDS 루트 CA 번들](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/UsingWithRDS.SSL.html)을 읽기 전용으로 마운트한다. 컨테이너의 UID 10001에서 읽을 수 있어야 한다. 실제 RDS DNS 이름으로 접속해야 PyMySQL이 인증서와 호스트명을 함께 검증할 수 있다. 루프백 외의 호스트에서 CA 설정이 비어 있으면 연결 엔진을 생성하지 않는다. CA 교체 전에 새 번들을 스테이징에서 시험한다.
5. DB 계정의 TLS 요구 사항을 확인한다. 인스턴스 전체의 [require_secure_transport](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/mysql-ssl-connections.require-ssl.html)를 변경할 경우 백엔드 등 다른 연결에도 영향이 있으므로 사전 협의한다. 저장 데이터와 백업 암호화, 백업 보존 기간, 운영 로그의 개인정보 노출 여부도 확인한다.

### 컨테이너에 주입할 값

아래는 배포 환경 예시다. `MEMORY_DB_HOST`에는 스테이징 또는 운영 대상의 실제 쓰기 엔드포인트를 주입한다. `MEMORY_DB_USER`, `MEMORY_DB_PASSWORD`는 해당 작업 전용 비밀 저장소에서 주입한다. 이미지나 저장소에 자격 증명을 넣지 않는다. 마이그레이션 명령은 프로세스 환경변수만 읽는다.

```dotenv
GENERAL_MEMORY_ENABLED=true
MEMORY_DB_TYPE=mysql
MEMORY_DB_AUTO_CREATE=false
MEMORY_DB_PORT=3306
MEMORY_DB_NAME=fintris_ai
MEMORY_DB_SSL_CA=/run/certs/rds-bundle.pem
MEMORY_DB_POOL_SIZE=4
MEMORY_DB_MAX_OVERFLOW=2
MEMORY_DB_POOL_TIMEOUT=3
MEMORY_DB_CONNECT_TIMEOUT=3
MEMORY_DB_READ_TIMEOUT=5
MEMORY_DB_WRITE_TIMEOUT=5
MEMORY_EMBEDDING_PROVIDER=hashing
```

- 프로세스당 기본 연결 상한은 상시 풀 4개와 초과분 2개를 합친 6개다. DB 작업은 짧게 유지하고 여러 사용자의 순간적인 경합만 추가 연결로 처리한다. 배포 중 동시에 존재하는 구·신 프로세스, 재인덱싱, 백엔드와 모니터링 연결도 전체 한도에 포함한다. 풀 대기와 최초 접속은 각각 3초, 읽기와 쓰기는 각각 5초로 시작한다. 개별 대기 제한이므로 전체 요청의 시간 제한과 다르다.
- 풀에서 꺼낼 때 연결을 확인하고 MySQL 연결은 생성 후 900초가 지났으면 다음 대여 시 교체한다. 교착 상태·잠금 시간 초과·일부 연결 장애는 짧은 대기 후 트랜잭션 전체를 최대 2회 재시도한다. 풀 고갈과 제약 조건 위반은 자동 재시도 대상에서 제외한다.
- MySQL은 자동 DDL을 실행하지 않는다. SQLite의 로컬 자동 초기화와 별개다. Docker 기본 경로는 `/var/lib/fintris/general-memory.sqlite3`다. SQLite를 컨테이너에서 유지하려면 `/var/lib/fintris`에 지속 볼륨을 연결하고 UID 10001에 필요한 권한을 부여한다.
- 해싱 인코더는 추가 모델 다운로드와 GPU 없이 동작한다. Qwen 사용 시 선택 의존성, 모델 파일, 메모리와 추론 시간을 별도로 검증한 후 인덱스를 재생성한다.

## 명시적 마이그레이션과 배포

루트 디렉터리 또는 배포 이미지의 `/app`에서 실행한다. 같은 대상에 배포 작업 하나만 실행한다.

1. 백업 및 복구 계획을 확인한다. 오프라인 SQL을 검토한다. `--sql`은 DB 연결 없이 설정한 DB 종류용 SQL을 출력한다. 첫 배포 전에는 대상의 `MEMORY_DB_TYPE=mysql`을 확인한다.

   ```sh
   python -m alembic upgrade head --sql
   ```

2. 배포 계정으로 대상 엔드포인트와 스키마를 재확인하고 마이그레이션을 적용한다. 최초 리비전은 `gm_0001`이다.

   ```sh
   python -m alembic current
   python -m alembic upgrade head
   python -m alembic current
   ```

3. 런타임용 자격 증명으로 전환해 구조 및 읽기 권한을 확인한다. 이 점검은 아래와 같이 MySQL을 명시한 상태에서 실행한다.

   ```sh
   python -c "from app.core.settings import Settings; from app.modules.memory.general.repository import Repository; s=Settings.from_env(); assert s.memory_db_type=='mysql' and s.memory_db_name=='fintris_ai'; r=Repository(s); r.initialize(); r.close()"
   ```

4. 앱을 기동한다. 기존 `/health`만으로는 기억 스키마와 실제 저장 성공을 판정할 수 없다. 스테이징 전용 사용자의 세션 A에서 프로필을 등록하고 Job 완료 직후 다른 세션 B에서 조회한다. 프로필을 정정하고 앱을 재시작한 뒤 새 값만 보이는지 확인한다. 삭제와 동일 요청 재전송까지 검증한다.
5. 장애 시 운영 계정의 연결 오류·인증서·풀 사용량·교착 상태·기억 저장 실패율과 응답 지연을 확인한다. SQL 원문에 바인드 값을 출력하거나 사용자 발언, 검색 내용, 요청 본문과 비밀번호를 수집하지 않는다. 공유 RDS에서는 백엔드 지연과 DB 부하도 관측한다.

**복구** 앱 문제는 `GENERAL_MEMORY_ENABLED=false` 또는 이전 이미지로 복귀해 격리한다. 기존 유휴 기억은 별도 설정인 `MEMORY_ENABLED`를 따른다. MySQL DDL 중간 실패 시 실제 생성된 테이블과 `memory_schema_version`을 대조하고 원인을 해결한 후 미적용 부분을 복구한다. 초기 리비전의 다운그레이드는 기억 데이터를 삭제하므로 명시적 보호가 있다. 운영 복구에 사용하지 않는다. 공유 인스턴스를 과거 시점으로 되돌리면 다른 서비스에도 영향이 가므로 복구용 별도 인스턴스에서 필요한 스키마와 삭제 이력을 대조한다.

## Docker MySQL 계약 테스트

테스트 전용 컨테이너만 사용한다. 애플리케이션의 `MEMORY_DB_*` 설정은 계약 테스트 대상 선택에 사용하지 않는다. 고정 호스트 `127.0.0.1`, 테스트 스키마 `fintris_ai_test`, 전용 사용자 `gm_test`와 아래 두 테스트 환경변수만 사용한다. 테스트가 이 스키마에 테이블과 임의 데이터를 쓴다.

다음 PowerShell 예시는 비어 있는 로컬 포트를 선택한 뒤 실행한다. 테스트용 임시 암호는 프로세스 환경으로만 전달한다.

```powershell
python -m pip install -e ".[test]"
$env:GENERAL_MEMORY_TEST_MYSQL_PORT = "13306"
$env:GENERAL_MEMORY_TEST_MYSQL_PASSWORD = [guid]::NewGuid().ToString("N")
$env:MYSQL_PASSWORD = $env:GENERAL_MEMORY_TEST_MYSQL_PASSWORD
$container = docker run --rm -d -p "127.0.0.1:$($env:GENERAL_MEMORY_TEST_MYSQL_PORT):3306" -e MYSQL_RANDOM_ROOT_PASSWORD=yes -e MYSQL_DATABASE=fintris_ai_test -e MYSQL_USER=gm_test -e MYSQL_PASSWORD mysql:8.4
if ($LASTEXITCODE -ne 0) { throw "임시 MySQL 시작 실패" }
try {
    $ready = $false
    for ($i=0; $i -lt 60; $i++) {
        docker exec $container mysqladmin ping -h 127.0.0.1 --silent 2>$null
        if ($LASTEXITCODE -eq 0) { $ready = $true; break }
        Start-Sleep -Seconds 1
    }
    if (-not $ready) { throw "임시 MySQL 준비 시간 초과" }
    python -m pytest tests/test_general_repository.py -q
} finally {
    docker stop $container
    Remove-Item Env:MYSQL_PASSWORD, Env:GENERAL_MEMORY_TEST_MYSQL_PASSWORD, Env:GENERAL_MEMORY_TEST_MYSQL_PORT
}
```

테스트 포트가 없으면 MySQL 공통 계약 사례만 건너뛴다. SQLite는 임시 파일로 실행한다. 로컬 MySQL 검증 범위에는 RDS 네트워크, 실제 CA 인증, 장애 조치와 운영 권한이 포함되지 않는다.

## ERD와 제약 조건

```mermaid
erDiagram
    memory_user_state ||--o{ memory_records : owns
    memory_user_state ||--o{ memory_operations : deduplicates
    memory_records o|--o{ memory_records : topic_id
    memory_records o|--o{ memory_records : replaces
    memory_records ||--o| memory_embeddings : indexes
    memory_records ||--o{ memory_revisions : archives
    memory_user_state {
        string user_key PK
        text user_id
        bigint version
        bigint epoch
    }
    memory_records {
        string user_key PK, FK
        string id PK
        string kind
        text content
        string status
        text session_id
        text source_id
        datetime created_at
        datetime updated_at
        bigint version
        string topic_id FK
        text title
        string key
        json keywords
        date valid_from
        date valid_to
        date scheduled_at
        string replaces FK
    }
    memory_embeddings {
        string user_key PK, FK
        string id PK, FK
        string encoder
        string version
        int dimension
        blob data
    }
    memory_revisions {
        string user_key PK, FK
        string id PK, FK
        bigint version PK
        datetime replaced_at
        json previous
    }
    memory_operations {
        string user_key PK, FK
        string operation_id PK
        string commit_token
        datetime applied_at
    }
    memory_schema_version {
        string version_num PK
    }
```

- 원본의 양의 정수 사용자 ID는 10진 문자열로 보존한다. `user_key`는 해당 문자열의 SHA-256 소문자 64자리로 고정해 큰 ID도 동일하게 인덱싱한다. 이 값은 익명화 수단이 아니다. 읽기와 변경 시 원본 ID도 확인한다. 기록의 `id`는 소문자 32자리 UUID 문자열이다.
- `memory_records`에 네 종류를 함께 두어 인덱스와 변경 이력이 같은 소유자·레코드를 복합 외래 키로 참조하도록 했다. `profile`만 `key`가 있고 `UNIQUE(user_key, key)`를 적용한다. `topic`에는 부모가 없다. `fact`와 `plan`은 `topic_id`가 필수다. 서버에서 부모 종류를 확인하고 DB는 `(user_key, topic_id)`, `(user_key, replaces)`가 해당 사용자의 레코드를 가리키도록 강제한다. 검색용 복합 인덱스는 모두 `user_key`로 시작하며 각각 `(kind, status, updated_at)`, `topic_id`, `replaces`, `scheduled_at`을 뒤에 둔다.
- `session_id`는 앞뒤 공백과 대소문자를 포함한 원문으로 저장한다. 영속 멱등성 비교에는 공백을 무시할 수 있는 SQL 문자열 비교 대신 요청 식별자에서 파생한 고정 길이 해시를 사용한다. 등록, 수정, 교체, 적용 시각은 UTC로 변환한다. MySQL은 `DATETIME(6)`을 사용한다. 실제 유효일과 예정일은 한국 기준 달력 날짜이며 불명확하면 `NULL`이다.
- `memory_embeddings`에는 레코드당 최대 한 벡터가 있다. 인코더와 버전은 각각 512자 이내이며 차원과 바이너리를 함께 저장한다. `memory_revisions`에는 교체 전 레코드의 JSON을 버전별로 저장한다. 레코드 삭제 시 둘 다 외래 키 연쇄 삭제를 적용한다. 파생 요약의 과거 내용은 별도로 제거한다.
- 사용자 상태 행의 `version`은 저장 순서, `epoch`는 삭제 경계다. MySQL의 행 잠금과 SQLite의 `BEGIN IMMEDIATE`로 변경을 직렬화한 뒤 두 값과 처리된 요청을 확인한다. 이전 버전이나 일부만 재전송된 묶음은 거절한다. 원본, 검색 벡터, 이력, 영수증과 사용자 버전은 같은 트랜잭션에 반영된다.
- `memory_operations`는 사용자와 요청 해시를 복합 기본 키로 사용한다. 동일 요청의 재전송은 본문을 다시 저장하지 않는다. COMMIT 응답 유실 후 재시도 시 같은 `commit_token`이 확인되면 직전 쓰기의 성공으로 판정한다. 모든 재시도에 실패하면 성공을 단정할 수 없다. 사용자 전체 삭제 후에도 재생성을 막기 위해 상태 행과 본문 없는 영수증은 남긴다. 영수증과 이력의 자동 만료는 없으므로 규모와 보관 정책을 별도 점검한다.
- Alembic이 `memory_schema_version`을 관리한다. 로컬 SQLite 자동 초기화만 사용하면 이 테이블은 아직 없다. `alembic upgrade head`로 초기 구조를 등록할 수 있다. 기존 `memories`, `memory_vectors`, `memory_batches`는 이전하거나 변경하지 않는다. 이후 스키마 변경은 초기 리비전이 참조하는 `schema_v1.py`를 그대로 두고 새 리비전에서 관리한다.
