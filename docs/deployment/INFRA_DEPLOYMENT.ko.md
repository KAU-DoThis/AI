# Fintris AI 서버 배포 인계서

**판정은 스테이징 인계 가능, 운영 전환 보류다.** Windows에서 실제 모델과 임시 MySQL은 확인했다. Linux Docker 이미지 빌드, EC2 역할·네트워크, RDS TLS와 운영 규격 Worker 왕복은 아직 검증하지 않았다. 다음 절차는 신규 환경을 기준으로 한다. 기존 운영 인스턴스나 DB에 자동으로 적용한 내용은 없다.

[체크리스트](INFRA_CHECKLIST.ko.md) · [기억 구성과 ERD](MEMORY_DEPLOYMENT.ko.md) · [실제 대화](verification/CORE.ko.md) · [운영 변수 원본](../../.env.production.example)

## 구성

```mermaid
flowchart LR
  U[앱] --> S[Spring 백엔드]
  S -->|HTTPS 내부 인증| P[내부 프록시 또는 ALB]
  P -->|TCP 8000| A[EC2 Docker / AI 서버 1개]
  A -->|TLS 3306| D[(RDS MySQL / fintris_ai)]
  V[읽기 전용 Qwen3 및 D8] --> A
  A -->|SendMessage| Q[LLM 요청 SQS]
  Q --> W[별도 Gemma Worker]
  A -. 선택 .-> X[Jeff 및 Web 개별 요청 큐]
  X -.-> Y[해당 Worker]
  W --> R[AI 전용 공통 결과 큐]
  Y --> R
  R -->|ReceiveMessage / DeleteMessage| A
```

Job, 사용자 직렬 처리, 대화 이력, 진행 이벤트, 결과 대기 목록과 아직 추출하지 않은 대화는 프로세스 메모리에 있다. 컨테이너 **1개, Uvicorn worker 1개, 전용 결과 큐 1개**를 유지한다. 같은 큐를 구·신 서버가 동시에 소비하면 상대방의 응답을 가져갈 수 있다. 다중 복제와 무중단 교체는 이 구성의 보장 범위 밖이다.

## 1. 인프라

| 구분 | 준비할 리소스 |
|---|---|
| 최소 제안 | x86-64 Linux, m7i.large, 2 vCPU, 8 GiB RAM, 암호화 gp3 30 GiB. 저동시성 스테이징 기준 |
| 권장 시작점 | m7i.xlarge, 4 vCPU, 16 GiB RAM, gp3 50 GiB. CPU 추론과 배포 중 두 이미지 보관 여유 포함 |
| 데이터베이스 | 동일 VPC의 프라이빗 RDS MySQL 8.4, InnoDB, utf8mb4, 백업 및 시점 복구. 두 기억에 하나의 AI 전용 DB |
| 네트워크 | AI 8000 인바운드는 내부 프록시·ALB의 보안 그룹만 허용한다. RDS 3306은 서버 및 별도 마이그레이션 실행 주체의 보안 그룹만 허용한다. 인터넷에서 두 포트 접근을 차단한다 |
| 아웃바운드 | RDS 3306, 리전 SQS 443, VPC DNS, 이미지·파일 공급 경로. 프라이빗 서브넷은 SQS 인터페이스 엔드포인트 또는 승인된 NAT, 이미지 레지스트리 접근을 준비한다. 모델은 실행 중 네트워크로 내려받지 않는다 |
| 인증 | EC2 인스턴스 프로필, IMDSv2 필수. 컨테이너에서 역할을 가져오도록 브리지 환경의 응답 hop limit을 검증한다. 필요 시 2 사용. 액세스 키를 환경 파일에 적지 않는다 |

