# 코치 채팅 웹 도구·Mood 변경 보고서

## 실행 흐름

1. Spring이 채팅을 접수한다. 선택적으로 보낸 감정 배경은 이번 요청의 LLM 입력에 포함된다. 일반 대화는 기존처럼 첫 호출의 DIRECT 답변으로 끝날 수 있다.
2. 최신 공개 자료가 필요하면 Planner가 등록된 도구를 골라 PLAN을 만든다. 검색만 수행하거나 사용자 URL을 바로 수집할 수 있다. 검색 결과를 보고 수집할지는 기존 optionalTools로 표현할 수 있다.
3. AI 서버의 ToolExecutor가 웹 도구를 실행하면 RequestManager가 고유 UUID로 요청을 등록하고 같은 검색 요청 큐에 보낸다. ResultConsumer는 공용 결과 큐에서 UUID를 매칭해 원래 task 스키마로 검사한다. 금융 도구는 같은 루프에서 이번 요청의 블록·대기자금 스냅샷을 읽는다.
4. 단계별 모델과 마지막 답변은 이번 요청의 감정 배경, 앞 단계의 요약·도구 근거를 사용할 수 있다. Spring은 기존 상태 URL에서 진행 상황과 최종 결과를 읽는다. 세션에는 원래 사용자 질문과 최종 답변만 남는다.

## LLM이 받는 웹 도구 정의

아래는 검색 큐를 설정한 경우의 두 등록 항목이다. 등록 시 사용하는 Pydantic 모델이 도구의 인자 스키마와 Worker payload 검증을 함께 제공한다.

```json
[
  {
    "name": "web_search",
    "description": "공개 검색어로 웹을 검색한다. 결과의 URL과 발췌만으로 충분하면 답한다.",
    "parameters": {
      "additionalProperties": false,
      "properties": {"query": {"maxLength": 256, "minLength": 1, "pattern": "\\S", "title": "Query", "type": "string"}},
      "required": ["query"], "title": "SearchPayload", "type": "object"
    }
  },
  {
    "name": "web_fetch",
    "description": "공개 HTTP(S) URL의 본문과 출처를 읽는다. 사용자가 준 링크는 바로 수집할 수 있다.",
    "parameters": {
      "additionalProperties": false,
      "properties": {"url": {"maxLength": 2048, "pattern": "^[Hh][Tt][Tt][Pp][Ss]?://", "title": "Url", "type": "string"}},
      "required": ["url"], "title": "FetchPayload", "type": "object"
    }
  }
]
```

## 팀별 연동 자료

