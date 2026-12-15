# Fintris AI와 백엔드 연동 조사 보고서

**2026-12-13 · 한국 시간 기준 · 조사 및 기존 테스트 검증**

> **백엔드 담당자에게 전달할 답변**  
> 현재 로컬 AI의 단일 프로세스 채팅 경로에서는 같은 Job에 **접수된** 후속 메시지를 빼고 앞 답만 `completed`로 확정하는 경로를 찾지 못했다. 새 입력이 들어오면 이전 모델 출력을 버리고 다시 판단한다. 마지막에는 결과의 입력 버전, 모델에 넣은 순번, 접수 순번이 모두 같아야 기록할 수 있다. 호출 한도나 시간이 소진되면 답 없이 실패하거나 취소될 수 있다. 백엔드의 순번 방어는 유지할 가치가 있다. 한편 같은 Job을 여러 요청이 각각 폴링하면 같은 답이나 이동 카드가 두 번 전달되거나 먼저 포기한 요청이 나중 입력까지 취소할 수 있다. [7~9절](#job)
>
> **절약 목표**는 백엔드 `dev`에서 지난달 기준과 횟수 설정까지 구현됐다. 현재 Spring 채팅은 `blocks`와 `waitingFunds`만 보내고 `text`와 `transfer`만 읽는다. 로컬 AI는 별도 금융 자료가 있어야 제안할 수 있고 여전히 직전 3개월 평균과 금액만 사용한다. **목표 조회 API, 담당자 예시, 실제 채팅 전송 형식은 서로 다르다.** [2~6절](#saving)
>
> **방 입장**용 AI API는 있으나 Spring `GET /coach/room`은 지금도 미리 정한 인사말과 추천 질문을 직접 반환한다. [11절](#room)

판정은 **확인**(코드 또는 실행한 기존 테스트), **문제**(확인된 차이), **위험**(코드상 가능한 실행 순서), **미검증**(실행·운영 근거 없음), **미확정**(계약 결정 필요)으로 구분한다. 위험 사례는 운영 장애 발생 건수나 재현 기록을 의미하지 않는다.

[스키마 비교](#schema) · [계산 책임](#responsibility) · [9가지 도착 시점](#timing) · [경쟁 조건](#race) · [테스트 근거](#tests) · [확인할 사항](#questions) · [작업 순서](#order)

## 1. 조사 대상 및 브랜치·커밋 정보

| 구분 | 조사한 참조 | 확인 결과 |
|---|---|---|
| AI | `feat/agent-sqs-runtime` · `ff17103ad3ebb3c6284c904b1bd2a3329454ea9c` | `H:\p2026\fintris_ai`의 로컬 작업본. 조사 시작 시 추적 파일 변경 및 미추적 파일 없음. 로컬 `origin`은 [Songssh/fin-test](https://github.com/Songssh/fin-test)다. 요청에 적힌 [KAU-DoThis/AI](https://github.com/KAU-DoThis/AI) 원격과의 동일성은 전제하지 않았다. |
| 백엔드 D | [Back_end 기본 개발 브랜치 dev](https://github.com/KAU-DoThis/Back_end/tree/374eb2dd9004772c05be932fccf7e142b3de9a45) · `374eb2dd9004772c05be932fccf7e142b3de9a45` | 원격 HEAD와 dev 일치. 12월 13일 18시 35분 KST에 관련 원격 참조를 재확인했다. 12월 13일 17시 22분 46초의 #107 병합까지 확인했다. |
| 과거 기준 O | [이전 dev #89](https://github.com/KAU-DoThis/Back_end/tree/7b61c39c7424da28c7b2677e74cf99bc8f32f199) · `7b61c39c7424da28c7b2677e74cf99bc8f32f199` | 기존 AI 연동 문서가 참조한 3개월 계산기다. |
| 목표 변경 | `feat/20-절약-횟수` · `0bb47305165e2392d09b77edb6b36be9f741949d` | `62eee4a`의 변경이 #90 `7ef2d25`와 후속 통합을 거쳐 [#92 병합](https://github.com/KAU-DoThis/Back_end/commit/c01843e57c4497e55e60f815b387befd9078db7a)으로 dev에 들어왔다. `b2822ce`의 0원·기존 확정 건 보완도 포함한다. |
| 후보 C | [feat/절약-후보](https://github.com/KAU-DoThis/Back_end/tree/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76) · `deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76` | dev와 공통 조상은 `7b61c39`. 후보 쪽 고유 커밋 7개이며 `efff077`의 계산기와 `02bb88f`의 목표 연계는 dev에 없다. |
| 채팅·입장 | [#103](https://github.com/KAU-DoThis/Back_end/commit/9c5c791a496b622a3136d6e8c3c72d8045769dc0) · `954bc4e`까지, [#107](https://github.com/KAU-DoThis/Back_end/commit/374eb2dd9004772c05be932fccf7e142b3de9a45) · `8c57dd9` | `44a5ce0`의 순번 방어와 입장 추천 3개는 병합됐다. `fix/coach-ai-job-polling` 최신 `1683cc6`과 `feat/coach-question-choices` 최신 `3437372`에 있는 [선택지 분리 변경](https://github.com/KAU-DoThis/Back_end/commit/527f029895775acfc53cb1e83497569973f1ad21)은 위 dev에 없다. |

**읽는 법** · AI 경로는 로컬 저장소 루트 기준이다. 백엔드 링크의 `D/`, `O/`, `C/`는 표의 해당 시점 `src/main/java/com/dothis/fintris/`를, `T/`는 dev의 `src/test/java/com/dothis/fintris/`를 뜻한다. 링크에 커밋과 줄 범위를 고정했다. `DB/`는 dev의 `src/main/resources/db/`다.

원격 참조와 임시 bare 저장소에서 커밋 부모 관계, 공통 조상, 변경 파일과 소스 본문을 대조했다. AI는 로컬 소스·문서·테스트를 대조하고 기존 pytest만 실행했다. **미검증** · 백엔드 빌드·JUnit 실행, 실제 DB 상태, 배포 버전과 프로세스 수, 실서비스 HTTP·SQS·실제 LLM 동작은 확인하지 않았다. 소스와 기존 문서, 테스트는 변경하지 않았다.

<a id="saving"></a>

## 2. 백엔드 변경 사항 및 실제 구현 상태

### 2.1 목표 생성과 조회

**확인** · [`D/saving/controller/SavingGoalController.java:22-67`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/controller/SavingGoalController.java#L22-L67)의 `create/getGoals/getGoal/cancel`과 [`D/saving/dto/SavingGoalCreateRequest.java:8-19`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/dto/SavingGoalCreateRequest.java#L8-L19)가 외부 API다. 아래 경로는 컨트롤러 매핑 기준이다.

| 경로 | 실제 처리 |
|---|---|
| `POST /saving-goals` | 인증 사용자와 `categoryId`, 목표 금액 또는 횟수를 받아 검증 후 즉시 `ACTIVE`로 저장한다. `startDate`, `endDate`, `linkedBlockId`, `suggestionId`는 선택이다. 별도 제안 대기 상태는 없다. |
| `GET /saving-goals` | `SavingGoalListResponse.savingGoals[]`. 저장 상태 `ACTIVE/CONFIRMED`를 최근 생성순으로 조회한다. 확정 후 연결된 나눌 돈 잔액이 0이면 응답 상태를 `ALLOCATED`로 바꾼다. |
| `GET /saving-goals/{savingGoalId}` | 소유자 확인 후 상세 응답. 취소된 건은 찾을 수 없음으로 처리한다. |
| `DELETE /saving-goals/{savingGoalId}` | 진행 중인 목표만 `CANCELED`로 전환한다. 확정과 충돌하면 낙관적 잠금으로 실패할 수 있다. |

근거는 [`D/saving/service/SavingGoalService.java:42-114`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalService.java#L42-L114)의 `create`, [`D/saving/service/SavingGoalService.java:117-181`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalService.java#L117-L181)의 목록·상세·취소·표시 상태와 `spentSoFar`, [`D/saving/service/SavingGoalService.java:197-212`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalService.java#L197-L212)의 `linkedBlock/findOwned`, [`D/saving/dto/SavingGoalListResponse.java:5-6`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/dto/SavingGoalListResponse.java#L5-L6)이다.

- `SavingGoal`은 기준액·기준 건수·목표액·선택한 목표 횟수와 확정 실적을 저장한다. `activeKey`는 진행 중인 사용자·카테고리 조합의 유일 키다. 중복 사전 조회와 `saveAndFlush` 충돌 검사를 함께 쓰고 취소·확정 때 키를 비운다. `@Version`이 동시 변경을 감지한다. [`D/saving/entity/SavingGoal.java:34-124`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/entity/SavingGoal.java#L34-L124), [`D/saving/entity/SavingGoalStatus.java:3-9`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/entity/SavingGoalStatus.java#L3-L9), [`D/saving/repository/SavingGoalRepository.java:12-33`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/repository/SavingGoalRepository.java#L12-L33).
- `create`는 카테고리 존재, 동일 카테고리 `ACTIVE` 중복, 연결 블록이 본인 소유·미삭제 `GOAL`인지 확인한다. 카테고리 유형 `EXPENSE`를 직접 검사하는 분기는 보이지 않는다. dev는 `suggestionId`를 저장하며 후보 검증·상태 변경은 TODO로 남아 있다. [`D/saving/service/SavingGoalService.java:69-114`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalService.java#L69-L114), [`D/saving/code/SavingGoalErrorCode.java:10-23`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/code/SavingGoalErrorCode.java#L10-L23).
- **문제** · `POST /coach/proposals` 및 `/{proposalId}/accept` 등은 블록 간 이동용이다. `ProposalCreateRequest`는 출발·도착 블록 ID와 금액을 받는다. `CoachProposalService.propose/accept`는 이동 미리보기·저장·승인 시 검증과 이동을 수행한다. 채팅 절약 목표의 승인 전용 처리나 `savingGoalProposal` 역직렬화는 확인되지 않았다. [`D/coach/controller/CoachProposalController.java:24-70`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/controller/CoachProposalController.java#L24-L70), [`D/coach/dto/ProposalCreateRequest.java:7-14`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/dto/ProposalCreateRequest.java#L7-L14), [`D/coach/service/CoachProposalService.java:51-104`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/service/CoachProposalService.java#L51-L104).

### 2.2 계산 규칙과 담당자 예시

`B`를 기준 지출액, `N`을 기준 결제 건수, `T`를 목표 지출액, `K`를 목표 횟수, `S`를 기간 내 실지출로 표기한다. 금액 단위는 원이다.

| 항목 | dev에서 확인한 규칙 | 코드 근거 |
|---|---|---|
| 기준 기간 | 시작일이 속한 달의 직전 **달력 월 전체**. 12월 13일에 시작하면 11월 1일 0시 이상, 12월 1일 0시 미만이다. 목표 기간 길이로 일할 환산하지 않는다. | [`D/saving/service/SavingGoalCalculator.java:13-20`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalCalculator.java#L13-L20) `baseFrom/baseTo` |
| 기준액과 결제 건수 | 사용자·기간·카테고리별 `OUT` 중 `isCanceled=false`, `excluded=false`. 더치페이는 `myShare`가 있으면 내 몫, 없으면 거래 금액을 합산한다. `count(t)`로 세므로 내 몫 0원인 결제도 조건을 충족하면 건수에 들어간다. 행이 없으면 0원·0건이다. | [`D/transaction/repository/TransactionRepository.java:124-137`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/transaction/repository/TransactionRepository.java#L124-L137) `sumSpentByCategory`, [`D/saving/service/SavingGoalService.java:184-195`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalService.java#L184-L195) `spent`, [`D/saving/service/SpentStats.java:3-7`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SpentStats.java#L3-L7) |
| 건당 평균 | `N ≤ 0`이면 `null`, 그 외 `⌊B / N⌋`. 지출 합이 0이라도 결제가 있으면 0일 수 있다. | [`D/saving/service/SavingGoalCalculator.java:22-28`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalCalculator.java#L22-L28) `averageAmount` |
| 금액·횟수 구분 | `targetCount != null`이면 횟수 우선이다. 둘 다 보내도 이 분기에서 전달한 금액은 사용하지 않는다. 횟수가 없으면 금액 필수. 선택한 값은 0 이상, `K < N` 또는 `T < B`, 최종적으로 반드시 `T < B`다. | [`D/saving/service/SavingGoalService.java:54-90`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalService.java#L54-L90) `create` |
| 목표 지출액 | 금액형은 입력 그대로, 횟수형은 `⌊B × K / N⌋`. `Math.multiplyExact` 후 정수 나눗셈이다. 평균을 먼저 내린 뒤 곱하면 오차가 난다. 계산기는 `N ≤ 0`일 때 0을 반환하지만 생성 검증상 이때 횟수 목표는 거절된다. | [`D/saving/service/SavingGoalCalculator.java:30-37`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalCalculator.java#L30-L37) `targetAmountFor` |
| 예상액과 진행률 | 예상액 `max(0, B − T)`. 진행률은 횟수형도 금액 기준으로 `⌊max(0, S) × 100 / T⌋`. 상한이 없고 목표액이 0이면 `null`이다. | [`D/saving/service/SavingGoalCalculator.java:39-55`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalCalculator.java#L39-L55) `expectedSaving/progressRate` |
| 기본 기간·남은 일수 | 기본 시작일은 KST 오늘, 기본 종료일은 `start.plusMonths(1).minusDays(1)`. 종료일이 시작일 또는 오늘보다 이르면 거절한다. 미래 시작을 명시적으로 막지 않는다. **목표 DTO에 `daysLeft` 및 그 산식은 없다.** | [`D/saving/service/SavingGoalCalculator.java:77-80`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalCalculator.java#L77-L80) `defaultEndDate`, [`D/saving/service/SavingGoalService.java:54-68`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalService.java#L54-L68), [`D/saving/dto/SavingGoalResponse.java:11-35`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/dto/SavingGoalResponse.java#L11-L35) |
| 진행 실적 | 진행 중이면 시작일부터 오늘과 종료일 중 더 이른 날까지 양끝을 포함한다. 시작 전이면 0, 확정 후 저장된 실제 값 사용. 과거 확정 건의 미기록 횟수는 `null`이다. | [`D/saving/service/SavingGoalService.java:172-191`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalService.java#L172-L191) `spentSoFar`, [`D/saving/dto/SavingGoalResponse.java:49-70`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/dto/SavingGoalResponse.java#L49-L70) `of` |

**예시 대조** · 84,000원·6회에서 4회로 줄이면 건당 14,000원, 목표 56,000원, 예상 28,000원이다. 실지출 28,000원이면 50%다. 공유 예시와 이 수치는 일치한다. 반면 `daysLeft=18`은 12월 13일과 31일의 날짜 차이와 같을 뿐, 오늘 포함 여부를 결정할 구현 근거가 없다. 계산 순서가 드러나는 가상 예로 10,001원·3회에서 2회면 정답은 6,667원이다. 표시 평균 3,333원을 두 배 하면 6,666원이 된다.

**기간 종료 후 확정** · 기본 활성 스케줄은 매일 KST 06시 30분이다. 종료일이 지난 진행 건을 사용자·종료일로 묶고 동기화 중이거나 연동 계좌·카드가 종료일 다음 날 이후 동기화를 마치지 않았으면 보류한다. 확정액은 `max(0, B − 실제 지출)`이다. 목표 횟수를 넘겨도 금액으로 산정한다. 생활비 블록에서 실제 옮길 수 있는 잔액으로 나눌 돈을 제한하고 필요하면 내역을 비례 축소한다. 목표에 저장하는 확정액과 실제 이동액은 다를 수 있다. [`D/saving/service/SavingGoalScheduler.java:13-43`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalScheduler.java#L13-L43) `confirmEndedGoals`, [`D/saving/service/SavingGoalConfirmService.java:47-142`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalConfirmService.java#L47-L142) `dueGroups/isSyncedAfter/confirm`, [`D/saving/service/SavingGoalCalculator.java:44-75`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalCalculator.java#L44-L75) `confirmedSaving/scaleDown`.

**미검증** · [`DB/schema.sql:322-350`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/resources/db/schema.sql#L322-L350)에 횟수 컬럼이 있다. [`DB/upgrade/2026-12-12_saving-goals.sql:1-17`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/resources/db/upgrade/2026-12-12_saving-goals.sql#L1-L17)은 세 컬럼만 추가하며 주석상 선행 SQL `2026-12-01_saving-goals-columns.sql`은 확인한 dev의 upgrade 디렉터리에 없다. 기존 `base_amount`를 바꾸는 데이터 이관도 이 SQL에 없다. 과거 3개월 기준 목표가 남아 있다면 `base_count` 기본값 0과 함께 조회될 수 있다. 배포 DB의 이관 여부를 확인하기 전에는 모든 과거 목표에 ‘지난달 기준’ 문구를 일괄 적용하기 어렵다.

### 2.3 절약 후보는 별도 브랜치 구현

**확인 · C 한정** · 이번 달 1일부터 오늘까지라는 설명과 일치한다. 아래는 `feat/절약-후보`의 조회 API 동작이다. dev 배포 여부나 채팅용 후보 필드의 최종 계약을 뜻하지 않는다.

- `GET /savings/suggestions`가 호출될 때마다 KST 이번 달 1일~오늘을 지난달 1일~같은 일자와 비교한다. 지난달에 해당 일자가 없으면 말일까지만 쓴다. 앞 3개월도 읽는 이유는 고정지출을 가려 반복 소비를 판정하기 위해서다. [`C/saving/controller/SavingSuggestionController.java:21-50`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/saving/controller/SavingSuggestionController.java#L21-L50), [`C/saving/service/SavingSuggestionService.java:46-84`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/saving/service/SavingSuggestionService.java#L46-L84) `getSuggestions`, [`C/analysis/service/SpendingAnalysisService.java:172-178`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/analysis/service/SpendingAnalysisService.java#L172-L178) `compareTo`.
- 출금 중 취소·제외를 빼고 내 몫을 우선한다. 미분류를 후보에서 빼며, `야근`·`OVERTIME`이면서 다시 포함시키지 않은 거래는 두 기간의 계산에서 제외한다. 이번 달 제외 건은 별도 안내한다. `PATCH /transactions/{transactionId}/saving-exclusion`으로 재포함한다. [`C/transaction/repository/TransactionRepository.java:150-159`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/transaction/repository/TransactionRepository.java#L150-L159) `findSpent`, [`C/transaction/entity/Transaction.java:147-156`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/transaction/entity/Transaction.java#L147-L156) `isSavingExcluded`, [`C/transaction/controller/TransactionController.java:77-83`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/transaction/controller/TransactionController.java#L77-L83), [`C/saving/service/SavingSuggestionFinder.java:40-55`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/saving/service/SavingSuggestionFinder.java#L40-L55) 및 [`C/saving/service/SavingSuggestionFinder.java:118-134`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/saving/service/SavingSuggestionFinder.java#L118-L134).
- `DELIVERY_DINING/CAFE/SHOPPING/LEISURE/LIVING`은 동기간 지출이 증가해야 한다. 예상액은 양의 차액이다. 고정지출 가맹점을 제외한 카테고리 횟수가 4회 이상이면서 기간 결제의 20% 이상인 반복 판정에 해당하면 `REPEATED`, 그 외는 `INCREASED`다. 횟수가 늘었으면 이전 동기간 횟수로, 아니면 증가액만큼 줄이도록 표시한다. 증가율 표시에는 `Math.round`가 쓰인다. [`C/analysis/service/RecurringSpendingFinder.java:31-91`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/analysis/service/RecurringSpendingFinder.java#L31-L91) `find`, [`C/saving/service/SavingSuggestionFinder.java:63-101`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/saving/service/SavingSuggestionFinder.java#L63-L101) `find/expectedSaving/increasedLabel/action`.
- `SUBSCRIPTION`은 공백을 지운 이름으로 묶은 가맹점이 2곳 이상이면 `DUPLICATE`다. 가장 큰 가맹점 합계만 남기고 카테고리 총액과의 차를 제안한다. 이름이 null인 건은 가맹점 수 판정에서 빠지지만 총액에는 들어갈 수 있다. 예상액 내림차순이다. [`C/saving/service/SavingSuggestionFinder.java:53-80`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/saving/service/SavingSuggestionFinder.java#L53-L80) 및 [`C/saving/service/SavingSuggestionFinder.java:103-116`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/saving/service/SavingSuggestionFinder.java#L103-L116) `duplicate`.
- 동일 사용자·카테고리·월 행을 재사용한다. `ACTIVE` 목표가 있는 카테고리는 제외하고 `PENDING`만 반환한다. `PATCH /savings/suggestions/{suggestionId}`로 `DISMISSED/PENDING` 전환이 가능하다. C의 목표 생성은 후보 소유자를 확인해 `GOAL_SET`으로 바꾼다. 이 분기에는 카테고리 일치·기존 `PENDING` 확인이 없다. [`C/saving/entity/SavingSuggestion.java:24-82`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/saving/entity/SavingSuggestion.java#L24-L82), [`C/saving/repository/SavingSuggestionRepository.java:8-11`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/saving/repository/SavingSuggestionRepository.java#L8-L11), [`C/saving/service/SavingSuggestionService.java:81-141`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/saving/service/SavingSuggestionService.java#L81-L141), [`C/saving/service/SavingGoalService.java:94-110`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/saving/service/SavingGoalService.java#L94-L110).
- [`C/saving/dto/SavingSuggestionListResponse.java:12-50`](https://github.com/KAU-DoThis/Back_end/blob/deb5273f8c1d0a930ef6fdf6e1f73b693bbb1a76/src/main/java/com/dothis/fintris/saving/dto/SavingSuggestionListResponse.java#L12-L50)는 `suggestions[]`와 `excluded[]`로 구성된다. 후보 항목은 `suggestionId, category, reason, reasonLabel, action, baseAmount, baseCount, expectedSaving, status`, 제외 항목은 `label, amount, reason, transactionIds`다. **후보 `baseAmount`는 이번 달 누계이고 `baseCount`는 ‘이번 달 6회’ 같은 문자열 또는 null이다.** 목표 기준액·정수 건수로 대입하면 안 된다.

### 2.4 현재 Spring이 실제로 보내고 읽는 데이터

**문제** · `POST /coach/room/messages` → `CoachChatService.send` → `CoachAiClient.chat` → `POST /internal/ai/coach/chat` 순이다. [`D/coach/controller/CoachRoomController.java:35-42`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/controller/CoachRoomController.java#L35-L42), [`D/coach/service/CoachChatService.java:53-78`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/service/CoachChatService.java#L53-L78), [`D/coach/client/CoachAiClient.java:28-30`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/client/CoachAiClient.java#L28-L30) 및 [`D/coach/client/CoachAiClient.java:83-97`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/client/CoachAiClient.java#L83-L97).

| 방향 | 코드에서 확인된 계약 |
|---|---|
| 앱 → Spring | `sessionId, text`. 비공백이며 text는 최대 500자다. 사용자 ID는 인증 정보에서 얻는다. [`D/coach/dto/CoachMessageRequest.java:7-11`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/dto/CoachMessageRequest.java#L7-L11) |
| Spring → AI | `userId, sessionId, requestId, text, blocks, waitingFunds`가 전부다. 매 메시지마다 UUID를 만들고 두 목록을 다시 조회한다. [`D/coach/client/CoachAiRequest.java:8-18`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/client/CoachAiRequest.java#L8-L18) |
| 블록·나눌 돈 | `BlockResponse`에 ID·유형·명칭·아이콘·색·잔액·용량·채움률·기본 여부·목표액·시작/기한·D-day·규칙·상태와 라벨·순서·생성자·버전·연결 카테고리가 있다. `WaitingFundResponse`에는 ID·출처·라벨·설명·잔액·원금·생성시각이 있다. [`D/block/dto/BlockResponse.java:21-56`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/block/dto/BlockResponse.java#L21-L56), [`D/waitingfund/dto/WaitingFundResponse.java:11-30`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/waitingfund/dto/WaitingFundResponse.java#L11-L30) |
| AI → Spring | `completed.result`에서 비어 있지 않은 `text`와 선택적 `transfer{fromBlockId,toBlockId,amount}`만 소비한다. 알 수 없는 필드는 무시하므로 `savingGoalProposal`을 보내도 텍스트만 남는다. [`D/coach/client/CoachAiResponse.java:5-12`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/client/CoachAiResponse.java#L5-L12), [`D/coach/client/CoachAiClient.java:170-177`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/client/CoachAiClient.java#L170-L177) |
| Spring → 앱 | `text, card, aiAvailable`. 이동은 Spring이 별도 제안 카드를 만들며 AI 문구 대신 자체 문장을 쓸 수 있다. 요청 실패 시 고정 문구와 `false`다. [`D/coach/dto/CoachMessageResponse.java:5-11`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/dto/CoachMessageResponse.java#L5-L11), [`D/coach/service/CoachChatService.java:58-82`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/service/CoachChatService.java#L58-L82) |

**미확정** · 신규 절약 제안에 대해 Spring 채팅 클라이언트가 요구하는 별도 응답 구조는 발견되지 않았다. `SavingGoalCreateRequest`는 목표 생성용 입력이다. 이를 AI 응답 DTO로 간주할 근거가 없다.

## 3. AI 서버의 현재 금융 데이터 처리 구조

### 3.1 최초 요청 계약

`POST /internal/ai/coach/chat`은 `userId` 양의 정수, 공백뿐이지 않은 `sessionId`, 공백 제거 후 1~8,000자인 `text`가 필수다. `requestId`, `mood`, `moodlets`도 받을 수 있다. 금융 자료는 다음 일곱 필드이며 모두 선택이다. `null`·생략은 자료 미제공, `[]`는 전달한 목록이 비어 있다는 뜻이다. 상위 미등록 키는 422, 내부 금융 DTO의 미등록 키는 대부분 무시한다. [`app/schemas/coach_chat.py:19-70`](../../app/schemas/coach_chat.py#L19-L70) `CoachChatRequest`, [`app/schemas/finance.py:72-109`](../../app/schemas/finance.py#L72-L109) `Projection/Coverage`, [`app/schemas/finance.py:213-255`](../../app/schemas/finance.py#L213-L255) `FinanceFields`.

| 필드 | AI가 보존하는 내용 | 현재 Spring 채팅 |
|---|---|---|
| `blocks[]` | 최대 128개. `blockId, name, balance`와 선택 `type, capacity, targetAmount, status, statusLabel`. 연결 카테고리·버전 등은 버린다. | 전송 |
| `waitingFunds[]` | 최대 128개. `waitingFundId, amount`와 선택 `label, description` | 전송 |
| `transactions[]` | 최대 3,000건. `transactionId, occurredAt, amount, direction`과 선택 가맹점·계좌유형·카테고리 참조 또는 ID/코드·상태·분류자·맥락 태그·제외/취소/자기이체 플래그·`dutchPay.myShare`·블록 참조 | 미전송 |
| `transactionCoverage` | `from, to, complete`. KST 날짜 양끝 포함. 기간 역전과 범위 밖 거래를 거절한다. | 미전송 |
| `categories[]` | 최대 128개. `categoryId, code, name, categoryType`. `type` 별칭 허용. 블록 내부 카테고리로 자동 보충하지 않는다. | 미전송 |
| `savingGoals[]` | 최대 256개. `SavingGoalContext`의 필수·선택 필드는 4절 참조 | 미전송 |
| `savingSuggestions[]` | 최대 256개. C의 `suggestions[]` 항목과 유사한 `SavingSuggestionContext`. 별도 `excluded[]`는 없다. | 미전송 |

[`app/schemas/coach_room.py:15-40`](../../app/schemas/coach_room.py#L15-L40) `BlockContext/WaitingFundContext`, [`app/schemas/finance.py:16-22`](../../app/schemas/finance.py#L16-L22) 및 [`app/schemas/finance.py:117-191`](../../app/schemas/finance.py#L117-L191) `TransactionContext/SavingGoalContext/SavingSuggestionContext`. `FinanceFields.reconcile`은 중복 ID·코드, 카테고리 참조 불일치 등을 검사하고 알려진 ID와 코드를 보충한다. 본문은 실제 수신 기준 2 MiB 초과 시 413이다. [`app/main.py:14-32`](../../app/main.py#L14-L32) `ChatBodyLimit` 및 [`app/main.py:53-58`](../../app/main.py#L53-L58).

### 3.2 스냅샷의 생명주기

1. `JobManager.admit/_create`가 최초 검증된 요청 본문을 `queue[jobId]`에 두고 `Job.inbox`에는 텍스트·메시지 ID·순번을 쌓는다. `Job` 자체에 금융 원장을 복제하는 필드는 없다. [`app/core/jobs/manager.py:89-152`](../../app/core/jobs/manager.py#L89-L152), [`app/core/jobs/store.py:18-51`](../../app/core/jobs/store.py#L18-L51).
2. `_dispatch`가 본문을 꺼내 핸들러로 넘긴다. `Services.chat`은 최초 본문과 같은 inbox를 `AgentManager.chat`에 넘긴다. `request.snapshot()`이 블록·나눌 돈의 필요한 속성과 동결된 `FinanceSnapshot`을 만든다. KST 오늘은 최초 요청 객체 생성 시점에 정한다. [`app/core/jobs/manager.py:210-233`](../../app/core/jobs/manager.py#L210-L233), [`app/services/handlers.py:80-84`](../../app/services/handlers.py#L80-L84), [`app/agent/chat_manager.py:101-135`](../../app/agent/chat_manager.py#L101-L135), [`app/schemas/finance.py:194-219`](../../app/schemas/finance.py#L194-L219).
3. `ToolContext`는 사용자·세션·Job ID와 스냅샷을 가진다. `ToolExecutor`가 컨텍스트를 복사하며 동결된 금융 튜플은 공유한다. 도구 인자와 실행 기록은 복사해 격리한다. 원장 전체를 최초 모델 입력에 넣지 않는다. 감정·해당 시점 날짜·회상 내용과 이후 요청한 도구 결과가 모델에 전달된다. [`app/modules/agent/tools.py:11-17`](../../app/modules/agent/tools.py#L11-L17), [`app/modules/agent/tools.py:80-133`](../../app/modules/agent/tools.py#L80-L133), [`app/modules/agent/contracts.py:61-86`](../../app/modules/agent/contracts.py#L61-L86).
4. 같은 Job의 후속 POST도 스키마·멱등 검사를 거치지만 **새 텍스트만 추가**한다. 큐 대기 중에도 최초 본문이 유지된다. 질문 재개 시 큐에 넣는 것은 질문 결과다. `/answer`도 스냅샷을 바꾸지 않는다. 새 Job만 새 자료를 쓴다. [`app/core/jobs/manager.py:94-125`](../../app/core/jobs/manager.py#L94-L125), [`app/core/jobs/manager.py:189-225`](../../app/core/jobs/manager.py#L189-L225), [`tests/test_finance_chat_api.py:74-118`](../../tests/test_finance_chat_api.py#L74-L118) `test_no_stale_proposal/test_job_and_user_isolation`.
5. 성공 후 세션에는 사용자 발언과 최종 안내 문구를 기록한다. 장기 기억이 켜져 있으면 표시한 질문·답변도 요약 대상에 포함한다. 원장과 도구 실행 기록 전체를 대화 이력에 저장하는 경로는 없다. 최종 문구·제안에 포함된 금액은 남을 수 있다. [`app/agent/chat_manager.py:25-44`](../../app/agent/chat_manager.py#L25-L44) `_archive_dialogue`, [`app/agent/chat_manager.py:136-156`](../../app/agent/chat_manager.py#L136-L156), [`app/agent/chat_manager.py:194-233`](../../app/agent/chat_manager.py#L194-L233) `_archive_idle`.

### 3.3 금융 도구와 최종 응답

`Runtime.start/_agent` → `build_fintris_chat_tools` → `finance_tools`로 등록한다. `PlanningAgent`는 도구 이름과 설명을 보고 단계별 허용 목록을 정한다. `SimpleAgent`는 그 범위의 도구 스키마만 모델에 보내고 `ToolExecutor`가 인자를 검증하고 실행한다. **이 금융 도구들에는 백엔드 API 역호출이 없다.** 별도의 모델·웹 워커 요청은 금융 데이터 재조회 경로가 아니다. [`app/core/runtime.py:38-65`](../../app/core/runtime.py#L38-L65), [`app/tools/fintris_chat.py:46-58`](../../app/tools/fintris_chat.py#L46-L58) 및 [`app/tools/fintris_chat.py:83-104`](../../app/tools/fintris_chat.py#L83-L104), [`app/tools/finance.py:196-204`](../../app/tools/finance.py#L196-L204) 및 [`app/tools/finance.py:291-307`](../../app/tools/finance.py#L291-L307), [`app/modules/agent/planning.py:233-246`](../../app/modules/agent/planning.py#L233-L246) 및 [`app/modules/agent/planning.py:285-304`](../../app/modules/agent/planning.py#L285-L304).

| 도구 | 실제 동작 | 근거 |
|---|---|---|
| `get_saving_goals` | 카테고리 ID/코드·상태 필터 후 DTO를 그대로 직렬화한다. 진행률이나 실적을 다시 계산하지 않는다. | [`app/tools/finance.py:211-235`](../../app/tools/finance.py#L211-L235) `Goals/_catalog/get_saving_goals` |
| `get_saving_suggestions` | 전달된 후보 중 기본 `PENDING`만 조회한다. 다른 상태 지정 가능. 새 후보 산출이나 저장은 하지 않는다. | [`app/tools/finance.py:215-240`](../../app/tools/finance.py#L215-L240) `Suggestions/get_saving_suggestions` |
| `get_transactions` | 날짜·카테고리·가맹점·상태·맥락·방향 등으로 필터하고 원거래 금액 기준으로 범위·정렬을 적용한다. 개별 행에 별도 `spendingAmount`를 붙인다. | [`app/tools/finance.py:37-73`](../../app/tools/finance.py#L37-L73) 및 [`app/tools/finance.py:113-126`](../../app/tools/finance.py#L113-L126) |
| `analyze_spending` | 실지출 기준 필터·합계·건수·평균·그룹·이전 기간 비교를 Python으로 계산한다. | [`app/tools/finance.py:129-193`](../../app/tools/finance.py#L129-L193) `_expenses/_groups/analyze_spending` |
| `get_categories` | 실제 ID·코드·이름·유형을 확인한다. | [`app/tools/finance.py:207-228`](../../app/tools/finance.py#L207-L228) |
| `propose_saving_goal` | `categoryId, targetAmount` 필수. 날짜·연결 블록·후보 ID 선택. 목표용 기준과 예상액을 계산해 사용자 확인용 제안만 만든다. | [`app/tools/finance.py:243-288`](../../app/tools/finance.py#L243-L288) `GoalArguments/propose_saving_goal` |

목록은 기본 20개·최대 50개로 요청하고 페이지 바이트 한도 때문에 더 적게 나갈 수 있다. `nextOffset/hasMore`를 확인해야 한다. `available=false`를 0건으로 읽으면 안 된다. [`app/tools/finance.py:23-34`](../../app/tools/finance.py#L23-L34) 및 [`app/tools/finance.py:76-110`](../../app/tools/finance.py#L76-L110) `_window/_page`.

`CoachChatResponse`는 `text`, 객체 또는 null인 `transfer`, 제안 성공 시에만 `savingGoalProposal`을 낸다. 두 종류를 함께 내지 않는다. 현재 절약 제안 필드는 `categoryId, categoryCode, categoryName, baseAmount, targetAmount, expectedSaving, startDate, endDate, linkedBlockId, suggestionId, requiresUserConfirmation`이다. 두 연결 ID에는 null을 허용하며 확인 플래그는 true여야 한다. [`app/schemas/coach_chat.py:88-108`](../../app/schemas/coach_chat.py#L88-L108), [`app/schemas/finance.py:258-277`](../../app/schemas/finance.py#L258-L277) `SavingGoalProposal.consistent`. 최종 행동 선택과 기록 시점은 7절에서 다룬다.

<a id="schema"></a>

## 4. 기존 절약 목표 스키마와 신규 스키마 비교

비교 기준은 [`O/saving/dto/SavingGoalResponse.java:10-40`](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/saving/dto/SavingGoalResponse.java#L10-L40), [`O/saving/dto/SavingGoalCreateRequest.java:8-16`](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/saving/dto/SavingGoalCreateRequest.java#L8-L16), [`O/saving/service/SavingGoalCalculator.java:9-30`](https://github.com/KAU-DoThis/Back_end/blob/7b61c39c7424da28c7b2677e74cf99bc8f32f199/src/main/java/com/dothis/fintris/saving/service/SavingGoalCalculator.java#L9-L30), [`D/saving/dto/SavingGoalResponse.java:11-70`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/dto/SavingGoalResponse.java#L11-L70), [`app/schemas/finance.py:160-179`](../../app/schemas/finance.py#L160-L179) `SavingGoalContext`다. 아래 dev 열은 **목표 조회 응답**이다. 현재 `CoachAiRequest`에는 목표 배열 자체가 없다.

| 의미 | 이전 백엔드 O | 현재 백엔드 D | 담당자 예정 예시 | 로컬 AI `savingGoals[]` |
|---|---|---|---|---|
| 목표 식별 | `savingGoalId` | 유지 | 예시 생략 | 필수 |
| 카테고리 | `category{categoryId,code,name}` | 유지 | `categoryName`만 | 중첩 3개 필수 |
| 기간 | `startDate, endDate` | 유지 | 동일 | 둘 다 필수 |
| 남은 일수 | 없음 | 없음 | `daysLeft` | 무시 |
| 기준액 | `baseAmount` 3개월 평균 | `baseAmount` 시작 월의 전월 합계 | `lastMonthAmount` | `baseAmount` 필수. 의미 구분 정보 없음 |
| 기준 건수·평균 | 없음 | `baseCount` 정수, `averageAmount` 정수 또는 null | `lastMonthCount, averageAmount` | 둘 다 무시 |
| 목표 | `targetAmount` | `targetAmount`와 nullable `targetCount` | 동일 | 금액 필수, 횟수 무시 |
| 실적 | `spent` | `spent`와 nullable `spentCount` | `spentAmount, spentCount` | `spent` 필수, 횟수 무시 |
| 진행률 | `progressRate` | nullable 정수, 100 초과 가능 | `progressRate` | 선택적 비음수 유한 float, 100 초과 허용 |
| 예상액 | `expectedSaving` | 유지 | 동일 | 필수 |
| 상태·연결 | `status, linkedBlock{blockId,name}` | 유지 | 예시 생략 | 상태 필수, 연결 선택 |
| 후보·확정·나눌 돈 | `suggestionId, confirmedSaving, waitingFundId` | 유지 | 예시 생략 | 앞 두 값 선택, `waitingFundId` 무시 |

**문제** · 현재 스키마 규칙으로 보면 다음 두 실패 양상이 다르다. [`app/schemas/finance.py:72-74`](../../app/schemas/finance.py#L72-L74) `Projection`, [`app/schemas/finance.py:160-191`](../../app/schemas/finance.py#L160-L191), [`app/main.py:53-58`](../../app/main.py#L53-L58) 기준의 정적 판정이다.

- 담당자 예시 객체를 그대로 `savingGoals[]`에 넣으면 `savingGoalId, category, baseAmount, status, spent`가 빠져 422 대상이다. 필드가 예시에서 생략된 사실만으로 삭제가 확정된 것은 아니다.
- dev 조회 항목을 다른 필드가 모두 유효한 상태에서 넣으면 새 건수·평균·`waitingFundId`가 조용히 버려진다. 정수 진행률은 float로 표현될 수 있다. 현행 `get_saving_goals`가 계산하지 않더라도 자료형과 모든 값의 원형 보존이 보장되지는 않는다.
- C의 `suggestions[]`는 항목 단위로 옮길 수 있으나 전체 응답 객체를 `savingSuggestions`에 넣으면 배열 형식에 맞지 않는다. `excluded` 전달 방식은 미확정이다.

<a id="responsibility"></a>

## 5. 금융 데이터 조회 및 계산 책임 분석

| 상황 | 현재 담당 | 권장 경계 |
|---|---|---|
| 기존 목표·후보 조회 | Spring이 수치를 만들고 AI가 전달된 항목을 필터링한다. 설명은 대체로 LLM이 쓴다. | 전달된 금액·횟수·진행률·남은 일수·예상액을 그대로 사용한다. 값이 없으면 미제공으로 표현한다. 숫자가 포함된 조회 문구는 원본 값과 대조하거나 서버가 직접 구성한다. |
| 일반 소비 분석 | LLM이 기간·조건·도구를 선택한다. Python이 원장을 필터링하고 합계·횟수·평균·비교를 계산한다. | 분석 기간과 자료 완전성을 표시한다. 이 통계를 기존 목표의 공식 수치로 덮어쓰지 않는다. |
| 신규 목표 제안 | LLM이 `targetAmount` 인자를 제공한다. Python이 카테고리·제안 조건·기준액과 예상액을 검증·계산한다. 현재 Spring은 해당 제안을 처리하지 않는다. | LLM은 사용자 의도·절대 목표·감축량을 구분한다. 합의된 입력에 대해서만 Python이 신규 미리보기를 계산하거나 Spring이 제공한 미리보기를 사용한다. 최종 생성 검증과 저장은 Spring이 담당한다. |

**일반 분석의 계산 범위** · `spending`은 출금 중 취소·제외·자기이체 플래그·`SELF_TRANSFER`를 빼고 더치페이 내 몫을 우선한다. `coverage_status`는 `NOT_PROVIDED/UNKNOWN/OUTSIDE/PARTIAL/COMPLETE`를 구별한다. 관측 합계·건수는 제공분 기준이며 전체 합계·건수·건당 정수 평균은 완전한 범위에서만 제공한다. 월평균은 온전한 달력 월 수로 나누며 빈 달도 포함한다. 이전 기간은 전체 월이면 같은 개월 수, 월초~월중이면 지난달 같은 기간, 나머지는 직전 같은 일수다. 이전 범위도 완전하고 조건에 맞는 거래가 있어야 차이를 낸다. [`app/modules/analysis/spending.py:11-49`](../../app/modules/analysis/spending.py#L11-L49), [`app/tools/finance.py:165-193`](../../app/tools/finance.py#L165-L193). Spring 소비 분석의 반복 판정용 3개월은 [`D/analysis/service/SpendingAnalysisService.java:35-52`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/analysis/service/SpendingAnalysisService.java#L35-L52) 및 [`D/analysis/service/SpendingAnalysisService.java:78-83`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/analysis/service/SpendingAnalysisService.java#L78-L83) `recurring`에서 별도로 사용한다.

**현재 신규 제안의 한계** · `GoalArguments`는 절대 목표 금액만 받는다. ‘2회 줄여줘’, ‘20% 줄여줘’, ‘2만원 아껴줘’에서 목표와 감축량을 구분하고 변환하는 전용 Python 경로가 없다. 모델이 인자로 환산한 값이 실제 의도와 일치하는지 검증하지 못한다. 모델이 실제로 어떤 산술을 수행했는지는 테스트만으로 알 수 없다. [`app/tools/finance.py:243-288`](../../app/tools/finance.py#L243-L288), [`app/services/coach_chat.py:222-232`](../../app/services/coach_chat.py#L222-L232).

**기존 스냅샷으로 충분한가**

- 실제 dev가 전송하는 두 목록으로는 불충분하다. `propose_saving_goal`은 먼저 `categories`에서 `EXPENSE`를 찾으므로 현재 본문 그대로라면 `INVALID_GOAL_CATEGORY`가 우선이다. 목표 목록 미제공은 `GOALS_NOT_PROVIDED`, 전 기간 거래가 없으면 `BASELINE_UNAVAILABLE`로 거절한다. 기존 목표가 없음을 확인한 빈 배열과 미제공은 구분해야 한다.
- AI 확장 계약만 보면 전체 거래와 정확한 범위, 실제 카테고리, 전체 진행 목표, 필요 시 블록·후보가 있으면 Python 집계가 가능하다. 다른 카테고리의 기존 목표나 이번 달 후보 금액으로 신규 카테고리의 전월 기준을 복원할 수 없다. 거래 잘림·누락된 제외 표시, 자기이체 판별, 더치페이·취소 반영 시각에 따라 차이가 생긴다. Spring 목표 쿼리에는 자기이체 플래그·코드를 따로 거르는 조건이 없어 `excluded`가 동일하게 채워지는지 확인이 필요하다. [`D/transaction/repository/TransactionRepository.java:124-137`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/transaction/repository/TransactionRepository.java#L124-L137), [`app/modules/analysis/spending.py:44-59`](../../app/modules/analysis/spending.py#L44-L59).
- 현재 AI는 기준 기간 종료일이 오늘 이상이면 거절한다. Spring은 미래 시작을 허용하고 해당 전월에 현재 조회되는 값으로 검사한다. 월 경계에서 Job을 이어 쓰거나 일부 거래만 들어온 미래 기준월을 사용할 때 결과가 달라질 수 있다. [`app/modules/analysis/spending.py:52-59`](../../app/modules/analysis/spending.py#L52-L59) `baseline`, [`D/saving/service/SavingGoalService.java:62-90`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/saving/service/SavingGoalService.java#L62-L90).

**권장안 · 합의 전** · 최초 스냅샷에 제안 가능한 카테고리별 실제 ID·기준 월·집계 시점·전월 전체 금액과 건수·완전성, 기존 진행 목표 목록을 함께 받는 방식을 먼저 검토한다. 제안 가능한 범위를 넘어선 시작 월이거나 기준이 불명확하면 숫자 제안을 보류한다. 별도 역호출 API는 전제하지 않는다.

1. 이미 계산된 값은 그대로 표시한다. 금액·횟수형 모두 사용자 지정값과 산출값을 구별한다. ‘4회로’와 ‘4회 줄여’를 혼동할 여지가 있으면 질문한다.
2. **신규 미리보기 계산이 허용되는 경우에만** Python에서 2.2절과 같은 단위·정수식·검증을 적용한다. 전달된 `averageAmount`를 곱하거나 LLM의 계산 결과로 기존 수치를 교체하지 않는다. Java의 정수 범위와 곱셈 오버플로 처리도 맞춘다. 허용되지 않으면 사용자 의도와 목표 입력만 전달하고 Spring이 확인 화면에서 수치를 산출하는 방안이 있다.
3. 승인 시 Spring이 중복·소유권·기준 월·최신 거래·후보 상태를 다시 확인한다. 미리보기와 숫자가 달라지면 재확인하도록 합의한다. 현재 `create`는 곧바로 저장하므로 차이 확인을 어디서 할지도 정해야 한다.

## 6. 절약 목표 관련 수정 필요 사항

### 6.1 직전 3개월 기준이 남은 위치

| 구분 | 위치 및 영향 |
|---|---|
| 실제 계산 | [`app/modules/analysis/spending.py:7-13`](../../app/modules/analysis/spending.py#L7-L13) `BASELINE_MONTHS=3`, [`app/modules/analysis/spending.py:52-59`](../../app/modules/analysis/spending.py#L52-L59) `baseline`. 시작 월 전 3개월을 모두 요구해 같은 카테고리 합을 3으로 내림 나눗셈한다. 상수 옆 dev 참조 주석도 옛 기준이다. |
| 제안·도구 설명 | [`app/tools/finance.py:243-288`](../../app/tools/finance.py#L243-L288) `GoalArguments/propose_saving_goal`가 위 함수를 호출한다. [`app/tools/finance.py:300-306`](../../app/tools/finance.py#L300-L306)에서 ‘직전 3개월 평균보다 작아야 한다’고 명시한다. 이 설명은 Planner 카탈로그와 Executor 도구 스키마 모두에 노출된다. |
| 프롬프트 | [`app/services/coach_chat.py:219-235`](../../app/services/coach_chat.py#L219-L235) `_CONTEXT_GUIDANCE`에 ‘직전 3개월 전체’와 금액형 호출 형식이 있다. `FINTRIS_CHAT_PROMPT`와 `FINTRIS_PLANNER_PROMPT`가 공유한다. [`app/services/coach_chat.py:259-281`](../../app/services/coach_chat.py#L259-L281), [`app/core/runtime.py:38-45`](../../app/core/runtime.py#L38-L45). |
| 최종 문구·제안 DTO | [`app/services/coach_chat.py:19-28`](../../app/services/coach_chat.py#L19-L28), [`app/services/coach_chat.py:108-129`](../../app/services/coach_chat.py#L108-L129) `_saving_response`는 ‘기준 지출액 … 대비’라고 쓰며 ‘3개월 평균 대비’라는 고정 문구 자체는 없다. 금액만 설명한다. [`app/schemas/finance.py:258-277`](../../app/schemas/finance.py#L258-L277)도 횟수 필드가 없다. |
| 기존 테스트 | [`tests/test_finance.py:161-209`](../../tests/test_finance.py#L161-L209) `proposal_case/test_goal_proposal/test_goal_checks`, [`tests/test_finance.py:214-243`](../../tests/test_finance.py#L214-L243), [`tests/test_finance_chat_api.py:23-106`](../../tests/test_finance_chat_api.py#L23-L106), [`tests/test_finance_docs.py:37-45`](../../tests/test_finance_docs.py#L37-L45) 및 [`tests/test_finance_docs.py:60-66`](../../tests/test_finance_docs.py#L60-L66)이 기존 예시·기준액에 의존한다. |
| 전달 문서 | [`docs/BACKEND_API.md:44-46`](../../docs/BACKEND_API.md#L44-L46), [`docs/BACKEND_API_EXAMPLES.md:16-49`](../../docs/BACKEND_API_EXAMPLES.md#L16-L49), [`docs/integration/BACKEND_AI_FINAL_HANDOFF.ko.md:146-164`](../../docs/integration/BACKEND_AI_FINAL_HANDOFF.ko.md#L146-L164) 및 [`docs/integration/BACKEND_AI_FINAL_HANDOFF.ko.md:204-222`](../../docs/integration/BACKEND_AI_FINAL_HANDOFF.ko.md#L204-L222), [`docs/integration/FINANCIAL_AGENT_IMPLEMENTATION.ko.md:20`](../../docs/integration/FINANCIAL_AGENT_IMPLEMENTATION.ko.md#L20) 및 [`docs/integration/FINANCIAL_AGENT_IMPLEMENTATION.ko.md:107-109`](../../docs/integration/FINANCIAL_AGENT_IMPLEMENTATION.ko.md#L107-L109), [`docs/integration/FRONTEND_AI_ACTIONS.ko.md:33-46`](../../docs/integration/FRONTEND_AI_ACTIONS.ko.md#L33-L46)에 이전 산식·예시·승인 가정이 남아 있다. |
| 과거 조사 기록 | [`docs/integration/CURRENT_INTEGRATION_AUDIT.ko.md:192-217`](../../docs/integration/CURRENT_INTEGRATION_AUDIT.ko.md#L192-L217) 및 [`docs/integration/CURRENT_INTEGRATION_AUDIT.ko.md:253`](../../docs/integration/CURRENT_INTEGRATION_AUDIT.ko.md#L253), [`docs/integration/CURRENT_INTEGRATION_AUDIT.ko.md:523`](../../docs/integration/CURRENT_INTEGRATION_AUDIT.ko.md#L523)은 당시 브랜치 비교로 읽어야 한다. |

**구분해서 유지할 부분** · `analyze_spending`이 반환하는 `monthlyAverage`는 사용자가 선택한 전체 달 수에 따라 달라진다. [`tests/test_finance.py:90-108`](../../tests/test_finance.py#L90-L108)과 [`tests/test_finance_chat_api.py:44-49`](../../tests/test_finance_chat_api.py#L44-L49)의 3개월 평균은 일반 분석 검증이다. [`app/schemas/classify.py:168`](../../app/schemas/classify.py#L168), [`app/services/classify.py:42`](../../app/services/classify.py#L42), [`app/modules/analysis/recurring.py:170`](../../app/modules/analysis/recurring.py#L170)의 초기 분류·반복지출 설명도 목표 산식과 별개다. 거래를 3개월치 전달하라는 문서 권장 범위와 신규 목표에 3개월치가 필수라는 조건을 구분해야 한다.

### 6.2 기존 문서로 보는 불일치 규모

다음은 기존 AI 문서 예시의 거래가 Spring에도 동일하게 있고 나머지 검증을 통과한다는 가정하에 두 코드의 산식을 대조한 결과다. 실제 DB에 요청하지 않았다.

| 기존 예시 | 로컬 AI 결과 | 현재 dev 규칙 적용 시 |
|---|---|---|
| [`docs/integration/BACKEND_AI_FINAL_HANDOFF.ko.md:113-127`](../../docs/integration/BACKEND_AI_FINAL_HANDOFF.ko.md#L113-L127)의 교통비 9~11월 90,000·72,000·90,000원, 12월 목표 60,000원 | 기준 84,000원, 예상 24,000원 | 기준 90,000원, 예상 30,000원. 차이 6,000원 |
| [`docs/BACKEND_API_EXAMPLES.md:23-49`](../../docs/BACKEND_API_EXAMPLES.md#L23-L49)의 카페 10월 90,000원, 11월 0원, 12월 목표 20,000원 | 기준 30,000원, 예상 10,000원 | 기준 0원. `SAVING_GOAL_NO_EXPECTED_SAVING`으로 거절 |

**수정 범위** · 상수만 바꾸면 횟수형 입력·응답, 신규 제안용 전월 자료, 과거 목표 해석, 원본 정밀도, 후보와 목표 기준 분리, 승인 경로가 남는다. 조회 문구는 모델이 수치를 임의 변경하지 못하도록 보완할 필요가 있다. 현재 `_qualify_spending`은 거래 범위 경고에 집중하고 목표 조회 숫자를 일일이 검증하지 않는다. [`app/services/coach_chat.py:139-191`](../../app/services/coach_chat.py#L139-L191). 필드가 바뀌면 사적 수치의 웹 도구 유출 방지 검사도 함께 점검한다. [`app/tools/web.py:46-85`](../../app/tools/web.py#L46-L85) `_protect`.

<a id="job"></a>

## 7. 채팅 Job 후속 메시지 처리 흐름

### 7.1 접수와 순번의 의미

같은 사용자·세션의 `coach.chat`에 새 키 또는 키 없이 제출한 정상 요청을 기준으로 한다. `POST /internal/ai/coach/chat`은 **202 접수증**을 반환한다. 채팅 한 건의 최종 결과는 Job당 하나다.

| 필드 | 갱신 주체와 시점 | 해석 |
|---|---|---|
| `messageId, messageSeq` | `ChatInbox.append`에서 UUID와 현재 메시지 수 + 1 부여. [`app/core/jobs/inbox.py:7-30`](../../app/core/jobs/inbox.py#L7-L30) | Job별 1부터 시작하는 서버 접수 순서다. |
| `appended` | `submit`이 `message.seq > 1`로 계산한다. [`app/api/v1/jobs.py:20-47`](../../app/api/v1/jobs.py#L20-L47), [`app/schemas/jobs.py:41-51`](../../app/schemas/jobs.py#L41-L51) | 최초 메시지는 false, 후속은 true. 재전송에서는 원래 값이다. 모델 반영 확인용 필드가 아니다. |
| `acceptedInputSeq` | `Job.snapshot`이 `inbox.version = len(messages)`를 읽는다. [`app/core/jobs/store.py:44-51`](../../app/core/jobs/store.py#L44-L51) | 접수 즉시 증가한다. |
| `appliedInputSeq` | `ChatInbox.mark_applied`가 0에서 시작해 현재 접수 범위 안에서만 전진한다. [`app/core/jobs/inbox.py:17-35`](../../app/core/jobs/inbox.py#L17-L35), [`app/modules/agent/planning.py:219-228`](../../app/modules/agent/planning.py#L219-L228), [`app/modules/agent/simple_agent.py:82-99`](../../app/modules/agent/simple_agent.py#L82-L99) | 모델 호출 예산이 남아 있을 때 호출 **직전** 구성한 입력 버전이다. 전송 성공·추론 완료·의미 이해를 보증하지 않는다. |
| `input_version` | `ToolExecution`은 호출 시점 버전, `AgentResult`는 최종 판단에 사용한 버전을 가진다. [`app/modules/agent/tools.py:48-57`](../../app/modules/agent/tools.py#L48-L57), [`app/modules/agent/contracts.py:88-96`](../../app/modules/agent/contracts.py#L88-L96) | 응답 및 행동 선택에 쓰는 내부 정보다. |
| `lastEventSeq` | `JobStore.record`가 상태·활동·모델·도구 등 이벤트마다 증가시킨다. [`app/core/jobs/store.py:68-85`](../../app/core/jobs/store.py#L68-L85) | 메시지 순번과 독립적이다. |

**접수 경계** · `JobManager.admit`은 먼저 `(kind,user,session,key)`와 검증된 본문 지문을 확인한다. 같은 키·같은 본문은 보관 기간 내 원래 메시지와 Job의 현재 상태를 반환하고 다른 내용이면 409다. 본문 `requestId`와 헤더 `Idempotency-Key`가 동시에 있으면 일치해야 한다. `_active_chat`은 별도 활성 맵 없이 저장소를 순회해 유형·사용자·세션이 같고 종료·정지 요청 전이며 기한이 남은 Job을 찾는다. 기한이 지나면 실패 처리를 시작하고 새 Job 생성을 시도한다. 조회부터 `append`, `input.accepted` 기록과 질문 재개까지 동기 실행한다. [`app/core/jobs/manager.py:89-135`](../../app/core/jobs/manager.py#L89-L135), [`app/api/v1/jobs.py:16-37`](../../app/api/v1/jobs.py#L16-L37).

**실행 순서** · `_dispatch`는 사용자별로 채팅 하나만 실행하게 한다. 다른 세션은 다른 Job으로 대기할 수 있다. `queued` 상태여도 같은 세션의 활성 Job이면 메시지를 받는다. `waiting_for_user`는 실행 슬롯을 돌려주고 사용자별 실행 순서는 유지한다. [`app/services/handlers.py:55-63`](../../app/services/handlers.py#L55-L63) `register`, [`app/core/jobs/manager.py:137-162`](../../app/core/jobs/manager.py#L137-L162) 및 [`app/core/jobs/manager.py:210-245`](../../app/core/jobs/manager.py#L210-L245).

### 7.2 입력 변화 감지와 재계획

1. **모델 입력** · `AgentInput.user_messages/model_messages`가 첫 요청과 `inbox.messages[1:version]`을 순서대로 개별 user 발언으로 넣는다. 실행 단계에서도 첫 메시지의 JSON에 원 요청이 있고 후속 발언은 따로 붙는다. 회상 검색 중 입력이 바뀌면 최신 발언으로 다시 검색한다. [`app/modules/agent/contracts.py:57-86`](../../app/modules/agent/contracts.py#L57-L86), [`app/modules/agent/planning.py:233-246`](../../app/modules/agent/planning.py#L233-L246) 및 [`app/modules/agent/planning.py:290-301`](../../app/modules/agent/planning.py#L290-L301).
2. **Planner** · `_decide`는 이전 계획·재사용 가능한 수행 결과·중단 호출 내역과 추가 메시지를 함께 보낸다. 호출 반환 및 예외 시점에 버전이 바뀌었으면 기존 판단을 버리고 `run`에서 다시 시도한다. `DIRECT`면 기존 계획을 폐기하고 직접 답하며, `PLAN`이면 단계 출처·허용 도구를 검사한다. 재사용할 완료 단계는 앞부분만 허용하고 마지막 답을 만드는 새 단계를 남긴다. [`app/modules/agent/planning.py:58-84`](../../app/modules/agent/planning.py#L58-L84), [`app/modules/agent/planning.py:134-160`](../../app/modules/agent/planning.py#L134-L160), [`app/modules/agent/planning.py:195-269`](../../app/modules/agent/planning.py#L195-L269).
3. **Executor** · `SimpleAgent.run_loop`가 모델 요청 전, 응답·예외 직후, 배치 개별 도구 실행 전, 실행한 호출과 결과를 모은 뒤 입력을 검사한다. 계획 단계에서는 버전 차이로 `InputChanged`를 올린다. `PlanningAgent._execute`도 각 단계 시작·반환과 마지막 반환 직전에 검사한다. 진행 중·대기 단계를 중단하고 다시 계획한다. 단독 `SimpleAgent`의 새 발언 추가 후 루프 계속 경로와 운영 `PlanningAgent` 경로를 구분했다. [`app/modules/agent/simple_agent.py:53-152`](../../app/modules/agent/simple_agent.py#L53-L152), [`app/modules/agent/planning.py:259-319`](../../app/modules/agent/planning.py#L259-L319), [`app/agent/progress.py:68-93`](../../app/agent/progress.py#L68-L93) `interrupt_remaining/revise_plan`.
4. **질문** · 대기 중 새 일반 채팅은 메시지로 추가하고 질문을 닫는다. `interruptedBy=user_message`를 반환해 재계획한다. `POST /internal/ai/jobs/{jobId}/answer`는 `questionId, answer`를 검증하고 질문의 도구 결과로 재개한다. 별도의 `messageSeq`를 만들지 않고 바로 재계획을 강제하지 않는다. 닫힌 질문은 409, 허용 옵션 위반은 422다. [`app/core/jobs/manager.py:168-225`](../../app/core/jobs/manager.py#L168-L225) `ask_user/answer/_resume_question`, [`app/api/v1/jobs.py:105-113`](../../app/api/v1/jobs.py#L105-L113), [`app/tools/ask_user.py:8-24`](../../app/tools/ask_user.py#L8-L24).

### 7.3 모델 생성부터 Job 완료까지

| 순서 | 실제 처리와 검증 |
|---|---|
| ① 워커 결과 수신 | `ResultConsumer.dispatch`가 요청 ID를 대조하고 `validate_result`가 불완전한 생성, 도구 범위·인자 및 구조화 결과를 검사해 Future를 완료한다. 이 순간에는 아직 Job이 실행 중일 수 있다. [`app/core/model_requests/manager.py:68-89`](../../app/core/model_requests/manager.py#L68-L89), [`app/protocols/worker.py:290-321`](../../app/protocols/worker.py#L290-L321) |
| ② 최종 응답 선택 | `DIRECT` 응답은 `_decide`의 버전 재검사를 통과해야 한다. `PLAN`은 마지막 단계의 모델 응답 직후 `sync_inputs`, 단계 근거 검사 및 최종 버전 검사를 거친다. [`app/modules/agent/simple_agent.py:90-109`](../../app/modules/agent/simple_agent.py#L90-L109) 및 [`app/modules/agent/simple_agent.py:145-152`](../../app/modules/agent/simple_agent.py#L145-L152), [`app/modules/agent/planning.py:219-231`](../../app/modules/agent/planning.py#L219-L231) 및 [`app/modules/agent/planning.py:297-319`](../../app/modules/agent/planning.py#L297-L319) |
| ③ 기록 전 검증 | `AgentManager.chat`이 유효한 비공백 결과와 **`result.input_version == inbox.applied == inbox.version`**을 확인한다. 이 마지막 방어에서 불일치하면 `INVALID_RESPONSE`로 실패한다. 실제 재계획은 그 앞의 에이전트 루프가 맡는다. [`app/agent/chat_manager.py:132-161`](../../app/agent/chat_manager.py#L132-L161) |
| ④ 금융 행동 및 기록 | `finalize_chat_execution`이 `build_chat_response`를 사용해 문구를 정한다. 최신 버전의 실제 도구 실행 기록만 사용하고 마지막 거절·최종 생략·상이한 후보·두 종류 충돌을 차단한다. 동일한 성공은 하나로 합친다. 모델 문장에 담긴 JSON으로 행동을 만들지 않는다. 사용자 발언들과 최종 문구 한 개를 세션에 넣는다. [`app/services/coach_chat.py:67-129`](../../app/services/coach_chat.py#L67-L129) 및 [`app/services/coach_chat.py:171-209`](../../app/services/coach_chat.py#L171-L209), [`app/agent/chat_manager.py:143-156`](../../app/agent/chat_manager.py#L143-L156) |
| ⑤ 결과 저장 및 종료 | `Services.chat`이 같은 실행 기록으로 반환 DTO를 다시 구성하고 `bind`가 직렬화한 후 `Progress.release`로 계획을 정리한다. `JobManager._run`의 성공 분기가 `_finish`를 호출해 result·error·종료 시각을 저장하고 타이머를 취소한 뒤 `completed`를 기록한다. 정지 사유가 우선하면 결과는 null이다. [`app/services/handlers.py:33-53`](../../app/services/handlers.py#L33-L53) 및 [`app/services/handlers.py:80-84`](../../app/services/handlers.py#L80-L84), [`app/agent/progress.py:125-145`](../../app/agent/progress.py#L125-L145), [`app/core/jobs/manager.py:247-274`](../../app/core/jobs/manager.py#L247-L274) |
| ⑥ 활성 해제 | 종료 상태를 기록한 순간부터 `_active_chat`이 제외한다. 이후 Task 완료 콜백 `_released`가 실행 맵·대기 질문·사용자 직렬화 상태를 정리하고 다음 Job을 배정한다. 저장 레코드와 멱등 키는 TTL 후 제거한다. [`app/core/jobs/manager.py:127-135`](../../app/core/jobs/manager.py#L127-L135) 및 [`app/core/jobs/manager.py:225-245`](../../app/core/jobs/manager.py#L225-L245), [`app/core/jobs/store.py:87-95`](../../app/core/jobs/store.py#L87-L95) |

<a id="timing"></a>

## 8. 메시지 도착 시점별 검증 결과

**판정 기준** · 아래의 ‘도착’은 AI가 `admit`에서 새 입력을 받아들이는 시점이다. 네트워크 도착·앱 전송 시각은 그보다 앞설 수 있다. 같은 사용자·세션에서 정상 접수하고 한도·취소·실패가 없다고 가정한다. ‘반영’은 해당 발언이 실제 모델 요청에 들어갔다는 의미다. 근거 T1~T9는 10절의 기존 테스트다.

| 시점 | 같은 Job에 추가되는가 | 모델과 재처리 | 유실·이전 답 또는 행동 가능성 | 검증 |
|---|---|---|---|---|
| 1. 최초 `queued` | 예 | 시작 시점까지 받은 모든 발언을 첫 계획에 넣는다. 아직 폐기할 답이 없다. | 정상 완료 시 누락 경로를 찾지 못했다. 재개 대기 큐라면 질문 결과 전달 후 버전을 다시 본다. | T1·T4 |
| 2. Planner 호출 중 | 예 | 이전 결정·오류를 버리고 최신 입력으로 Planner를 다시 호출한다. | 이전 `DIRECT` 또는 계획을 확정하지 않는다. | T2·T3 |
| 3. Executor 실행 중 | 예, 실행을 양보한 지점 | 변경을 감지하면 `InputChanged`, 남은 단계 중단, 재계획 또는 직접 답변으로 전환한다. | 재사용 가능한 조회는 남지만 구버전 행동은 제외한다. | T3·T5 |
| 4. 도구 실행 중 | 비동기 대기 중에는 예 | 진행 중인 호출은 마칠 수 있다. 실제 실행한 쌍만 보존하고 뒤 호출을 건너뛴 뒤 재계획한다. 로컬 금융 계산 자체는 중간에 양보하지 않는다. | 이전 조회를 선택적으로 재사용한다. 이미 실행된 제안을 새 버전의 행동으로 채택하지 않는다. | T3·T5·T6 |
| 5. `waiting_for_user` | 기한 내 일반 채팅은 예 | 질문 종료 → 재개 큐 → 최신 입력으로 재계획한다. 명시적 `/answer`는 별도 경로다. | 늦은 명시 답변은 거절한다. 취소·기한 만료는 9절 참고. | T4 |
| 6. 최종 문구 생성 중 | 예 | 워커 응답이 돌아온 뒤 구버전이면 폐기한다. 새 `DIRECT` 또는 수정 계획으로 답을 다시 생성한다. | 이전 문구·제안을 결과나 완료 대화로 확정하지 않는다. | T2·T6 |
| 7. 생성 완료, 아직 `running` | 워커 응답 도착 후 Task 재개 전까지는 가능 | 먼저 추가되면 응답 직후 검사에서 다시 처리한다. Task가 최종 검사 이후까지 계속 실행하면 8번과 같다. | 워커의 생성 종료만으로 답을 확정하지 않는다. | 7.3절 코드. Future 완료 직후의 정확한 순서는 미검증 |
| 8. 마지막 검사~`completed` | 현재 경로에서 별도 HTTP 접수의 끼어들기 불가 | 같은 이벤트 루프에서 양보 없이 확정한다. 대기 중이던 다음 접수는 새 Job으로 간다. | 이전 Job의 답은 유지된다. 새 발언은 다음 Job에서 처리한다. | T7 및 9.1절. 최종화 중 예약한 다음 콜백 확인 |
| 9. 이미 `completed` | 새 키라면 아니오 | 새 Job, 순번 1, 새 스냅샷과 보존된 세션 이력을 사용한다. | 기존 완료·제안을 소급 취소하지 않는다. 동일 키·동일 본문 재전송은 이전 접수증을 돌려준다. | T1·T2·T7 |

<a id="race"></a>

## 9. 경쟁 조건 및 메시지 유실 가능성

### 9.1 AI의 정상 완료 조건

**확인** · 현재 등록된 채팅 핸들러와 한 프로세스·한 이벤트 루프 안에서는 정상 `completed` 시 `acceptedInputSeq == appliedInputSeq == result.input_version`이 성립한다. 앞의 둘은 폴링 필드이고 마지막은 내부 값이다. 단순히 마지막에 두 숫자를 맞추는 코드가 아니다.

- **접수가 먼저**라면 `_active_chat` 조회와 실제 `append` 사이에 `await`가 없다. 예컨대 1번 모델 대기 중 2·3번을 접수하면 일시적으로 `accepted=3, applied=1`이다. 기존 응답이나 예외를 폐기하고 1~3번 발언으로 호출할 때 `applied=3`으로 바뀐다. 매번 한 건씩 재계획할 필요는 없다. [`app/core/jobs/manager.py:89-135`](../../app/core/jobs/manager.py#L89-L135), [`app/modules/agent/contracts.py:61-76`](../../app/modules/agent/contracts.py#L61-L76), [`tests/test_chat_followups_api.py:32-60`](../../tests/test_chat_followups_api.py#L32-L60).
- **최종 검사가 먼저**라면 `_decide` 또는 `run_loop/_execute` 최종 버전 확인에서 `AgentManager.chat`의 세 값 비교, 문구 처리, 이력 반영, DTO 변환, 계획 해제, `_finish`까지 다른 Task에 실행을 넘기는 대기가 없다. 중첩 코루틴의 반환을 받는 `await`가 있어도 해당 반환 도중 새 I/O나 대기를 시작하지 않는다. 따라서 후속 접수와의 관계에서는 검사와 완료 전환이 원자적으로 실행된다. [`app/agent/chat_manager.py:132-164`](../../app/agent/chat_manager.py#L132-L164), [`app/services/handlers.py:33-53`](../../app/services/handlers.py#L33-L53), [`app/core/jobs/manager.py:247-274`](../../app/core/jobs/manager.py#L247-L274), [`tests/test_chat_followups_api.py:113-142`](../../tests/test_chat_followups_api.py#L113-L142).
- 이 보장은 `asyncio.Lock`이나 DB 트랜잭션에 의존하지 않는다. `AgentManager._lock`은 채팅 접수와 완료를 함께 잠그지 않는다. 범용 `_finish`에도 입력 버전 검사가 없다. [`app/core/jobs/store.py:61-72`](../../app/core/jobs/store.py#L61-L72), [`app/agent/chat_manager.py:75-88`](../../app/agent/chat_manager.py#L75-L88), [`app/core/runtime.py:24-45`](../../app/core/runtime.py#L24-L45), [`Dockerfile:23`](../../Dockerfile#L23). 향후 저장부에 비동기 대기가 생기면 **기록 전에** 버전 확인과 완료 권한 확보를 함께 처리하고 불일치 시 재계획해야 한다. 현 경로에 고정 대기 시간을 추가할 근거는 없다.
- **한계** · 요청을 보낸 순서와 서버 접수 순서가 다르면 `messageSeq`는 후자를 따른다. 동일 프로세스의 서로 다른 동시 요청 사이에 클라이언트 작성 시각 순서를 복구하지 않는다. 프로세스가 여러 개거나 재시작하면 각 런타임의 메모리 저장소가 달라 별도 Job 생성·조회 404 가능성이 있다. 운영 토폴로지는 미검증이다.

### 9.2 이전 제안·대화 기록의 잔존 여부

**확인** · 버전이 바뀐 응답은 최종 이력 추가 전에 버려진다. `transfer`와 `savingGoalProposal` 도구는 입력 간 재사용 불가이며 `build_chat_response`도 최종 버전의 실행 기록만 고른다. 이전에 실행한 도구의 기록은 현재 실행 안에서 남을 수 있다. `interruptedCalls`로 과거 호출과 출력이 다음 Planner에 전달될 수 있고, 계획 변경 이력에 단계 요약도 보존된다. 이는 승인 가능한 결과를 공개하는 동작과 구분해야 한다. [`app/tools/finance.py:304-306`](../../app/tools/finance.py#L304-L306), [`app/tools/fintris_chat.py:95-102`](../../app/tools/fintris_chat.py#L95-L102), [`app/modules/agent/planning.py:201-216`](../../app/modules/agent/planning.py#L201-L216) 및 [`app/modules/agent/planning.py:239-265`](../../app/modules/agent/planning.py#L239-L265), [`app/services/coach_chat.py:171-191`](../../app/services/coach_chat.py#L171-L191), [`app/agent/progress.py:81-93`](../../app/agent/progress.py#L81-L93).

**위험 · 재현 미확인**

- 최신 발언이 요청에 있어도 모델이 취소 의도를 잘못 해석하거나 과거 수치로 제안 도구를 **다시** 호출할 수 있다. 이때 새 호출은 최신 버전이다. 현 검증은 버전·금융 조건을 확인하며 모든 자연어 의도의 일치까지 검사하지 않는다. 또한 `_qualify_spending`은 최신 버전 거래 조회만 보므로 재계획에서 과거의 불완전한 조회만 재사용한 경우 범위 경고가 자동 보강되는지도 확인해야 한다. [`app/services/coach_chat.py:147-191`](../../app/services/coach_chat.py#L147-L191), [`app/modules/agent/planning.py:285-304`](../../app/modules/agent/planning.py#L285-L304).
- 이력 추가 뒤 `build_chat_response` 재호출·직렬화·계획 해제에서 예외가 나면 `_run`은 failed가 될 수 있으나 이력 롤백은 보이지 않는다. 정상 제출이 이 경로를 유발한 사례는 찾지 못했다. 응답 폐기 경쟁과는 별개인 예외 처리 문제다. 향후 실패 주입으로 검증하고 필요하면 응답 준비가 성공한 뒤 이력을 반영한다. [`app/agent/chat_manager.py:143-156`](../../app/agent/chat_manager.py#L143-L156), [`app/services/handlers.py:33-52`](../../app/services/handlers.py#L33-L52) 및 [`app/services/handlers.py:80-84`](../../app/services/handlers.py#L80-L84).
- 이미 완료된 Job A의 제안이 생성된 다음 취소 요청이 Job B로 들어오면 A는 그대로다. AI의 동일 Job 내 버전 필터는 Spring에 이미 저장된 카드의 만료·철회를 수행하지 않는다. [`D/coach/service/CoachProposalService.java:52-110`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/service/CoachProposalService.java#L52-L110) `propose/accept/reject`.

### 9.3 실패·취소·한도에 걸린 후속 입력

기본 설정은 [`app/core/settings.py:29-57`](../../app/core/settings.py#L29-L57)이다. 운영 환경변수로 달라질 수 있다.

| 조건 | 처리 및 영향 |
|---|---|
| 접수 전 거절 | Job당 256개 또는 합계 32,000자를 넘으면 429 `CHAT_INPUT_LIMIT`. 사용자 한도 16개·큐 128개·저장 2,048개 등도 신규 접수를 제한한다. 거절된 입력은 접수 순번에 포함되지 않는다. [`app/core/jobs/manager.py:104-151`](../../app/core/jobs/manager.py#L104-L151) |
| Job·질문 시간 | Job 기본 120초에 큐 대기 포함. 후속 채팅마다 갱신하지 않는다. 답변 대기 중에는 별도 300초를 쓰고 재개 큐 진입 시 기존 잔여 시간으로 복귀한다. 만료 시 `JOB_TIMEOUT/USER_ANSWER_TIMEOUT`으로 실패한다. [`app/core/jobs/manager.py:154-208`](../../app/core/jobs/manager.py#L154-L208) |
| 모델 시간·크기 | 기본 요청당 45초, 전송 봉투 256 KiB 제한. 여러 도구의 자료를 합친 재계획 요청도 제한 대상이다. 구버전 호출의 일반 예외는 입력 변경 시 재시도 가능하며 최신 호출 실패는 오류로 끝날 수 있다. 취소·만료 후 늦은 워커 답은 결과를 덮지 않는다. [`app/core/model_requests/manager.py:68-89`](../../app/core/model_requests/manager.py#L68-L89) 및 [`app/core/model_requests/manager.py:138-187`](../../app/core/model_requests/manager.py#L138-L187) |
| 실행 한도 | 기본 계획 최대 6단계, Job에서 Planner 포함 모델 12회·도구 12회 공유, `SimpleAgent` 단계별 루프 기본 6회. 폐기한 호출도 소비하며 재계획·질문 재개 때 복구하지 않는다. 마지막 호출 중 후속 접수 → 이전 출력 폐기 → 다음 호출 예산 부족이면 `failed/STEP_LIMIT`, 결과 없음. 계획 길이 초과는 스키마 검증 단계에서도 거절된다. [`app/modules/agent/simple_agent.py:16-52`](../../app/modules/agent/simple_agent.py#L16-L52) 및 [`app/modules/agent/simple_agent.py:106-152`](../../app/modules/agent/simple_agent.py#L106-L152), [`app/modules/agent/planning.py:233-266`](../../app/modules/agent/planning.py#L233-L266) |
| 명시 취소·종료 | 대기 Job은 즉시 종료하고 실행 Task는 `stop_reason`을 우선한 뒤 취소한다. `cancelled` 또는 `failed`에 미반영 순번이 남을 수 있다. [`app/core/jobs/manager.py:235-295`](../../app/core/jobs/manager.py#L235-L295) `_released/_finish/_stop/cancel/close` |

**결과** · 접수된 메시지라도 실패·취소 시 새 Job으로 자동 이전되지 않는다. Job의 inbox·멱등 키는 기본 종료 후 3,600초 보관되며 재시작 시 유지가 보장되지 않는다. 같은 키 재전송은 실패한 기존 Job을 조회할 수 있다. 최신 입력을 재시도할지와 사용자에게 어떤 실패 상태를 표시할지 별도 정책이 필요하다. [`app/core/jobs/store.py:44-58`](../../app/core/jobs/store.py#L44-L58) 및 [`app/core/jobs/store.py:87-95`](../../app/core/jobs/store.py#L87-L95).

### 9.4 Spring 방어 로직과 남은 경쟁 조건

**확인** · `CoachAiClient.poll/isStale/isApplied`는 완료 시 두 순번이 모두 있고 `appliedInputSeq < messageSeq`일 때만 결과를 버린다. 이 경우 빈 응답을 받아 고정 문구로 처리하며 자동 재요청하지 않는다. 순번 하나가 없으면 완료 결과를 허용한다. 질문 대기에서는 `messageSeq`가 있으면 `appliedInputSeq ≥ messageSeq`여야 질문을 반환한다. dev는 옵션을 문구에 붙인다. `CoachAiJob.Snapshot`에는 `acceptedInputSeq`가 없고 `appended`는 접수 DTO에만 있다. [`D/coach/client/CoachAiJob.java:18-34`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/client/CoachAiJob.java#L18-L34), [`D/coach/client/CoachAiClient.java:138-202`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/client/CoachAiClient.java#L138-L202), [`D/coach/service/CoachChatService.java:53-66`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/service/CoachChatService.java#L53-L66).

**위험 · 아래는 정적 분석에서 가능한 순서이며 실제 동시 HTTP 요청으로 재현하지 않았다.**

| 상황과 실행 순서 | 영향 | 권장 방향 |
|---|---|---|
| **중복 결과·카드** · 메시지 A와 B의 Spring 요청이 각각 전송·폴링 → 같은 Job의 순번 1·2를 수신 → 최종 `applied=2` → 두 요청 모두 순번 검사를 통과 → 각각 `propose` 호출 가능 | 동일한 최종 문장 또는 별개의 이동 카드가 중복 생성될 수 있다. 실제 자금 이동은 별도 승인 절차를 거친다. | Job별 폴링 공유 또는 결과 소비 권한을 한 곳에 두고 `jobId` 기반 최종 처리와 제안 저장을 멱등화한다. 앱 노출도 한 번으로 제한한다. |
| **앞 요청이 후속 요청까지 취소** · A 폴링 중 B가 같은 Job에 추가 → A에서 조회 오류·시간 초과·대기 중 인터럽트 → `giveUp`이 해당 Job 전체에 비동기 취소 전송 | B를 처리 중이어도 취소될 수 있다. 반대로 완료가 먼저면 취소가 늦어 A의 고정 문구와 AI 이력이 달라질 수 있다. | 마지막으로 결과를 기다리는 주체가 취소를 결정하도록 합의한다. 개별 HTTP 대기 종료와 공유 Job 취소를 구분한다. |
| **접수증 유실 후 재전송** · AI가 접수한 뒤 POST 응답 전달 실패 → Spring은 키를 보관해 복구하는 경로 없이 빈 결과 처리 → 앱 재전송 시 새 UUID 생성 | 같은 발언이 후속 메시지나 별도 Job으로 중복 접수될 수 있다. | 논리 메시지별 키와 최초 요청을 재시도 동안 유지한다. 두 금융 목록을 바꿔 재전송하면 동일 키에도 409가 날 수 있다. |

근거는 [`D/coach/service/CoachChatService.java:53-82`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/service/CoachChatService.java#L53-L82) `send/propose`, [`D/coach/client/CoachAiClient.java:83-167`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/client/CoachAiClient.java#L83-L167) `chat/poll` 및 [`D/coach/client/CoachAiClient.java:198-235`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/client/CoachAiClient.java#L198-L235) `isStale/giveUp/cancel`, [`D/coach/service/CoachProposalService.java:52-78`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/service/CoachProposalService.java#L52-L78), [`app/core/jobs/manager.py:89-102`](../../app/core/jobs/manager.py#L89-L102) 및 [`app/core/jobs/manager.py:264-289`](../../app/core/jobs/manager.py#L264-L289)이다. [`docs/BACKEND_API.md:56-60`](../../docs/BACKEND_API.md#L56-L60)의 ‘같은 Job에 폴링 하나’ 지침과 실제 Spring 호출 단위가 다르다. **순번 방어를 유지하더라도 중복 소비 방지는 별도로 필요하다.**

<a id="tests"></a>

## 10. 기존 테스트 범위와 부족한 테스트

**실행 확인** · AI 루트에서 `.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --tb=short` 실행 결과 **721개 통과, 1개 건너뜀, 실패 0개**(18.05초)다. 건너뛴 건은 [`tests/memory/test_memory_service.py:270-272`](../../tests/memory/test_memory_service.py#L270-L272)의 POSIX 파일 권한 검사다. `test_chat_admission.py`, `test_chat_followups_api.py`, `test_chat_replanning.py`, `test_agent_live_inputs.py`, `test_finance_chat_api.py`, `test_ask_user.py` 6개 파일의 50건을 추가로 3회 반복해 각 회 50건 모두 통과했다. 전체 통과 개수와 중복되는 검증이다.

API 테스트는 [`tests/conftest.py:26-40`](../../tests/conftest.py#L26-L40)의 `queue_api`에서 FastAPI TestClient와 FakeSQS, 임시 메모리 DB를 쓴다. 실제 워커 추론 품질이나 장애 발생률을 측정한 결과는 아니다.

| 번호 | 확인한 기존 테스트 | 검증 내용 |
|---|---|---|
| T1 | [`tests/test_chat_admission.py:14-61`](../../tests/test_chat_admission.py#L14-L61) `test_concurrent_queued_inputs_keep_order_and_replay_original_receipts`, [`tests/test_job_api.py:24-54`](../../tests/test_job_api.py#L24-L54) 및 [`tests/test_job_api.py:196-218`](../../tests/test_job_api.py#L196-L218) | 첫 입력과 동시 후속 5개를 접수 순으로 모델에 전달, 큐에서 applied=0, 완료 뒤 키 재사용·충돌, 접수증 유실 복구 |
| T2 | [`tests/test_chat_followups_api.py:32-60`](../../tests/test_chat_followups_api.py#L32-L60) `test_inflight_planner_uses_ordered_inputs_and_saves_one_exchange`, [`tests/memory/test_agent_memory_context.py:35-91`](../../tests/memory/test_agent_memory_context.py#L35-L91) | 접수 3/반영 1 → 3/3, 이전 답 폐기, 사용자 발언 전부와 assistant 한 건 저장, 회상 중 입력 갱신 |
| T3 | [`tests/test_chat_replanning.py:32-128`](../../tests/test_chat_replanning.py#L32-L128) `test_step_change_revises_actual_tool_scope_and_preserves_completed_step` 등 | Planner 재호출, 허용 도구 교체, 완료 단계·부분 근거 재사용, 폐기한 호출도 예산 차감 |
| T4 | [`tests/test_chat_admission.py:64-188`](../../tests/test_chat_admission.py#L64-L188) `test_question_races_keep_each_accepted_message_and_one_resume` 등, [`tests/test_ask_user.py:63-127`](../../tests/test_ask_user.py#L63-L127) 및 [`tests/test_ask_user.py:130-268`](../../tests/test_ask_user.py#L130-L268) | 질문 중 일반 채팅·명시 답변·취소·만료 순서, 단일 재개, 한도 초과 시 질문 보존, 남은 시간·슬롯 관리. 일부는 제어용 핸들러로 검증 |
| T5 | [`tests/test_agent_live_inputs.py:25-145`](../../tests/test_agent_live_inputs.py#L25-L145), [`tests/test_chat_followups_api.py:145-175`](../../tests/test_chat_followups_api.py#L145-L175) `test_input_while_web_worker_runs_reuses_result_and_skips_rest_of_batch` | 추론 중 낡은 문장·도구·오류 폐기, 실행된 배치 쌍만 유지, 비동기 웹 호출 중 변경 |
| T6 | [`tests/test_chat_followups_api.py:79-110`](../../tests/test_chat_followups_api.py#L79-L110) `test_new_input_supersedes_prepared_transfer_at_final_inference`, [`tests/test_finance_chat_api.py:74-106`](../../tests/test_finance_chat_api.py#L74-L106) `test_no_stale_proposal` 및 [`tests/test_finance_chat_api.py:155-166`](../../tests/test_finance_chat_api.py#L155-L166) | 5만원 이동 취소·2만원 변경, 6만원 절약 목표의 취소·5만원 변경·최종 생략, 성공한 도구 뒤 Job 취소 시 이력·요약 미저장 |
| T7 | [`tests/test_chat_followups_api.py:113-142`](../../tests/test_chat_followups_api.py#L113-L142) `test_admission_scheduled_from_final_response_starts_next_job` | 동기 최종 처리기 안에서 `call_soon(admit)` 예약. 다음 콜백의 새 Job·순번 1과 앞 이력 전달 확인. 외부 스레드 강제 삽입 검증은 아니다. |
| T8 | [`tests/test_chat_followups_api.py:63-76`](../../tests/test_chat_followups_api.py#L63-L76), [`tests/test_chat_planning_api.py:233-288`](../../tests/test_chat_planning_api.py#L233-L288) 및 [`tests/test_chat_planning_api.py:315-331`](../../tests/test_chat_planning_api.py#L315-L331), [`tests/test_job_api.py:57-85`](../../tests/test_job_api.py#L57-L85), [`tests/test_plans.py:147-185`](../../tests/test_plans.py#L147-L185) | 예산·단계 초과, 오류·취소·기한 후 늦은 응답 폐기, 사용자 실행 순서 해제, 계획과 Job 종료 상태. 마지막 테스트는 대체 서비스 사용 |
| T9 | [`tests/test_finance.py:90-158`](../../tests/test_finance.py#L90-L158) 및 [`tests/test_finance.py:161-243`](../../tests/test_finance.py#L161-L243), [`tests/test_finance_chat_api.py:23-71`](../../tests/test_finance_chat_api.py#L23-L71), [`tests/test_finance_docs.py:37-66`](../../tests/test_finance_docs.py#L37-L66), [`tests/test_coach_room_api.py:25-99`](../../tests/test_coach_room_api.py#L25-L99) | 소비 계산·자료 범위·조회·기존 금액형 제안·문서 예시, 입장 필수 배열·빈 배열·정확히 세 개·중복 거절·미구성 |

**백엔드 테스트는 소스만 확인** · [`T/coach/client/CoachAiClientTest.java:89-205`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/test/java/com/dothis/fintris/coach/client/CoachAiClientTest.java#L89-L205), [`T/coach/client/CoachAiClientTest.java:226-253`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/test/java/com/dothis/fintris/coach/client/CoachAiClientTest.java#L226-L253)은 폴링·취소·순번 미달 완료 거절과 이전 질문 건너뛰기를 검사한다. **196~205행은 순번이 뒤진 완료 응답을 만들어 넣은 모의 테스트**다. AI가 실제 그 응답을 냈다는 증거로 쓸 수 없다. [`T/coach/service/CoachChatServiceTest.java:46-112`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/test/java/com/dothis/fintris/coach/service/CoachChatServiceTest.java#L46-L112)에서 입장·전송·카드·고정 문구를, [`T/saving/service/SavingGoalCalculatorTest.java:14-73`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/test/java/com/dothis/fintris/saving/service/SavingGoalCalculatorTest.java#L14-L73), [`T/saving/service/SavingGoalServiceTest.java:98-190`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/test/java/com/dothis/fintris/saving/service/SavingGoalServiceTest.java#L98-L190), [`T/saving/service/SavingGoalConfirmServiceTest.java:100-202`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/test/java/com/dothis/fintris/saving/service/SavingGoalConfirmServiceTest.java#L100-L202)에서 전월·횟수·0원·확정·주기 검증을 확인했다.

### 향후 추가할 검증 시나리오

아래는 제안 목록이며 이번 조사에서 테스트를 작성하거나 추가하지 않았다.

1. **가장 먼저** 같은 사용자·세션의 두 Spring 요청을 겹쳐 한 Job·두 접수증·한 최종 결과를 만든다. 양쪽 폴링 성공 시 화면 노출과 이동 제안 저장이 한 번인지, 한쪽만 시간 초과·조회 실패할 때 다른 요청이 보존되는지 확인한다.
2. `DIRECT`와 `PLAN` 양쪽에서 워커 Future 완료 직후 Task 재개 전, 최종 검사 전후, 완료 콜백 직전에 메시지 여러 개를 배치한다. 순번·실제 마지막 모델 메시지·결과·이력·행동 버전을 함께 대조한다. 버전 불일치 결과나 이력 추가 후 예외도 주입해 실패 시 기록 여부를 확인한다.
3. 질문 대기·재개 및 최종 추론에서 취소, 모델 시간 초과, Job 만료, 마지막 모델·도구 호출 소진을 후속 입력과 겹친다. `accepted > applied`로 끝날 수 있는 실패 상태와 같은 키 재시도 시 표시할 상태를 검증한다. 다중 인스턴스라면 다른 인스턴스로의 조회·재전송·재시작도 확인한다.
4. 실제 Spring 직렬화 결과와 합의한 AI 스키마를 양방향 비교한다. 옛 목표, 전월 0건과 0원·양수 건수, 0원·0회 목표, 진행률 null·150%, 평균 선내림 오차, 월말·연말·미래 시작, 불완전한 거래, 더치페이·자기이체·취소, 금액·횟수 동시 입력을 포함한다.
5. 횟수형 목표 제안 취소·조건 변경·과거 근거 재사용, 불완전한 조회 경고, 기존 목표 조회 수치의 원문 보존을 확인한다. 입장과 채팅을 같은 사용자·세션·키로 동시에 보내고 대체 문구 확정 후 늦은 결과가 덮지 않는지도 검증한다.

<a id="room"></a>

## 11. 방 입장 API 연동 규격

**현재 앱 경로** · Spring `GET /coach/room`의 `CoachRoomController.enter` → `CoachChatService.enter`가 새 UUID `sessionId`, 미리 정한 인사말 세 개 중 무작위 하나, 고정 `suggestions` 세 개를 반환한다. 이 경로는 AI를 호출하지 않으므로 현재 고정 응답은 지연 후 대체한 결과도 아니다. [`D/coach/controller/CoachRoomController.java:20-33`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/controller/CoachRoomController.java#L20-L33), [`D/coach/service/CoachChatService.java:30-51`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/service/CoachChatService.java#L30-L51), [`D/coach/dto/CoachRoomResponse.java:7-15`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/dto/CoachRoomResponse.java#L7-L15).

**AI 내부 경로** · `POST /internal/ai/coach/room`. 요청과 폴링에 `X-Internal-Token`이 필요하다. 모델 큐가 구성된 경우에만 핸들러가 등록된다. [`app/core/internal_auth.py:12-30`](../../app/core/internal_auth.py#L12-L30), [`app/api/v1/jobs.py:16-42`](../../app/api/v1/jobs.py#L16-L42), [`app/services/handlers.py:55-63`](../../app/services/handlers.py#L55-L63).

| 단계 | 연동 방법 |
|---|---|
| 요청 | `userId` 양의 정수, `sessionId` 공백이 아닌 문자열, `blocks`와 `waitingFunds` 배열 **모두 필수**, 빈 배열은 허용한다. 항목은 3.1절의 블록·나눌 돈 필드와 같다. 채팅의 배열 128개 제한은 room DTO에 없다. 선택 `requestId` 또는 `Idempotency-Key` 1~128자. [`app/schemas/coach_room.py:15-64`](../../app/schemas/coach_room.py#L15-L64) `CoachRoomRequest` |
| 접수 | HTTP 202와 `jobId, status, statusUrl, pollAfterSeconds=1`. `Location`과 `Retry-After: 1`도 제공한다. 채팅 전용 순번과 `appended`는 없다. [`app/schemas/jobs.py:41-51`](../../app/schemas/jobs.py#L41-L51) `Accepted` |
| 폴링 | `GET /internal/ai/jobs/{jobId}?userId=…&sessionId=…`. 인코딩된 `statusUrl`을 그대로 사용한다. 소유 범위 불일치·만료는 404다. `queued/running`이면 계속 조회하고 `completed`에서 `result`를 읽는다. `failed/cancelled`이면 결과를 사용하지 않는다. [`app/api/v1/jobs.py:77-102`](../../app/api/v1/jobs.py#L77-L102) `lookup/job/cancel` |
| 생성 | `CoachRoomService._context/generate`가 블록 이름·유형·잔액·용량·목표액·상태·라벨, 나눌 돈 라벨·금액만 보낸다. ID·나눌 돈 설명·대화 이력·도구 없이 `llm.chat`에 JSON Schema로 한 번 요청한다. temperature 0.4, max_tokens 512다. [`app/services/coach_room.py:38-81`](../../app/services/coach_room.py#L38-L81) |
| 결과 | `result.greeting`은 비공백 문자열, `result.suggestions`는 공백 제거 후 서로 다른 비공백 문자열 정확히 3개다. 추가 키는 거절한다. 인사 20자·버튼 16자 이내, 한국어 반말과 짧은 요청형은 프롬프트 목표다. 길이·언어를 강제하는 검증은 없다. [`app/services/coach_room.py:10-35`](../../app/services/coach_room.py#L10-L35), [`app/schemas/coach_room.py:67-80`](../../app/schemas/coach_room.py#L67-L80) `CoachRoomResponse` |

빈 스냅샷으로 호출하는 예시다. 아래 결과 문구는 형식을 설명하기 위한 예다.

```json
{"userId":42,"sessionId":"room-42","requestId":"enter-42","blocks":[],"waitingFunds":[]}
```

완료된 Job의 `result` 부분만 발췌하면 다음 형태다.

```json
{"greeting":"오늘도 반가워!","suggestions":["할 수 있는 일 알려줘","예산 관리 팁 알려줘","블록 쓰는 법 알려줘"]}
```

**채팅과의 관계** · `coach.room`은 별도 유형이므로 같은 사용자·세션·키여도 채팅 inbox에 추가되지 않는다. 채팅 직렬화, 재계획, 대화 기록, 메모리 요약을 거치지 않는다. 버튼을 눌렀을 때만 해당 문구를 일반 채팅으로 제출하면 된다. 다만 실행 슬롯·큐·사용자 한도·모델 처리 용량은 공유해 간접적인 지연·거절은 가능하다. [`app/services/handlers.py:55-84`](../../app/services/handlers.py#L55-L84), [`app/core/jobs/manager.py:89-151`](../../app/core/jobs/manager.py#L89-L151), [`app/core/runtime.py:47-65`](../../app/core/runtime.py#L47-L65).

**향후 연결 시 권장** · 입장용 대기 상한을 따로 합의한다. 세션 ID는 Spring에서 한 번만 발급해 유지하고, 시간 초과·빈 결과·오류 시 이미 준비한 문구를 한 번만 확정한다. 늦은 응답으로 화면을 덮거나 채팅 기록에 추가하지 않는다. 취소가 필요하면 해당 room Job의 경로에만 `/cancel`을 붙이고 쿼리를 유지한다. 현재 Spring의 `CoachAiClient`는 채팅 경로·`result.text` 전용이다. 그 안의 폴링 간격 1~5초, 새 조회 시작 한도 40초, 연결 3초·읽기 10초는 입장용으로 구현된 기준이 아니다. 마지막 통신이 끝날 때까지는 40초를 넘을 수도 있다. [`D/coach/client/CoachAiClient.java:28-38`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/client/CoachAiClient.java#L28-L38), [`D/coach/client/CoachAiClient.java:108-146`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/client/CoachAiClient.java#L108-L146), [`D/coach/client/CoachAiClient.java:170-177`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/client/CoachAiClient.java#L170-L177) 및 [`D/coach/client/CoachAiClient.java:204-235`](https://github.com/KAU-DoThis/Back_end/blob/374eb2dd9004772c05be932fccf7e142b3de9a45/src/main/java/com/dothis/fintris/coach/client/CoachAiClient.java#L204-L235).

<a id="questions"></a>

## 12. 백엔드 담당자에게 추가로 확인해야 할 사항

다음 항목은 모두 **미확정**이다. 앞쪽 세 가지가 절약 목표의 실제 채팅 연동을 결정한다.

1. **최초 요청**에 거래·범위·카테고리·진행 목표·후보 중 무엇을 언제부터 보낼 수 있는가? 목표는 `SavingGoalResponse` 중첩 형식과 공유한 평면 예시 중 어느 쪽인가? 평면형이라면 `savingGoalId, categoryId, code, status, linkedBlock, suggestionId, confirmedSaving, waitingFundId`는 어떻게 식별하는가?
2. **신규 제안**에 사용할 카테고리별 전월 금액·건수와 집계 시점, 전체 진행 목표 포함 여부를 스냅샷에서 제공할 수 있는가? 기존 수치 재계산 금지 범위에 신규 미리보기도 포함되는가? 전월 자료가 없거나 미래 월의 기준이 미완성인 경우는 어떻게 처리할 것인가?
3. **응답과 승인**에서 `savingGoalProposal`을 채택할 것인가? 금액형·횟수형 중 하나만 입력받을지, 횟수형 결과에 환산 금액도 내려줄지, 감축량·비율 요청의 반올림 규칙을 누가 결정할지 합의가 필요하다. 사용자 확인, 편집, 중복 방지, 최신값 변경 시 재확인 후 `POST /saving-goals`를 호출하는 주체는 누구인가?
4. **조회 수치**에서 `daysLeft`는 오늘 포함인지, 기준 시간대와 시작 전·종료 후·확정 전 표시 규칙은 무엇인가? 0원·0회, 과거 미기록 횟수, 100% 초과, 과거 3개월 기준 목표 이관과 구별 방법은 무엇인가?
5. **후보**의 최종 상태와 병합 일정, 이번 달/전월 동기간 범위, `baseCount` 자료형, `excluded`·재포함·`GOAL_SET` 처리와 후보 ID 소유권·카테고리 검증 범위는 무엇인가? 후보의 예상 절약액과 신규 목표 계산액이 다를 때 어떻게 안내할 것인가?
6. **채팅**에서 동시 메시지별 HTTP 요청, 동일 Job의 폴링·카드 저장·취소 권한, 키 재사용 기준은 무엇인가? 순번 누락 시 허용 정책과 `/answer` 또는 일반 채팅 중 어떤 질문 응답 방식을 사용할 것인가? 운영의 AI 인스턴스 수와 라우팅, 실제 제한 시간, 의심 사례의 비식별 Job ID·순번·상태 전이 기록도 확인할 필요가 있다.
7. **방 입장**은 고정 문구를 유지할지 AI를 연결할지, 연결 시 대기 상한과 취소·늦은 응답 무시 정책을 어떻게 둘지 결정해야 한다.

<a id="order"></a>

## 13. 향후 수정 대상 파일 및 권장 작업 순서

아래는 조사 결과에 따른 제안이다. 소스·테스트·기존 문서는 그대로 두었다.

| 순서 | 담당과 파일 | 완료 판단 기준 |
|---|---|---|
| 1. 전송 계약 합의 | Spring `coach/client/CoachAiRequest.java`, `CoachAiResponse.java`, `coach/service/CoachChatService.java`와 AI `app/schemas/finance.py`, `app/schemas/coach_chat.py` | 기존 조회·신규 제안·후보·승인을 분리해 두 서버의 예시와 null·식별자·완전성 규칙이 일치한다. |
| 2. 채팅 동시 처리 확인 | Spring `coach/client/CoachAiClient.java`, `CoachAiJob.java`, `coach/service/CoachChatService.java`, `CoachProposalService.java`. AI `app/core/jobs/manager.py`, `app/agent/chat_manager.py`, `app/modules/agent/planning.py`, `simple_agent.py`는 회귀 확인 대상이다. | 10절의 동시 폴링·공유 취소·제안 중복 시나리오를 먼저 검증한다. AI의 완료 순번 방어와 무대기 처리 방식을 유지한다. 이 작업은 절약 계약 협의와 병행 가능하다. |
| 3. 목표 조회·자료 공급 | Spring `saving/dto/SavingGoalResponse.java`, `saving/service/SavingGoalService.java`와 채팅 요청 구성부. AI `app/schemas/finance.py`, `app/tools/finance.py`, `app/tools/web.py` | 전월 기준·건수·진행률 원형 보존, 누락 시 미제공 처리, 과거 목표 구분, 최초 스냅샷 불변성 검증을 통과한다. |
| 4. 신규 목표 미리보기·승인 | AI `app/modules/analysis/spending.py`, `app/tools/finance.py`, `app/services/coach_chat.py`, `app/schemas/finance.py`, `app/schemas/coach_chat.py`. Spring `coach` 응답·카드 처리와 `saving/dto/SavingGoalCreateRequest.java`, `saving/service/SavingGoalCalculator.java`를 대조한다. | 두 목표 유형에서 같은 계산 예시와 거절 조건을 만족한다. 일반 소비 분석·반복 탐지는 유지한다. 승인 전 저장과 구버전 제안 노출을 막는다. |
| 5. 후보·입장 연동 결정 | 후보 명세 확정 후 `SavingSuggestion*`와 AI 후보 DTO·도구를 연결한다. 입장 연동을 선택한 경우에만 Spring `CoachRoomController.java`, `CoachChatService.java`, 클라이언트와 AI `app/schemas/coach_room.py`, `app/services/coach_room.py`를 대조한다. | 후보와 목표 수치를 혼용하지 않고 입장 지연이 채팅 응답·기록을 덮지 않는다. |
| 6. 검증과 인수인계 | 10절의 AI·백엔드 테스트, 6.1절의 연동 문서·예시 | 각 변경과 함께 회귀 검증을 추가하고 양쪽 실제 직렬화 예시를 맞춘다. 마지막에 문서 예시 실행과 통합 검증 결과를 남긴다. |

**결정 요약** · 우선 Spring의 실제 채팅 전송·반환 계약과 같은 Job의 중복 소비를 정리한다. 기존 목표 수치를 보존하면서 신규 제안만 합의된 기준으로 계산하고, 후보는 별도 명세로 다룬다. 현재 증거로는 AI의 정상 완료에 대기 시간을 넣거나 금융 도구에 역호출 API를 추가할 필요가 확인되지 않았다.