사양은 [EC2 인스턴스 규격](https://docs.aws.amazon.com/ec2/latest/instancetypes/gp.html)과 [로컬 자원 실측](MEMORY_DEPLOYMENT.ko.md)을 바탕으로 한 시작점이다. 처리량 보장은 없다. [IMDS 설정](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/configuring-instance-metadata-options.html)도 확인한다. Gemma 추론 서버와 GPU는 별도다.

### 요청·응답 큐

같은 리전의 Standard 큐 URL을 사용한다. AI 프로세스는 큐를 생성하지 않는다. 각 요청 큐와 결과 큐는 서로 달라야 한다.

| 환경변수 | 송신 → 소비 | 용도 |
|---|---|---|
| LLM_REQUESTS_URL | AI → LLM Worker | llm.chat, Planner·실행·유휴 사건 추출. 배포 필수 |
| MODEL_REPLIES_URL | 모든 Worker → 이 AI 인스턴스 | 요청 봉투 reply_to와 동일. 모든 요청에 공통 |
| JEFF_REQUESTS_URL | AI → Jeff Worker | jeff.decide 분류가 필요한 경우 |
| SEARCH_REQUESTS_URL | AI → Web Worker | web.search와 web.fetch를 동일 큐에서 처리하는 경우 |

모델 별칭 gemma4:26b의 실제 Worker 매핑과 구조화 응답 지원을 확인한다. Worker는 요청 ID, 만료 시간과 응답 큐를 보존해야 한다. 결과 큐의 가시성 제한과 요청 큐의 처리 시간을 별도로 정하고, 요청 가시성은 실제 작업 시간보다 길게 하거나 Worker에서 연장한다. DLQ와 오래된 메시지 경보를 구성한다. 운영 Worker의 문법 오류 분류가 미지원이면 [호환 패치](../memory/improvement/reproduce/structured.patch)를 별도 검토·적용한다. 일반 INFERENCE_FAILED는 자동 재시도가 없다.

AI용 인스턴스 역할 예시다. ACCOUNT와 이름을 할당받은 큐 ARN으로 교체한다. 선택 큐에는 같은 송신 권한만 추가한다. Worker는 자기 요청 큐의 수신·삭제 및 응답 큐 송신 권한이 필요하다. 고객 관리 KMS 키를 쓰면 별도 키 정책과 필요한 KMS 권한을 검증한다. [SQS 작업별 IAM 권한](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-api-permissions-reference.html)

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Effect": "Allow", "Action": "sqs:SendMessage",
     "Resource": ["arn:aws:sqs:ap-northeast-2:ACCOUNT:fintris-ai-llm"]},
    {"Effect": "Allow", "Action": ["sqs:ReceiveMessage", "sqs:DeleteMessage"],
     "Resource": "arn:aws:sqs:ap-northeast-2:ACCOUNT:fintris-ai-replies"}
  ]
}
```

## 2. RDS 준비

DB 관리자가 별도로 생성한 계정에 아래 권한을 부여한다. 호스트 부분은 해당 계정에 맞춰 제한한다. 비밀값은 비밀 관리 시스템에서 발급하고 두 계정 모두 TLS를 요구한다. RDS DNS 엔드포인트를 호스트에 넣는다. [RDS용 신뢰 번들](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/UsingWithRDS.SSL.html)을 최신으로 확보해 /srv/fintris/certs/global-bundle.pem에 둔다. 원격 호스트는 CA와 호스트 이름을 검증한다.

```sql
CREATE DATABASE IF NOT EXISTS fintris_ai CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;
GRANT SELECT, INSERT, UPDATE, DELETE ON fintris_ai.* TO 'fintris_memory'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES
  ON fintris_ai.* TO 'fintris_migrator'@'%';
