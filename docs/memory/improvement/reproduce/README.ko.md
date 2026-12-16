# 기존 평가의 재현 범위

이번 인계에서는 신규 대규모 성능 실험을 실행하지 않는다. 이 디렉터리는 버그 수정 단계의 평가 절차와 차이를 보존한다. 최종 이중 기억 서버는 별도의 핵심 대화 시험만 진행했다.

- 원본 프로젝트 fintris-memory-eval과 fintris-memory-diagnostics는 서버 형제 폴더에 있다. 평가용 build/gm-eval 복사본에 원래 configs, datasets, evaluation을 두고 evaluation.patch를 적용했다. 원본 데이터와 정답·grade·runner 파일은 변경하지 않았다.
- observer.py는 복사본에서만 호출 결과를 기록한다. run_suite.py가 합성 대상과 독립된 SQLite 파일을 준비한다. observe_results.py는 종료한 결과를 읽기 전용으로 집계한다. preservation.py는 해당 시점의 서버와 원본 해시가 필요하므로 지금의 서버에서 이전 실행으로 덮어쓰면 안 된다.
- make_report.py는 이전 진단, 중간 결과와 json-notes.md, 사전 집계 CSV를 읽는다. 보고서에 필요한 집계와 당시 식별자는 [manifest](../data/manifest.json)에 보존했다. 실행 소스 해시가 현재 개발본과 다르다. 동일한 환경에서 재현하려면 당시 build/gm-baseline과 build/gm-eval/results의 실행 기록도 보존한다.
- structured.patch는 fintris_worker용 선택적 패치다. 적용 대상 체크아웃의 루트에서 git apply --check로 먼저 검사하고 별도 테스트 후 배포한다. 체크아웃 자체에는 적용하지 않았다. 평가 어댑터 패치와 함께 적용 가능성만 확인했다. 운영 서버와 Worker가 모두 문법 오류를 구분할 때만 제한적 재생성이 발생한다.
- 최종 서버에서 유휴 사건을 실제 추출해 D8을 연동한 결과는 [별도 기록](../../../deployment/verification/CORE.ko.md)에서 확인한다.
