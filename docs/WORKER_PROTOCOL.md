# Fintris Worker 프로토콜 v1

Jeff 요청 큐는 `jeff.decide`, LLM 요청 큐는 `llm.chat`, 선택적 Web 요청 큐는 `web.search`와 `web.fetch`를 받는다. 모든 Worker는 같은 결과 큐로 답한다. 큐 종류는 SQS Standard다. JSON은 UTF-8이며 AI 서버는 송신 본문을 256 KiB까지 허용한다. 계약의 기계 판독본과 요청·응답 쌍은 [schemas](worker/schemas)와 [examples](worker/examples)에 있다.

## 공통 메시지

| 요청 필드 | 계약 |
|---|---|
| `version` | 정수 1 |
| `request_id` | 모델 호출마다 새로 발급한 소문자 하이픈 표기 UUIDv4. 응답에 그대로 복사 |
| `task`, `payload` | 큐에 맞는 작업명과 해당 작업의 입력 객체 |
| `reply_to` | 배포 설정에 등록된 결과 큐 URL |
| `expires_at` | UTC Unix 초 단위 정수. 이 시각 이후의 추론은 시작하지 않는다 |

성공 응답은 `version, request_id, ok=true, result=<작업 결과 객체>, error=null`을 모두 포함한다. 실패는 `ok=false, result=null, error={code,message,retryable}`이다. `ok`와 `retryable`은 JSON boolean이다. 서버는 문자열, 숫자 대용값, 미지원 버전, 잘못된 ID, 미정의 envelope 필드, 잘못된 성공·실패 조합을 거부한다. 결과에는 task가 없으며 서버는 pending의 원래 요청으로 결과 타입을 결정한다. sessionId는 대화 문맥, jobId는 서비스 실행, request_id는 그 실행에서 발생한 모델 호출 하나를 나타낸다.

## llm.chat

기본 별칭은 `default`다. Worker가 자체 모델·접속 정보에 이 이름을 매핑한다. 서비스가 보낸 대화, 도구, 옵션, 출력 스키마를 해당 모델에 전달하고 표준 결과로 변환한다.

| 입력 | 계약 |
|---|---|
| `model` | 비어 있지 않은 별칭 |
| `messages` | 한 개 이상. system/user는 문자열 content, assistant는 content와 선택적 tool_calls, tool은 tool_call_id와 직렬화한 문자열 content |
| `tools` | 기본 빈 배열. 각 항목은 고유한 name, description, 객체 JSON Schema인 parameters |
| `options` | temperature 0~2(기본 0.3), max_tokens 1~32768 정수(기본 1024), top_p 0 초과 1 이하(기본 1) |
| `response_format` | 생략 또는 null, 혹은 `{"type":"json_schema","schema":{...}}`. 루트 type은 object |

도구/선택지 식별자는 영문자 또는 밑줄로 시작하며 영문·숫자·밑줄·하이픈을 포함해 최대 128자다. tools와 response_format 동시 사용은 v1에서 거부한다. Worker는 별칭이나 요청 기능을 지원하지 않을 때 명시적인 오류를 반환한다. Provider별 옵션을 wire 필드에 추가할 수 없다.

성공 result에는 `content`(문자열 또는 null), `tool_calls`(배열), `finish_reason`이 필요하다. 일반 응답은 공백이 아닌 content와 `stop`을 반환한다. 구조화 요청은 요청한 스키마를 만족하는 객체를 `structured_output`에 넣는다. content는 null이어도 된다. 서버는 Draft 2020-12로 객체와 도구 인자를 검증하며 외부 스키마를 내려받지 않는다. 서비스는 추가 도메인 제약도 검증한다. 예를 들어 room 추천 세 개는 서로 달라야 한다. `length`로 종료한 출력은 불완전하므로 서버가 해당 모델 호출을 실패시킨다. 분류 서비스에서는 해당 거래의 질문 정책을 적용한다. [구조화 출력 예제](worker/examples/structured.json)

### 금융 도구와 거래 맥락 질문

v1 task는 그대로다. Planner는 서비스의 지원 범위와 목표 중심의 내부 JSON Schema를 받는다. 실행 호출의 `tools`에는 등록된 채팅 도구의 이름·설명·인자 스키마가 포함된다. 신규 도구 인자는 camelCase이고 기존 propose_block_transfer는 snake_case를 유지한다. Worker가 백엔드로 금융 조회를 보내거나 DB를 변경하지 않는다. 서버가 반환한 거래 페이지와 집계의 complete, coverageStatus, nextOffset을 보존한다.

메시지 생성도 llm.chat의 json_schema를 사용한다. question 한 필드로 한글·공백과 끝 물음표를 포함한 4~72자 질문을 생성한다. title·금액·거래처·선택지를 생성하지 않는다. 처리 결과는 content=null, tool_calls=[], finish_reason=stop, structured_output에 question을 넣는다. 서버는 질문 목적과 표현을 추가 검증한다. 문장 실패는 모델 재호출 없이 Job 실패로 반환한다.

