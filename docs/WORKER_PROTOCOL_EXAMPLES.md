# AI 서버 ↔ 워커 · SQS 요청·응답 예시

[도구 왕복](#tool) · [채팅의 첫 판단](#planning) · [일반 텍스트·구조화 출력](#llm) · [Jeff 분류·실패](#jeff) · [웹 검색·본문 수집](#web)

**LLM 워커는 `LLM_REQUESTS_URL`, Jeff는 `JEFF_REQUESTS_URL`, 웹 워커는 `SEARCH_REQUESTS_URL`에서 읽는다.** 아래 입력 JSON 하나가 SQS 메시지 본문 하나다. 워커는 허용된 `reply_to` 결과 큐(`MODEL_REPLIES_URL`)에 출력 JSON 하나를 보낸다. 같은 왕복에서는 `request_id`를 그대로 복사한다.

큐 URL과 `expires_at`은 예시 값이다. 실제 호출은 배포된 큐 URL과 요청별 만료 시각(Unix 초)을 사용한다. 예시의 시스템 지시문은 짧게 적었다.

<a id="tool"></a>

## 도구 왕복 · “내 블록 알려줘”

**워커가 도구 사용을 요청하면 AI 서버가 실행하고, 워커는 다음 호출에서 그 결과를 읽고 답한다.** 아래 두 쌍은 채팅 계획의 한 단계에서 이어지는 모델 호출이다.

### 첫 번째 왕복 · 모델이 `get_blocks`를 요청

**입력 · 워커가 요청 큐에서 읽는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "00000000-0000-4000-8000-000000000004",
  "task": "llm.chat",
  "payload": {
    "model": "default",
    "messages": [{"role": "system", "content": "한국어로 짧게 답해."}, {"role": "user", "content": "내 블록 알려줘"}],
    "tools": [
      {
        "name": "get_blocks", "description": "현재 요청에 포함된 블록 조회",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": false}
      }
    ],
    "options": {"temperature": 0.3, "max_tokens": 1024}
  },
  "reply_to": "https://sqs.ap-northeast-2.amazonaws.com/000000000000/fintris-results",
  "expires_at": 1893456000
}
```

**출력 · 워커가 `reply_to`에 보내는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "00000000-0000-4000-8000-000000000004",
  "ok": true,
  "result": {
    "content": null, "tool_calls": [{"id": "call_001", "name": "get_blocks", "arguments": {}}],
    "finish_reason": "tool_calls", "structured_output": null
  },
  "error": null
}
```

### 두 번째 왕복 · AI 서버가 도구 결과를 보내면 모델이 답변

새 모델 호출이므로 `request_id`가 바뀐다. 도구 결과는 `messages`의 `role: "tool"`에 들어가고, `tool_call_id`는 앞의 `call_001`을 가리킨다. `arguments`는 객체이고 도구 메시지의 `content`는 JSON을 직렬화한 문자열이다.

**입력 · 워커가 요청 큐에서 읽는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "00000000-0000-4000-8000-000000000005",
  "task": "llm.chat",
  "payload": {
    "model": "default",
    "messages": [
      {"role": "system", "content": "한국어로 짧게 답해."},
      {"role": "user", "content": "내 블록 알려줘"},
      {
        "role": "assistant", "content": null,
        "tool_calls": [{"id": "call_001", "name": "get_blocks", "arguments": {}}]
      },
      {
        "role": "tool", "tool_call_id": "call_001",
        "content": "{\"ok\":true,\"data\":{\"available\":true,\"blocks\":[]}}"
      }
    ],
    "tools": [
      {
        "name": "get_blocks", "description": "현재 요청에 포함된 블록 조회",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": false}
      }
    ],
    "options": {"temperature": 0.3, "max_tokens": 1024}
  },
  "reply_to": "https://sqs.ap-northeast-2.amazonaws.com/000000000000/fintris-results",
  "expires_at": 1893456000
}
```

**출력 · 워커가 `reply_to`에 보내는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "00000000-0000-4000-8000-000000000005",
  "ok": true,
  "result": {"content": "등록된 블록이 없어.", "tool_calls": [], "finish_reason": "stop", "structured_output": null},
  "error": null
}
```