```

GeneralMemory와 MindMap은 별도 커넥션 풀을 쓴다. 예시 설정은 각각 4+2이므로 한 서버에서 합산 최대 12개와 마이그레이션·모니터링용 여유를 확보한다. 배포 전 백업과 복원 절차를 점검한다. 사전 생성한 MySQL 테이블이 있으나 버전 이력이 없는 경우 스키마를 먼저 대조한다. 자동 stamp나 강제 초기화를 하지 않는다.

## 3. 아티팩트 및 환경 파일

### 인계 묶음으로 신규 설치할 때

서버 묶음 `fintris-ai-deploy.tar.gz`에는 소스, Docker 설정, 마이그레이션, 운영 예시, 문서와 선택적 Worker 패치가 있다. `fintris-ai-models.tar`에는 D8과 Qwen 파일 7개만 있다. 두 파일과 `SHA256SUMS`를 접근이 제한된 경로로 전달한다. 신뢰한 발급본과 체크섬 파일을 먼저 대조한다. 아래 예시는 세 파일이 있는 디렉터리에서 새 설치에 사용한다. 기존 모델을 교체할 때는 새 버전 디렉터리에 풀고 검증 후 마운트 원본을 전환한다.

```sh
set -eu
sha256sum -c SHA256SUMS
mkdir fintris-ai-release
tar -xzf fintris-ai-deploy.tar.gz -C fintris-ai-release
sudo install -d -m 0755 /srv/fintris
sudo tar --keep-old-files --no-same-owner -xf fintris-ai-models.tar -C /srv/fintris
cd fintris-ai-release
python3 tools/prepare_memory_models.py --destination /srv/fintris/models --verify-only
```

호스트 검증 스크립트에는 Python 3.11 이상이 필요하다. 이후 명령은 `fintris-ai-release` 안에서 실행한다. 배포 묶음과 전체 저장소 모두 같은 빌드 절차를 쓴다.

### 호스트에 디렉터리와 설정 만들기

서버 소스 루트에서 실행한다. 모델 7개와 검증 도구는 [배치 안내](MEMORY_DEPLOYMENT.ko.md)를 따른다. /srv/fintris/models, /srv/fintris/certs는 컨테이너 UID 10001이 읽고 디렉터리를 탐색할 수 있어야 한다. 실제 환경 파일은 빌드 컨텍스트 밖에 둔다.

```sh
sudo install -d -m 0755 /srv/fintris /srv/fintris/certs /srv/fintris/models
sudo install -d -m 0700 /etc/fintris
# 신규 설치에서만 빈 템플릿을 복사한다. 기존 환경은 보존한다.
sudo test -e /etc/fintris/ai.env || sudo install -m 0600 .env.production.example /etc/fintris/ai.env
```

비밀 관리 도구로 ai.env의 빈 필수 항목을 채운다. migration.env에는 MEMORY_DB_ 접두사의 동일 DB 설정과 마이그레이션 전용 계정·비밀번호만 둔다. Docker env-file은 줄마다 KEY=value 형식이다. 실제 토큰과 DB 암호는 저장소, 명령 이력, CI 출력에 남기지 않는다. Spring과 AI가 같은 긴 무작위 FINTRIS_INTERNAL_TOKEN을 사용한다. 서비스 간 구간은 TLS로 보호하고 액세스 로그에 헤더·본문·쿼리를 보관하지 않는다.

## 4. 빌드와 마이그레이션

호스트에 Docker Engine과 빌드용 PyPI·PyTorch CPU 인덱스 접근이 필요하다. 빌드에는 앱, 패키지 설정과 Alembic 파일만 허용한다. 이미지 태그를 릴리스별로 변경하고 성공 후 실제 digest와 크기를 기록한다.

```sh
IMAGE=fintris-ai:memory-01
sudo docker build --platform linux/amd64 -t "$IMAGE" .
sudo docker image inspect "$IMAGE" --format '{{.Id}} {{.Size}}'
sudo docker run --rm "$IMAGE" python -c 'import app.main, torch, transformers; print(torch.__version__, transformers.__version__)'
sudo docker run --rm --env-file /etc/fintris/migration.env \
  -v /srv/fintris/certs:/certs:ro "$IMAGE" alembic upgrade head
sudo docker run --rm --env-file /etc/fintris/migration.env \
  -v /srv/fintris/certs:/certs:ro "$IMAGE" alembic current
```

current는 mm_0002가 정상이다. 신규 설치에서는 gm_0001을 거친다. 이미 gm_0001이면 보조 테이블만 추가한다. MEMORY_DB_AUTO_CREATE=false를 유지한다. 시작 시 테이블을 만들기 위해 서비스 계정에 DDL을 부여하지 않는다.

## 5. 실행과 연동 확인

단일 컨테이너만 실행한다. 아래 예시는 내부 ALB가 대상 EC2의 8000 포트로 직접 접근하고 보안 그룹이 이를 제한하는 구성이다. 동일 호스트 TLS 프록시를 쓰면 포트 매핑을 127.0.0.1:8000:8000으로 한정한다.

```sh
sudo docker run -d --name fintris-ai --restart unless-stopped \
  --env-file /etc/fintris/ai.env -p 8000:8000 \
  -v /srv/fintris/models:/models:ro -v /srv/fintris/certs:/certs:ro \
  --log-opt max-size=20m --log-opt max-file=5 "$IMAGE"