### 도구 왕복

1. Worker는 `finish_reason="tool_calls"`와 한 개 이상의 `{id,name,arguments}`를 반환한다. SDK가 인자를 JSON 문자열로 주면 Worker가 객체로 파싱한다. 파싱할 수 없으면 실패를 반환한다.
2. 서버는 제안된 이름이 요청한 도구인지, 인자가 parameters에 맞는지, ID가 대화에서 고유한지 검증한다. 서버가 현재 요청의 스냅샷으로 도구를 실행한다.
3. 다음 요청의 messages에는 assistant의 tool_calls와 각 ID를 참조하는 tool 메시지가 순서대로 들어간다. 해당 호출의 모든 결과가 도착해야 다음 user/assistant 메시지를 보낼 수 있다. Worker는 이 배열을 모델 대화로 복원한다.
4. Worker가 최종 텍스트나 후속 도구 제안을 반환한다. 매 왕복마다 envelope의 request_id는 달라진다. 도구 호출 ID는 해당 도구 결과까지 유지된다.

[첫 도구 제안](worker/examples/tool-call.json) · [도구 결과를 포함한 다음 요청](worker/examples/tool-result.json)

## jeff.decide

기본 별칭 `merchant-route`의 지원 범위는 가맹점 분류 라우팅이다. 배포된 Worker가 별도로 지원 범위를 추가해야 다른 의사결정에 사용할 수 있다. 이 별칭은 `slm`과 `ask` 선택지 쌍, 학습 형식의 merchant_or_payee, amount, direction, account_type, occurred_at(분 단위 현지 시각)을 받는다.

payload에는 model, state 객체, 둘 이상의 고유한 `{id,description}` choices, 선택적 instructions가 들어간다. result는 `choice`와 모든 choice ID를 정확히 한 번씩 포함하는 probabilities 객체다. 값은 0~1의 유한한 수이고 합계의 허용 오차는 0.000001이다. AI 서버는 P(ask)에 서비스 임계값을 적용한다. 최댓값과 최종 서비스 라우팅은 다를 수 있다. [Jeff 성공](worker/examples/jeff-success.json) · [Jeff 실패](worker/examples/jeff-failure.json)

## Web Worker 연동

`SEARCH_REQUESTS_URL` 한 곳에서 수신하고 `task`로 작업을 구분한다. 두 작업 모두 유효한 `request_id`를 복사하여 허용된 `reply_to`(`MODEL_REPLIES_URL`)에 응답한다. AI 서버는 대기 중인 요청의 task를 찾아 해당 결과 스키마로 검증한다. **아래는 AI 서버에 구현한 v1 확장안이며 외부 Web Worker와 운영 합의 전이다.**

| task | 입력 payload | 성공 result |
|---|---|---|
| `web.search` | `{"query":"서울 무료 전시"}` | `{"results":[{"url":"https://example.org/exhibitions","title":"전시 안내","snippet":"무료 입장"}]}` |
| `web.fetch` | `{"url":"https://example.org/exhibitions"}` | `{"url":"https://example.org/exhibitions/winter","content":"토요일 10시 무료 입장","title":"전시 안내"}` |

- 검색어는 공백만으로 이루어질 수 없고 최대 256자다. 결과는 최대 20건이며, 0건은 성공 `{"results":[]}`다. 항목마다 공개 `url`이 필수다. `title`, `snippet`, `source`, `published_at`은 선택적 문자열이다.
- 수집은 공개 HTTP(S) URL(최대 2,048자)을 받는다. 성공 시 최종 `url`과 공백이 아닌 `content`(최대 65,536자)가 필수다. `title`, `content_type`, `fetched_at`은 선택적 문자열이고 `truncated`는 기본 false인 boolean이다. 날짜 메타데이터는 시간대가 있는 ISO 8601 문자열을 권장한다. 상세 필드 길이는 [검색 스키마](worker/schemas/web-search-result.json)와 [수집 스키마](worker/schemas/web-fetch-result.json)에 있다.
- 조회 불가·접근 차단은 실패 봉투의 `PAGE_UNAVAILABLE`·`URL_BLOCKED`로 반환한다. 검색·수집 인프라 오류는 `SEARCH_FAILED`·`FETCH_FAILED`를 사용한다. 기한 초과는 `EXPIRED_REQUEST`다. 실패 시 `result`는 null이고 `error`에는 `code`, `message`, `retryable`이 필요하다. 취소·시간 초과 뒤 도착한 응답과 중복 응답은 공통 ACK 규칙을 따른다.
- **HTTP 연결을 여는 Web Worker에서 SSRF 방어를 적용해야 한다.** 최초 URL과 매 리다이렉트에서 스킴·자격증명·호스트를 검사하고 DNS의 실제 IPv4/IPv6 목적지를 확인한다. 사설·루프백·링크 로컬·클라우드 메타데이터와 기타 비공개 목적지를 차단하고, 검증한 주소로 연결해 DNS 재해석으로 인한 우회를 막는다. 리다이렉트 횟수, 연결·읽기 시간 및 압축 해제 후 본문 크기도 제한한다. AI 서버는 DNS 조회·HTTP 연결을 수행하지 않는다.