<a id="planning"></a>

## 코치 채팅의 첫 판단 · DIRECT 또는 PLAN

아래는 웹 큐를 비운 환경의 계획 스키마다. 웹 큐를 설정하면 허용 도구 열거형에 `web_search`와 `web_fetch`가 추가된다. 워커는 각 요청에 실려 온 스키마를 따른다.

첫 모델 호출에는 AI 서버가 허용하는 두 응답 형태를 `payload.response_format.schema`에 담는다. 워커는 모델의 결정을 `result.structured_output`에 넣어 보낸다.

### “안녕!” → DIRECT

<details>
<summary>입력 JSON 펼치기 · 실제 DIRECT / PLAN 출력 스키마 포함</summary>

**입력 · 워커가 요청 큐에서 읽는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "0e473807-3a29-4541-a3ce-6ffa4e78115c",
  "reply_to": "https://sqs.ap-northeast-2.amazonaws.com/000000000000/fintris-results",
  "expires_at": 1893456000,
  "task": "llm.chat",
  "payload": {
    "model": "default",
    "messages": [
      {"role": "system", "content": "바로 답할 수 있으면 DIRECT, 도구가 필요하면 PLAN으로 응답해."},
      {"role": "user", "content": "안녕!"}
    ],
    "tools": [], "options": {"temperature": 0, "max_tokens": 2048, "top_p": 1},
    "response_format": {
      "type": "json_schema",
      "schema": {
        "type": "object",
        "oneOf": [
          {
            "type": "object",
            "properties": {"type": {"const": "DIRECT"}, "text": {"type": "string", "pattern": "\\S", "maxLength": 16000}},
            "required": ["type", "text"], "additionalProperties": false
          },
          {
            "type": "object",
            "properties": {
              "type": {"const": "PLAN"}, "text": {"type": "string", "pattern": "\\S", "maxLength": 256},
              "plan": {
                "type": "object",
                "properties": {
                  "title": {"type": "string", "pattern": "\\S", "maxLength": 256},
                  "steps": {
                    "type": "array", "minItems": 1, "maxItems": 6,
                    "items": {
                      "type": "object",
                      "properties": {
                        "title": {"type": "string", "pattern": "\\S", "maxLength": 256},
                        "description": {"type": "string", "pattern": "\\S", "maxLength": 1000},
                        "tools": {
                          "type": "array", "uniqueItems": true, "maxItems": 3,
                          "items": {"enum": ["get_blocks", "get_waiting_funds", "propose_block_transfer"]}
                        },
                        "inputExcerpt": {"type": "string", "pattern": "\\S", "maxLength": 512},
                        "optionalTools": {
                          "type": "array", "uniqueItems": true, "maxItems": 3,
                          "items": {"enum": ["get_blocks", "get_waiting_funds", "propose_block_transfer"]}
                        }
                      },
                      "required": ["title", "description", "tools"], "additionalProperties": false
                    }
                  }
                },
                "required": ["title", "steps"], "additionalProperties": false
              }
            },
            "required": ["type", "text", "plan"], "additionalProperties": false
          }
        ]
      }
    }
  }
}
```

</details>

**출력 · 워커가 `reply_to`에 보내는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "0e473807-3a29-4541-a3ce-6ffa4e78115c",
  "ok": true,
  "result": {
    "content": null, "tool_calls": [], "finish_reason": "stop",
    "structured_output": {"type": "DIRECT", "text": "안녕! 오늘은 어떤 이야기를 해볼까?"}
  },
  "error": null
}
```

### “생활비에서 여행으로 5만 원 이동을 제안해줘” → PLAN

<details>
<summary>입력 JSON 펼치기 · 같은 스키마, 다른 사용자 메시지</summary>

