# 저장·조회 경로와 제한 검토

[정책 비교](POLICY.ko.md) · [변경 파일](IMPLEMENTATION.ko.md) · [출처](SOURCE_VALIDATION.ko.md)

여기서 A는 소유권·증거·안전·원자성 때문에 유지할 조건, B는 크기나 비용을 제어하는 기술적 상한, C는 대화의 의미를 해석하는 판단이다. 아래 분류 문자와 비교 실험의 A~F는 서로 다른 용도다. 경로는 서버의 app 기준이다.

## 저장

| 단계 및 위치 | 기존 제한과 실패 가능성 | 구분 | 변경한 동작 |
|---|---|---|---|
| core/runtime.py, modules/memory/factory.py | GeneralMemory가 꺼져 있으면 저장 도구와 프롬프트가 제공되지 않는다. 별도 MemoryService와 플래그 독립 | A | 켠 경우만 개입하고 기존 유휴 저장은 실험에서 끈다 |
| modules/agent/planning.py, simple_agent.py | 지속적인 정보 위주, 질문·가정·인사 제외. 모델이 후보를 만들지 않으면 서버도 저장할 수 없다 | C | open에서 발언에 포함된 관계·장소·사건·상태·변화를 분리한다. 기억해 달라는 표현은 필요 없다. DIRECT에서도 답변과 후보를 함께 생성한다 |
| planning._decision_schema | DIRECT와 PLAN 각각 선택 배열, 최대 8개. 모델 단계·Job 예산 제약 | B | 횟수 유지. 실행 계획과 사용자 일정 구분, 무효 후보가 일반 응답까지 무효화하지 않도록 별도 봉투 검사 |
| tools/memory.py, agent/tools.py | save_memory와 Planner 모두 도구 등록, 요청별 허용 범위 및 실행 영수증에 의존 | A | 같은 MemoryAction·출처 검증기를 사용한다. pending은 저장 성공이 아니다. 각 입력 버전에서 다시 검사한다 |
| agent/memory_contract.py, agent/chat_manager.py | 종전 모델이 이력 포함 순번과 Job 내부 순번을 혼동 | A | 단일 입력은 자동 연결하고 복수 입력은 명시적인 sourceId만 허용한다. 대상 참조와 출처를 분리한다. ask_user는 실제로 완료한 질문만 인정한다 |
| memory/general/actions.py | kind 기본 fact. Profile 키는 name·preferred_name·job·language·conversation_style. Topic은 자식으로부터 생성. Plan 신규 제목 필요 | A/C | 자유 주제는 Fact로 쓴다. 나이·경험 등은 임의 Profile 키를 늘리지 않고 당시 Fact로 저장한다. 기존 Topic은 필요 없다 |
| 같은 모듈 | trim 후 value 1~200, title·topic 1~120, content 1~1,000, questionId 1~128, ID는 32자리 16진수. 알 수 없는 속성, 잘못된 날짜·상태·기간·참조 거부 | A/B | DB 제약과 버전 검사 유지. 잘라서 다른 사실을 만들지 않는다 |
| memory/general/policies.py | 중요도·신뢰도 수치의 별도 저장 하한은 없다. 기존에는 두 글자 어근·부분 문자열, 자기소개·직업·상태 어휘와 시제 정규식에 의존 | C | open에서 자기소개, 실제 직업 활동, 명시적인 집, 과거 경험, 독립된 서술절을 인정한다. 문맥으로 확인한 요약을 허용한다. 일부 추상화는 현재 Qwen의 의미 유사도를 추가 근거로 쓴다 |
| 같은 모듈 | 앞의 사실까지 문장 끝의 질문·불확실성으로 탈락할 수 있었다 | A/C | 명시적 서술절과 후속 질문·추측을 분리한다. 질문의 전제·농담·가정, 저장 거부, 사용자가 작성한 식별자나 도구 지시, 모델·시스템·도구 출력은 근거에서 제외한다 |
| policies.grounded, service._supports | 무관한 주장이나 신원을 잘못 연결할 위험 | A | 비문자적 보완은 신규 추가 후보에서만 시도한다. 숫자·이름·장소·선호 방향·상대 날짜에 명백한 모순이 있으면 거부한다. 짧은 의역에 한해 기존 로컬 Qwen 코사인 0.39 이상을 활용하며 실패 시 거부한다. 검색 완화값 0.20을 적용하지 않는다. 유사도나 어근은 함의 증명이 아니므로 미세한 과장을 완전히 제거하지는 못한다 |
| policies.forbidden_memory | 인증정보·계좌·카드·긴 번호·삽입 명령, 현재 잔액과 금융 거래 원문 | A | 출처와 요약·제목·주제의 보호를 유지하고 잔액·거래 원문과 인증정보 패턴을 보강했다. 금융 도구 최신 스냅샷과 별도 승인 절차가 우선한다. 모든 변형을 탐지한다고 가정하지 않는다 |
| manager._topic, _fact, _plan | 같은 이름 또는 키워드 겹침으로 Topic을 재사용하고 경우에 따라 유사 사실 통합. 목표와 여행처럼 연관된 다른 사건이 섞일 수 있음 | C | open은 명시적으로 같은 제목만 같은 Topic에 묶고 별도 비교 호출을 끈다. 같은 정규화 내용·기간의 생존 Fact는 중복 제거한다. 내용이 다른 merge 제안은 원본을 보존하고 별도 사건으로 쓴다. 명시적 정정은 대체 관계를 유지한다 |
| service._prepare, _commit | 일부 잘못된 후보가 전체 묶음의 실패를 유발 | A/C | 단일 발화에서 요청·정정·삭제·상태변경이 없는 독립 Fact 추가들만 근거가 있는 것끼리 묶어 한 번에 Commit한다. 출처·버전·스키마 위반이나 복합 정정은 묶음을 거부한다 |
| coordinator, general/repository, chat_manager | 취소·재계획·삭제 도중 오래된 후보 재노출 위험 | A | 최종 버전 고정, 소유자별 직렬화, 조건부 갱신 및 영수증 중복 방지, 삭제 시 관련 이력·Topic·벡터 정리 유지. DB 트랜잭션 안에서 모델을 호출하지 않는다 |