큐 주소·권한·Worker 배포, 결과 메타데이터·크기, 오류 코드와 DNS·리다이렉트 처리 기준은 양측 연동 시 확인한다. [검색 왕복](worker/examples/web-search.json) · [수집 왕복](worker/examples/web-fetch.json) · [접근 실패 왕복](worker/examples/web-fetch-failure.json)

## 오류 및 수명

| code | Worker 의미 |
|---|---|
| UNSUPPORTED_TASK, UNSUPPORTED_MODEL, UNSUPPORTED_FEATURE | 배포한 Worker가 작업·별칭·기능을 처리할 수 없음 |
| INVALID_PAYLOAD | 입력 또는 계약 위반 |
| EXPIRED_REQUEST | 이미 만료된 요청 |
| MODEL_UNAVAILABLE, MODEL_TIMEOUT, INFERENCE_FAILED | 모델 사용 불가, 모델 제한 시간 초과 또는 추론 실패 |

`message`는 진단용 짧은 문장이고 `retryable`은 일시적 원인 여부다. 서버는 Worker 메시지를 백엔드나 진행 이벤트에 복사하지 않는다. 미등록 오류 코드는 Job 오류에서 WORKER_FAILED로 표시한다. 서버의 자동 추론 재시도와 SDK 송신 재시도는 꺼져 있다. SendMessage 예외만으로 큐에 전달되지 않았다고 판정할 수 없다.

### Worker의 전달 의무

- 메시지를 받은 후 버전·ID·task·payload를 검증하고 reply_to가 **배포에서 허용한 정확한 큐 URL**인지 확인한다. 잘못된 목적지로 응답을 보내지 않는다. 상관관계와 목적지를 신뢰할 수 없는 입력은 원문을 기록하지 않고 요청 큐 redrive 정책으로 처리한다.
- 작업 시작 전과 긴 추론 도중 expires_at을 확인한다. 유효한 ID·목적지가 있는 만료 요청에는 EXPIRED_REQUEST를 반환한다. Worker의 시간 기준은 UTC다.
- 추론 및 결과 전송 동안 요청 메시지 visibility가 만료되기 전에 ChangeMessageVisibility로 연장한다. 요청 큐의 중복 전달에 대비해 request_id로 작업과 결과를 식별한다. 동일 ID의 재전달에는 같은 결과를 재전송할 수 있어야 한다.
- **결과 SendMessage 성공을 확인한 뒤 요청을 DeleteMessage** 한다. 결과 송신이 실패하거나 성공 여부가 불분명하면 요청을 남긴다. 요청 ACK 실패로 결과가 다시 발행될 수 있다. 종료·만료 후 서버에서 대기를 취소해도 외부 추론의 즉시 중단은 보장되지 않는다.
- AI 서버에는 요청 큐 SendMessage, 결과 큐 ReceiveMessage/DeleteMessage 권한이 필요하다. Worker에는 해당 요청 큐 ReceiveMessage/DeleteMessage/ChangeMessageVisibility와 허용한 결과 큐 SendMessage 권한이 필요하다.

### AI 서버의 결과 ACK

| 수신 결과 | pending 및 DeleteMessage 정책 |
|---|---|
| 일치하는 성공 또는 Worker 실패 | Future를 한 번 완료하고 ACK |
| 일치하는 유효 envelope의 잘못된 task 결과 | INVALID_MODEL_RESULT로 완료하고 ACK |
| 중복 | 이미 완료했거나 제거된 Future를 갱신하지 않고 ACK |
| orphan, 취소·시간 초과 뒤 응답 | 전용 큐에서 ACK. 과거 Job을 되살리지 않음 |
| malformed envelope, 미지원 version, 잘못된 UUID | ACK 보류. 연관 요청은 유효한 응답 또는 제한 시간까지 대기 |
| ACK 실패, 일시적인 ReceiveMessage 실패 | ACK 실패는 visibility 만료 후 재전달 가능. 수신 오류는 제한된 backoff 후 다시 polling |

운영자는 결과 큐 redrivePolicy의 deadLetterTargetArn과 유한한 maxReceiveCount, 진단에 충분한 DLQ 보관 기간을 설정해야 한다. 요청 큐에도 처리할 수 없는 입력을 위한 redrive 정책이 필요하다. 이 저장소는 큐·DLQ·IAM을 생성하지 않는다. 결과 큐를 한 AI 런타임이 독점해야 orphan ACK가 안전하다.