**입력 · 워커가 요청 큐에서 읽는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "5665cbda-848e-4a7c-8702-19083d35cc95",
  "reply_to": "https://sqs.ap-northeast-2.amazonaws.com/000000000000/fintris-results",
  "expires_at": 1893456000,
  "task": "llm.chat",
  "payload": {
    "model": "default",
    "messages": [
      {"role": "system", "content": "블록 조회와 이동 제안을 순서대로 계획해."},
      {"role": "user", "content": "생활비에서 여행으로 5만 원 이동을 제안해줘."}
    ],
    "tools": [], "options": {"temperature": 0, "max_tokens": 2048, "top_p": 1},
    "response_format": {
      "type": "json_schema",
      "schema": {
        "type": "object",
        "oneOf": [
          {
            "type": "object",
            "properties": {"type": {"const": "DIRECT"}, "text": {"type": "string", "pattern": "\\S", "maxLength": 16000}},
            "required": ["type", "text"], "additionalProperties": false
          },
          {
            "type": "object",
            "properties": {
              "type": {"const": "PLAN"}, "text": {"type": "string", "pattern": "\\S", "maxLength": 256},
              "plan": {
                "type": "object",
                "properties": {
                  "title": {"type": "string", "pattern": "\\S", "maxLength": 256},
                  "steps": {
                    "type": "array", "minItems": 1, "maxItems": 6,
                    "items": {
                      "type": "object",
                      "properties": {
                        "title": {"type": "string", "pattern": "\\S", "maxLength": 256},
                        "description": {"type": "string", "pattern": "\\S", "maxLength": 1000},
                        "tools": {
                          "type": "array", "uniqueItems": true, "maxItems": 3,
                          "items": {"enum": ["get_blocks", "get_waiting_funds", "propose_block_transfer"]}
                        },
                        "inputExcerpt": {"type": "string", "pattern": "\\S", "maxLength": 512},
                        "optionalTools": {
                          "type": "array", "uniqueItems": true, "maxItems": 3,
                          "items": {"enum": ["get_blocks", "get_waiting_funds", "propose_block_transfer"]}
                        }
                      },
                      "required": ["title", "description", "tools"], "additionalProperties": false
                    }
                  }
                },
                "required": ["title", "steps"], "additionalProperties": false
              }
            },
            "required": ["type", "text", "plan"], "additionalProperties": false
          }
        ]
      }
    }
  }
}
```

</details>

**출력 · 워커가 `reply_to`에 보내는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "5665cbda-848e-4a7c-8702-19083d35cc95",
  "ok": true,
  "result": {
    "content": null, "tool_calls": [], "finish_reason": "stop",
    "structured_output": {
      "type": "PLAN", "text": "블록을 확인하고 이동을 제안할게요.",
      "plan": {
        "title": "블록 간 이동 제안",
        "steps": [
          {"title": "블록 조회", "description": "블록 조회", "tools": ["get_blocks"]},
          {"title": "이동 제안", "description": "이동 제안", "tools": ["propose_block_transfer"]}
        ]
      }
    }
  },
  "error": null
}
```

`steps[].tools`는 AI 서버가 해당 단계에서 실행할 도구 이름이다. 계획 저장, 단계 실행, `stepId` 발급은 AI 서버가 맡는다.

<a id="llm"></a>

## 그 밖의 llm.chat 요청

`response_format`이 있으면 요청 스키마를 따르는 객체를 `structured_output`에 담는다. 도구를 선택한 호출은 `tool_calls`, 일반 텍스트 호출은 `content`에 값을 담는다.

<details>
<summary>일반 텍스트 · content로 답하는 기본 형식</summary>

**입력 · 워커가 요청 큐에서 읽는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "00000000-0000-4000-8000-000000000003",
  "task": "llm.chat",
  "payload": {
    "model": "default",
    "messages": [{"role": "system", "content": "한국어로 짧게 답해."}, {"role": "user", "content": "안녕!"}],
    "tools": [], "options": {"temperature": 0.3, "max_tokens": 1024}
  },
  "reply_to": "https://sqs.ap-northeast-2.amazonaws.com/000000000000/fintris-results",
  "expires_at": 1893456000
}
```

**출력 · 워커가 `reply_to`에 보내는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "00000000-0000-4000-8000-000000000003",
  "ok": true,
  "result": {"content": "반가워!", "tool_calls": [], "finish_reason": "stop", "structured_output": null},
  "error": null
}
```

</details>

<details>
<summary>코치룸 인사 · greeting과 suggestions 3개</summary>