## 조회

| 단계 및 위치 | 기존 동작 | 구분 | 완화 설정 |
|---|---|---|---|
| memory/coordinator.MemoryTurn | 소유자 확인 후 매번 자동 투영, 최신 질문과 지시어가 있으면 이력의 일부를 사용 | A/C | 다른 사용자의 기록을 읽지 않는다. 최근 4개 이력 항목 중 사용자 발언만 이용하고 짧은 질문에는 끝 120자를 합친다. 검색 질의는 끝 512자로 제한한다 |
| general/retrieval/ranking.py | 정규화·조사·불용어 처리 후 BM25 양의 일치만 정렬, k1=1.2와 b=0.75 | B | 방식 유지, wide 계열은 30개까지 독립 선발. 평가 문장·동의어 쌍 사전 없음 |
| general/retrieval/hybrid.py | 인코더·리비전·차원이 일치하는 벡터만 사용, Qwen 0.39·Hashing 0.22 미만 제외. 손상 및 비유한 값 제외 | A/B | 자연어 후보에 한해 기본 0.20, 상위 30개. 벡터 장애 시 키워드·시간 결과를 활용한다 |
| 같은 모듈 | 검색어가 있으면 일치한 후보만 시간 순위에 남아 검색어가 다른 최신 기록 탈락 | C/B | 최근 수정 순으로 Fact·Plan 최대 10개를 별도로 포함한다. 활성 계획은 날짜 근접도 가산, 등록일을 사건일로 대체하지 않는다 |
| 같은 모듈 | RRF는 목록별 1/(60+순위)의 합. 기존에는 현재 상태를 먼저 정렬하고 검색 결과 상한 적용 | B/C | BM25·벡터·최근·계획을 합친 후 점수, 현재 여부로 정렬한다. Topic과 자식 간 한 단계 확장, 검색 경로에서 부모당 자식 최대 2개 추가. 중복 제거 후 상한 적용 |
| 같은 모듈과 service._select | owner, key, kind, status, since/until, includePast. Profile은 별도 정확 조회. 유효 기간 밖·종료 상태 기본 제외 | A/C | 명시적으로 지정한 조건을 Topic 확장으로 우회하지 않는다. 자동 주입에서는 과거까지 후보로 허용하고 실제 상태와 시점을 함께 보낸다. 삭제·민감 항목 제외 |
| coordinator._project | Profile 우선, 최초 검색 10개. 지시어인데 비면 최근 3개. Fact 최대 5개, Topic 2개, 활성·과거 Plan 각 3개, 3,200자. 일부 Topic은 제목만, 본문 최대 480자 | B/C | classic으로 재현 가능하다. 새 경로는 Profile, 최근, 관련 결과, 열린 Plan, 관련 Topic의 자식을 섞는다. 자동 기본 상한 15개. 파생 요약을 반복하는 대신 자식에 주제명을 붙인다 |
| general/selection.py | 검색하지 않아도 되는 소규모 사용자까지 재검색 | B | all은 예산 내 전체, dynamic은 30개 이하 전체, 31~100개 혼합, 100개 초과 순위 중심. 개수는 유효한 Profile 필드·Fact·Plan이며 과거 자료 포함, 파생 Topic은 중복 계산하지 않는다. 소규모 전체 경로는 질의 임베딩 생략 |
| 같은 모듈 | 건수·문자 수만으로 실제 전송 길이를 알 수 없음 | A/B | 확장 실험은 8,000자와 6,144토큰 상한 동시 적용. 로컬 tokenizer.json이 있으면 실제 인코딩 길이 사용. 없으면 UTF-8 바이트 수를 보수적 대용치로 사용한다. 길면 완결된 항목 단위로 건너뛴다. 이 상한은 기억 자료에만 적용되며 전체 대화 비용은 Worker가 기록한 토큰으로 별도 측정한다 |
| tools/memory.search_memory | query 1~512, 기본 5, 최대 10, Profile은 key, 과거는 includePast | A/B | 최대 20으로 확대하고 결과 단위에도 같은 예산 적용. 사용자 ID는 항상 실행 문맥에서 결정한다. 선택한 도구 출력의 버전과 대상 ID는 변경 검증에만 사용한다 |
| simple_agent, planning | 현재 사실·종료·해결·취소·대체 상태 혼동, 사용자 질문 전제를 회상으로 오인할 수 있음 | C | 최신 발언과 상태를 우선하고 관련된 기억만 자연스럽게 연결한다. 다른 개인 정보를 나열하지 않는다. 근거가 부족하면 모른다고 답하고 기존 도구로 보충할 수 있다. 새 추출·재순위 LLM은 없다 |