| 담당 | 보내는 값 / 받는 값 | 바로 사용할 예시 |
|---|---|---|
| Web Worker · 검색 | web.search의 query → results[].url, 선택적 title·snippet·source·published_at | [전체 SQS 요청·응답 JSON](worker/examples/web-search.json) |
| Web Worker · 수집 | web.fetch의 url → 최종 url·content, 선택적 제목·수집 메타데이터 | [성공 JSON](worker/examples/web-fetch.json) · [페이지 접근 실패 JSON](worker/examples/web-fetch-failure.json) |
| Spring · 채팅 | 선택적 mood는 type과 선택적 intensity, moodlets는 같은 필드와 선택적 description을 가진 배열이다. intensity는 0~1, 배열은 최대 8개다. | [실제 채팅 요청 JSON](../examples/coach_chat_request.json) · [필드별 입력 제약](BACKEND_API.md#채팅의-감정-배경) |

## 변경 파일과 설계 결정

| 파일 | 변경한 책임 |
|---|---|
| [Web 도구](../app/tools/web.py) · [금융 도구 등록](../app/tools/fintris_chat.py) · [런타임](../app/core/runtime.py) | 공용 RequestManager가 시작된 뒤 설정에 따라 웹 도구를 주입한다. 별도의 SQS 클라이언트와 Agent Loop 전용 분기 없이 기존 레지스트리에서 실행한다. |
| [설정](../app/core/settings.py) · [환경변수 예시](../.env.example) · [RequestManager](../app/core/model_requests/manager.py) | 웹 작업 두 종류가 검색 큐 하나를 공유하도록 큐 유효성 검사를 통합했다. 모델과 웹 작업이 기존 pending·취소·타임아웃·중복 응답 처리를 공유한다. |
| [Worker 프로토콜](../app/protocols/worker.py) · [스키마 내보내기](../app/protocols/schemas.py) | 검색·수집 입력과 결과 자료형, URL 검사, 원래 요청 종류에 맞는 결과 검증을 추가했다. [공통 요청·응답 및 웹 결과 JSON Schema](worker/schemas) |
| [채팅 DTO](../app/schemas/coach_chat.py) · [채팅 매니저](../app/agent/chat_manager.py) · [AgentInput](../app/modules/agent/contracts.py) | 백엔드 감정 입력을 검증하고, 금융 스냅샷·세션 기록과 분리해 현재 AgentInput에 전달한다. |
| [Planning](../app/modules/agent/planning.py) · [모델 루프](../app/modules/agent/simple_agent.py) · [코치 프롬프트](../app/services/coach_chat.py) | 첫 판단과 단계별 모델 호출에서 동일한 요청 배경을 읽는다. 범용 Agent는 감정·금융 필드나 검색 엔진을 해석하지 않는다. |
| [웹·감정 통합 테스트](../tests/test_web_chat.py) · [FakeSQS](../tests/fakes.py) · [프로토콜 테스트](../tests/test_worker_protocol.py) | 실제 채팅 접수부터 단계 실행·상태 조회까지 검증하고, 검색·수집·실패 예제를 런타임 계약과 대조한다. |
| [설정 안내](../README.md) · [구조](ARCHITECTURE.md) · [백엔드 계약](BACKEND_API.md) · [Worker 계약](WORKER_PROTOCOL.md) | 배포 설정, 데이터 수명, 안전 경계, 미합의 항목과 예제를 기록했다. 팀원용 [HTTP 예시](BACKEND_API_EXAMPLES.md)와 [SQS 예시](WORKER_PROTOCOL_EXAMPLES.md)에도 반영했다. |

## 검증과 남은 합의

- **로컬 테스트** · 변경 전 436개, 변경 후 472개 통과. FastAPI, 실제 레지스트리·Planner·검증기·결과 소비자, FakeSQS 및 지정된 Worker 응답을 사용했다. 검색만 수행, 직접 URL 수집, 검색 후 수집, 금융 도구 혼합, 빈 결과·잘못된 응답·접근 실패, 호출 한도, 역순·중복·취소·지연 응답, Mood의 요청·사용자 격리를 확인했다.
- **Web Worker 팀** · 같은 검색 큐에서 두 task를 처리하는 규격, 공용 결과 큐·IAM, 메타데이터와 오류 코드, 입력·결과 크기 한도는 운영 합의가 필요하다. 실제 연결을 여는 Worker가 DNS 목적지와 매 리다이렉트를 검증해야 한다. [Worker 구현 요구사항](WORKER_PROTOCOL.md#web-worker-연동)
- **Spring 팀** · Mood/Moodlet 코드, 강도 척도, 개수·문자열 길이와 필드 확장 방식이 합의 대상이다. 감정 계산·생성·만료·변경은 Spring이 담당한다.
- **운영 검증** · 실제 AWS 큐·외부 Worker·검색 엔진을 통한 왕복, 운영 모델의 도구 선택·출처 인용·감정 표현 품질, DNS 차단·응답 시간은 검증 전이다. AI 서버는 검색 결과 상위 5건과 건당 발췌 512자, 본문 6,000자를 모델에 제공한다. 단계가 많으면 기존 256 KiB 송신 제한과 Job 기한도 적용된다.