sudo docker inspect fintris-ai --format '{{.State.Health.Status}}'
sudo docker logs --tail 80 fintris-ai
```

다음은 격리된 스테이징 계정으로 수행한다. jq와 curl이 필요하다. 로컬 루프백 이외에는 승인된 HTTPS 주소를 쓴다. FINTRIS_INTERNAL_TOKEN은 별도 비밀 주입으로 현재 셸에 제공한다. 아래 함수는 토큰을 curl 인자로 전달하지 않는다.

```sh
BASE=http://127.0.0.1:8000
curl -fsS "$BASE/health"
internal() {
  printf 'X-Internal-Token: %s\n' "$FINTRIS_INTERNAL_TOKEN" | curl -fsS -H @- "$@"
}
internal "$BASE/internal/ai/memory/status"
RID=$(cat /proc/sys/kernel/random/uuid)
BODY=$(jq -nc --arg req "$RID" '{requestId:$req,userId:900001,sessionId:"stage-a",text:"요즘 바이올린을 배우고 있어."}')
ACCEPTED=$(internal -H 'Content-Type: application/json' -H "Idempotency-Key: $RID" \
  --data "$BODY" "$BASE/internal/ai/coach/chat")
STATUS=$(printf '%s' "$ACCEPTED" | jq -er '.statusUrl')
case "$STATUS" in /internal/ai/jobs/*) ;; *) exit 1 ;; esac
for attempt in $(seq 1 125); do
  JOB=$(internal "$BASE$STATUS") || break
  STATE=$(printf '%s' "$JOB" | jq -er '.status') || break
  case "$STATE" in queued|running) sleep 1 ;; *) break ;; esac
done
printf '%s' "$JOB" | jq '{status,error,text:.result.text}'
```

/health의 ok는 생존 확인이다. 내부 상태에서 generalState와 mindmap.state가 모두 ready인지 별도 확인한다. 채팅 접수는 HTTP 202다. completed와 실제 응답을 확인한다. waiting_for_user면 해당 사용자의 응답이 필요하다. 오류 시 상태 URL 전체를 유지하고 사용자·세션을 바꾸지 않는다. 새 requestId와 stage-b로 같은 사용자의 악기를 물어 즉시 저장을 점검한다. 별도 시험에서 유휴 정리와 재기동 후 D8 호출 수의 증가를 확인한다.

## 6. 재배포와 장애 대응

1. 새 요청을 차단하고 진행·대기 중인 Job과 ask_user를 마무리한다. 아직 유휴 저장이 안 된 대화는 강제 종료 시 사라진다. 마지막 대화 후 유휴 문턱과 정리 주기, 추출 완료를 확인한다.
2. 이전 이미지 digest, 환경·모델 버전과 RDS 복구 지점을 남긴다. 정리 후 `sudo docker stop -t 150 fintris-ai`, `sudo docker rename fintris-ai fintris-ai-previous`, `sudo docker update --restart=no fintris-ai-previous` 순으로 이전 컨테이너를 보존한다.
3. 마이그레이션과 신규 실행, 위 연동 확인 후 유입을 재개한다. 실패하면 신규 컨테이너를 중지하고 자동 재시작을 해제한 뒤 호환되는 이전 이미지와 환경을 복원한다. 테이블을 삭제하는 downgrade는 배포 롤백 절차에 쓰지 않는다.
4. 프로세스가 살아도 Model 오류·DLQ·수신 지연, CPU/RSS, DB 풀 고갈, memory/status의 장애 단계와 failures를 감시한다. Job 실패가 나면 별도 Worker 버전, 모델 매핑, 큐 리전과 IAM을 함께 확인한다.

[환경변수 전체 목록](ENVIRONMENT.ko.md)과 [중단 스위치](MEMORY_DEPLOYMENT.ko.md)를 함께 인계한다.