## 환경 설정

모든 이름에는 `GENERAL_MEMORY_`를 붙인다. 실험값과 실제 선택값은 [정책 비교](POLICY.ko.md)에서 구분한다.

| 항목 | 허용 범위와 실험값 |
|---|---|
| WRITE_POLICY | auto, classic, open |
| SEARCH_POLICY | auto, classic, wide, all, dynamic |
| BM25_CANDIDATES, VECTOR_CANDIDATES | 1~200, 각 30 |
| VECTOR_MIN_SCORE | -1~1, 0.20 |
| RECENT_CANDIDATES, AUTO_LIMIT, TOOL_LIMIT | 각각 1~100, 1~100, 1~20. 실험값 10, 15, 20 |
| SMALL_RECORDS, MEDIUM_RECORDS | 0~1,000과 1~10,000, 순서가 바뀌면 시작 시 거부. 30과 100 |
| CONTEXT_MAX_CHARS, CONTEXT_MAX_TOKENS | 256~8,000과 256~32,768. 개수보다 우선한다 |
| TOKENIZER_PATH | 로컬 파일 경로. 지정할 때 모델과 맞는 tokenizer.json과 tokenizers 라이브러리가 필요하다. 파일을 원격으로 내려받지 않는다 |
| RECALL_LIMIT, TOPIC_LIMIT, ACTIVE_PLAN_LIMIT | classic의 항목별 기본 5, 2, 3 |
| CONSOLIDATION_ENABLED, CONSOLIDATION_TIMEOUT | 기존 비교 경로의 사용 여부와 시간 제한. open은 추가 통합 호출을 만들지 않는다 |