**입력 · 워커가 요청 큐에서 읽는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "553f3a9f-8493-487e-a385-aa68b0105a88",
  "reply_to": "https://sqs.ap-northeast-2.amazonaws.com/000000000000/fintris-results",
  "expires_at": 1893456000,
  "task": "llm.chat",
  "payload": {
    "model": "default",
    "messages": [
      {"role": "system", "content": "인사말과 서로 다른 추천 질문 3개를 작성해."},
      {
        "role": "user",
        "content": "{\"blocks\": [{\"name\": \"생활비\", \"balance\": 58000}, {\"name\": \"여행\", \"balance\": 0}], \"waitingFunds\": [{\"amount\": 9000, \"label\": \"절약분\"}]}"
      }
    ],
    "tools": [], "options": {"temperature": 0.4, "max_tokens": 512, "top_p": 1},
    "response_format": {
      "type": "json_schema",
      "schema": {
        "additionalProperties": false,
        "description": "Only the visible greeting and three distinct quick-action texts.",
        "properties": {
          "greeting": {"minLength": 1, "title": "Greeting", "type": "string"},
          "suggestions": {
            "items": {"minLength": 1, "type": "string"}, "maxItems": 3, "minItems": 3,
            "title": "Suggestions", "type": "array"
          }
        },
        "required": ["greeting", "suggestions"], "title": "CoachRoomResponse", "type": "object"
      }
    }
  }
}
```

**출력 · 워커가 `reply_to`에 보내는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "553f3a9f-8493-487e-a385-aa68b0105a88",
  "ok": true,
  "result": {
    "content": null, "tool_calls": [], "finish_reason": "stop",
    "structured_output": {"greeting": "오늘도 반가워!", "suggestions": ["블록 잔액 알려줘", "나눌 돈 보여줘", "여행 블록 확인해줘"]}
  },
  "error": null
}
```

</details>

<details>
<summary>가맹점 카테고리 · category_code</summary>

**입력 · 워커가 요청 큐에서 읽는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "00000000-0000-4000-8000-000000000006",
  "task": "llm.chat",
  "payload": {
    "model": "default",
    "messages": [
      {"role": "system", "content": "소비 카테고리를 category_code로 반환해."},
      {"role": "user", "content": "가맹점: 예시 카페"}
    ],
    "tools": [], "options": {"temperature": 0.3, "max_tokens": 1024},
    "response_format": {
      "type": "json_schema",
      "schema": {
        "type": "object",
        "properties": {
          "category_code": {
            "type": "string",
            "enum": [
              "CAFE",
              "DELIVERY_DINING",
              "ETC",
              "FOOD",
              "HEALTH",
              "HOUSING",
              "LEISURE",
              "LIVING",
              "SHOPPING",
              "SUBSCRIPTION",
              "TELECOM",
              "TRANSPORT",
              "UNKNOWN"
            ]
          }
        },
        "required": ["category_code"], "additionalProperties": false
      }
    }
  },
  "reply_to": "https://sqs.ap-northeast-2.amazonaws.com/000000000000/fintris-results",
  "expires_at": 1893456000
}
```

**출력 · 워커가 `reply_to`에 보내는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "00000000-0000-4000-8000-000000000006",
  "ok": true,
  "result": {
    "content": null, "tool_calls": [], "finish_reason": "stop",
    "structured_output": {"category_code": "CAFE"}
  },
  "error": null
}
```

</details>

<a id="jeff"></a>

## Jeff 워커 · 가맹점 분류 경로 선택

**입력 · 워커가 요청 큐에서 읽는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "00000000-0000-4000-8000-000000000001",
  "task": "jeff.decide",
  "payload": {
    "model": "merchant-route",
    "state": {
      "merchant_or_payee": "명동연가", "amount": 9000, "direction": "OUT", "account_type": "CARD",
      "occurred_at": "2026-10-10T12:05"
    },
    "choices": [{"id": "slm", "description": "가맹점 단서로 분류"}, {"id": "ask", "description": "사용자에게 질문"}]
  },
  "reply_to": "https://sqs.ap-northeast-2.amazonaws.com/000000000000/fintris-results",
  "expires_at": 1893456000
}
```

**출력 · 워커가 `reply_to`에 보내는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "00000000-0000-4000-8000-000000000001",
  "ok": true,
  "result": {"choice": "slm", "probabilities": {"slm": 0.85, "ask": 0.15}},
  "error": null
}
```

