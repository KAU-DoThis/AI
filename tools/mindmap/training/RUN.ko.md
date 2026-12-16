# 순차 기억 회수 실행 안내

프로젝트 상위 폴더 `mindmap`에서 실행한다. 이 환경에서 구조 검증과 테스트에는 Python 3.10 및 jsonschema 4.26.0을 사용했다. 학습·평가에는 Python 3.12.9, PyTorch 2.13.0+cu132, Transformers 4.57.3, NumPy 2.4.6을 사용했다. 아래 PowerShell 예제의 `$modelPython`을 해당 패키지가 설치된 인터프리터로 지정한다.

```powershell
$modelPython = 'H:/shs/projects/tts/.venv/Scripts/python.exe'
$dataset = 'mindmap_fintris/data/fintris-recall-ko-v2'
$artifacts = 'mindmap_fintris/training/artifacts/fintris-recall-ko-v2'
python -B -X utf8 -m mindmap_fintris.validate $dataset
python -B -X utf8 -m unittest discover -s mindmap_fintris -q
& $modelPython -B -X utf8 -m mindmap_fintris.training.demo $dataset --device cpu
& $modelPython -B -X utf8 -m mindmap_fintris.training.demo $dataset --device cpu --model flow
```

시연은 검증에서 고른 체크포인트를 CPU에 올리고 새 사용자의 시점별 기억을 읽는다. 출력에서 READ는 선택 기억·코사인 점수·원래 발화를, STOP은 사유·확률·강제 종료 여부를 보여 준다. 전체 시연과 시험 결과는 [한국어 학습·평가 보고서](REPORT.ko.md)에 있다.

## 저장된 모델로 한 질문 검색하기

아래 예제는 한국어 두 문장을 가진 새 사용자 한 명의 현재 저장소를 구성한다. 실제 앱에서는 로더처럼 사용자와 시각을 먼저 검사하고 당시 접근 가능한 기억만 `observable`에 담는다. 원문과 출처는 호출 측 보관소에서 ID로 다시 찾는다.

```python
from pathlib import Path
from mindmap_fintris.training.encoding import EmbeddingCache
from mindmap_fintris.training.evaluate import adjacency, run_search
from mindmap_fintris.training.policy import load_policy

data = Path("mindmap_fintris/data/fintris-recall-ko-v2")
artifacts = Path("mindmap_fintris/training/artifacts") / data.name
policy = load_policy(artifacts / "selected.pt", device="cpu")
memories = [
    {"memory_id": "tea", "text": "동생과 약속한 찻집은 달맞이 다방이야.", "status": "active"},
    {"memory_id": "bus", "text": "집에 올 때는 정류장 건너에서 버스를 탔어.", "status": "active"},
]
sources = {"tea": "대화 1, 첫째 발화", "bus": "대화 2, 셋째 발화"}
observable = {"query": "동생이랑 어느 찻집에서 만나기로 했지?", "recent_turns": [],
              "available_memory_ids": [row["memory_id"] for row in memories], "memories": memories}
cache = EmbeddingCache(artifacts / "example_embeddings.sqlite", device="cpu")
bank = cache.encode(observable)
cache.close()
degree = policy.metadata["inference_graph_degree"]
edges = adjacency(bank, degree) if degree else None
picks, stop_reason, forced, repeats, trace = run_search(policy, bank, None, edges, keep_steps=True)
for step in trace:
    print(step["action"], step["picked"], sources.get(step["picked"]), step["ranking_head"], step["reason"])
```

캐시는 리비전·표현 설정·텍스트에 연결된다. 새 경험을 추가하면 새 텍스트를 인코딩한다. 이미 있던 기억의 정정·취소 상태도 후보 표현에 반영한다. 인코더 파일은 기존 저장소의 `mindmap_mvp/pretrained_control/snapshot_hashes.json`과 검증한다. 오프라인 기본 경로는 사용자 홈의 `.cache/huggingface/hub/models--Qwen--Qwen3-Embedding-0.6B/snapshots/97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3`이다. 별도 위치를 사용할 때는 `EmbeddingCache(..., snapshot=경로)`로 지정한다.

## 학습·평가 재현

새 결과 디렉터리를 지정하면 제공한 체크포인트를 보존하면서 재현할 수 있다. v1 smoke를 재현할 때는 v1 데이터 경로와 별도 출력 경로를 지정하고 `train` 명령에 `--smoke`를 추가한다. CPU 학습·평가는 `--device cpu`를 사용한다.

```powershell
$experiment = 'mindmap_fintris/training/artifacts/reproduction-v2'
& $modelPython -B -X utf8 -m mindmap_fintris.training.train --data $dataset --output $experiment --device cuda --seeds 11 23 37
& $modelPython -B -X utf8 -m mindmap_fintris.training.evaluate $dataset --artifacts $experiment --split validation --device cpu
& $modelPython -B -X utf8 -m mindmap_fintris.training.export_selected $dataset --artifacts $experiment
& $modelPython -B -X utf8 -m mindmap_fintris.training.evaluate $dataset --artifacts $experiment --split test --device cpu
& $modelPython -B -X utf8 -m mindmap_fintris.training.benchmark --data $dataset --artifacts $experiment --devices cpu cuda
& $modelPython -B -X utf8 -m mindmap_fintris.training.demo $dataset --artifacts $experiment --device cpu
```

학습 및 비교 범위는 [모델 설정](config.json)과 [평가 규약](protocol.json)에 있다. 훈련은 train/validation만 사용하며, 시험 평가는 검증 선택 기록 및 그 안의 데이터·체크포인트 해시를 검사한 뒤 시작한다. 압축한 문항별 시험 trace는 일반 gzip JSONL로 읽을 수 있다. `picked`는 실제 선택, `ranking_head`는 상위 다섯 후보와 코사인 점수, `forced`는 횟수 상한 또는 빈 후보 처리 결과다.
