# Fintris AI 코치 채팅 변경 보고서

코치 채팅이 첫 모델 호출에서 **바로 답할지(`DIRECT`), 계획을 세워 실행할지(`PLAN`)** 결정한다. Spring은 기존 채팅 API를 그대로 호출하고, 작업 상태를 조회하면서 단계별 진행 상황과 최종 답변을 받는다.

## 요청 처리 흐름

| 사용자 요청 예시 | AI 서버의 처리 |
| --- | --- |
| “오늘 너무 힘들었어.” | `DIRECT`로 결정하면 첫 모델 답변으로 종료한다. 도구 호출은 0회이고 `plan`은 `null`이다. |
| “생활비 블록에 얼마 남았어?” | `PLAN`으로 잔액 조회 단계를 만든다. `get_blocks`를 한 번 쓰는 예시는 계획 결정 → 도구 요청 → 조회 결과를 반영한 답변까지 모델을 총 3회 호출한다. |
| “생활비에 여유가 있으면 여행 블록으로 5만 원 옮겨줘.” | 잔액과 조건을 확인한 뒤 이동을 제안한다. 잔액이 부족하면 이유를 답하고 `transfer`는 `null`로 반환한다. |

모델 추론은 기존 SQS 경로의 Worker가 담당한다. AI 서버는 모델이 만든 계획을 검증하고 단계를 순서대로 실행한다. 필수 도구는 실제 실행 기록을 확인한 뒤에만 해당 단계를 완료한다. 다음 단계에는 앞 단계의 결과를 전달하고, 대화 기록에는 사용자 원문과 최종 답변을 저장한다. [계획 실행 코드](../app/modules/agent/planning.py)

## Spring에서 주고받는 데이터

1. **접수** — Spring이 `POST /internal/ai/coach/chat`에 `userId`, `sessionId`, `text`를 보낸다. 잔액을 묻는 요청에는 현재 블록 정보(`blocks`)를 함께 보낼 수 있다. 서버는 HTTP 202와 `jobId`, `statusUrl`, 권장 조회 간격(기본 1초)을 반환한다.
2. **진행 표시** — Spring은 `statusUrl`을 GET한다. 계획이 있으면 `message`에 안내 문구가, `plan.steps`에 순서가 있는 전체 단계 목록이 담긴다. 화면은 각 항목의 `title`, `status`, `summary`를 표시하고 `plan.currentStepId`로 현재 단계를 찾는다. 폴링은 추가 모델 호출을 일으키지 않는다.
3. **완료** — `status`가 `completed`이면 `result.text`를 표시한다. `result.transfer`에 값이 있을 때만 이동 제안 카드를 표시한다. 실제 잔액 변경은 Spring이 사용자 확인과 잔액·소유권 재검증을 거쳐 처리한다. [백엔드 API 계약 및 JSON 예시](BACKEND_API.md)

계획 실행 중 오류나 시간 초과가 발생하면 작업과 실행 중인 단계가 `failed`가 된다. 사용자가 취소하면 작업은 `cancelled`, 실행 중인 단계는 `interrupted`가 되며, 시작하지 않은 단계는 `pending`으로 남는다. [작업 상태 및 실행 한도](ARCHITECTURE.md)

## 검증 결과

전체 자동 테스트 **436개 통과**. FakeSQS와 테스트용 Worker 응답으로 즉답, 단계 실행, 폴링, 조건부 이동 제안, 오류·취소 및 지연 응답 처리를 확인했다. 실제 AWS SQS 왕복과 운영 모델의 경로 선택 품질은 이번 테스트 범위에 포함되지 않았다. [계획 단위 테스트](../tests/test_planning_agent.py) · [채팅 API 통합 테스트](../tests/test_chat_planning_api.py)

프로젝트 루트에서 같은 테스트를 실행할 수 있다.

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```