`slm`은 모델 분류, `ask`는 사용자 질문이다. 각 선택지의 확률을 모두 반환하고 합계를 1로 맞춘다. AI 서버는 `probabilities.ask`를 설정된 임계값과 비교한다.

<details>
<summary>실패 왕복 · Jeff 모델 일시 불가 (LLM도 같은 오류 형식 사용)</summary>

**입력 · 워커가 요청 큐에서 읽는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "00000000-0000-4000-8000-000000000002",
  "task": "jeff.decide",
  "payload": {
    "model": "merchant-route",
    "state": {
      "merchant_or_payee": "명동연가", "amount": 9000, "direction": "OUT", "account_type": "CARD",
      "occurred_at": "2026-10-10T12:05"
    },
    "choices": [{"id": "slm", "description": "가맹점 단서로 분류"}, {"id": "ask", "description": "사용자에게 질문"}]
  },
  "reply_to": "https://sqs.ap-northeast-2.amazonaws.com/000000000000/fintris-results",
  "expires_at": 1893456000
}
```

**출력 · 워커가 `reply_to`에 보내는 `MessageBody`**

```json
{
  "version": 1,
  "request_id": "00000000-0000-4000-8000-000000000002",
  "ok": false,
  "result": null,
  "error": {"code": "MODEL_UNAVAILABLE", "message": "Model is temporarily unavailable.", "retryable": true}
}
```

</details>

**큐 처리 순서** — `reply_to`와 `expires_at`을 확인하고, 결과 `SendMessage` 성공 후 원래 요청을 `DeleteMessage` 한다. 같은 `request_id`가 재전달되면 같은 결과를 재전송할 수 있어야 한다. [전체 워커 계약](WORKER_PROTOCOL.md)

<a id="web"></a>

## Web Worker · 검색과 본문 수집

두 요청을 같은 `SEARCH_REQUESTS_URL`에서 읽고 `task`로 구분한다. 아래는 AI 서버가 검증하는 규격이며 운영 Worker와의 합의 전이다.

### 검색어로 페이지 찾기

**입력 · 검색 요청 큐**

```json
{
  "version": 1,
  "request_id": "00000000-0000-4000-8000-000000000007",
  "task": "web.search",
  "payload": {
    "query": "서울 무료 전시"
  },
  "reply_to": "https://sqs.ap-northeast-2.amazonaws.com/000000000000/fintris-results",
  "expires_at": 1893456000
}
```

**출력 · 공용 결과 큐**

```json
{
  "version": 1,
  "request_id": "00000000-0000-4000-8000-000000000007",
  "ok": true,
  "result": {
    "results": [
      {
        "title": "전시 안내",
        "url": "https://example.org/exhibitions",
        "snippet": "무료 전시 일정과 입장 안내",
        "source": "예시 문화관",
        "published_at": "2026-11-30T09:00:00+09:00"
      }
    ]
  },
  "error": null
}
```

### URL로 본문 가져오기

**입력 · 검색 요청 큐**

```json
{
  "version": 1,
  "request_id": "00000000-0000-4000-8000-000000000008",
  "task": "web.fetch",
  "payload": {
    "url": "https://example.org/exhibitions"
  },
  "reply_to": "https://sqs.ap-northeast-2.amazonaws.com/000000000000/fintris-results",
  "expires_at": 1893456000
}
```

**출력 · 공용 결과 큐**

```json
{
  "version": 1,
  "request_id": "00000000-0000-4000-8000-000000000008",
  "ok": true,
  "result": {
    "title": "전시 안내",
    "url": "https://example.org/exhibitions/winter",
    "content": "겨울 전시는 토요일 오전 10시에 무료로 입장할 수 있습니다.",
    "content_type": "text/html",
    "fetched_at": "2026-12-01T01:00:00Z",
    "truncated": false
  },
  "error": null
}
```

검색 결과가 없으면 `ok: true`와 `result: {"results":[]}`를 반환한다. 수집에 실패한 경우의 전체 왕복은 [접근 실패 JSON](worker/examples/web-fetch-failure.json)에 있다.
