
"""Replay only recorded test bodies. No queue or model access."""
from pathlib import Path
import sys, json, csv, collections, uuid
AI=Path(__file__).resolve().parents[2]
mode=sys.argv[1]
sys.path.insert(0,str(AI.parent/'fintris_worker' if mode=='before' else AI/'build/gm-worker'))
from ai_worker.inference.llm.chat_format import from_ollama
from ai_worker.exceptions import WorkerError
from ai_worker.schemas.v1 import V1Codec,LLM
from ai_worker.schemas.internal import Failure
from ai_worker.schemas.errors import ErrorCode
codec=V1Codec(LLM,reply_to='loopback')
def test_signal(raw,reason):
    try:return from_ollama(dict(done=True,done_reason=reason,message=dict(content=raw)),[],True).response['finish_reason']
    except WorkerError as exc:
        failure=Failure(str(uuid.uuid4()),'local',ErrorCode(exc.code))
        e=json.loads(codec.encode(failure))['error']
        return e['code']+'/'+e['message']
def second_object(tail):
    # For audit categories only, never use a partial object for inference or persistence.
    if '{' not in tail:return 'not_present'
    try:o,n=json.JSONDecoder().raw_decode(tail[tail.index('{'):])
    except ValueError:return 'incomplete_or_non_json'
    return 'object' if isinstance(o,dict) else 'other'
records=[]
for line in (AI.parent/'fintris-memory-diagnostics/records/json_errors.jsonl').read_text(encoding='utf8').splitlines():
    t=json.loads(line)
    try:json.loads(t['raw'])
    except json.JSONDecodeError as exc:
        assert exc.msg=='Extra data' and exc.pos==t['pos']
    else:raise AssertionError('Historical error accepted')
    out=test_signal(t['raw'],t['done']) if t['done'] else 'unknown'
    records.append(dict(run=t['run'],event=t['event'],worker=t['worker'],reason=t['reason'],position=t['pos'],tail=t['type'],
        another=second_object(t['tail']),fenced='~~~' in t['tail'] or chr(96)*3 in t['tail'],schema=t['schema_ok'],
        head_errors=json.dumps(t['schema_errors'],ensure_ascii=False),finish=t['done'],observed_reason_simulation=out,
        hypothetical_stop=test_signal(t['raw'],'stop'),hypothetical_length=test_signal(t['raw'],'length')))
assert len(records)==38
with (AI/'build/gm-eval/analysis/data'/('worker-'+mode+'.csv')).open('w',newline='',encoding='utf-8-sig') as stream:
    w=csv.DictWriter(stream,fieldnames=records[0])
    w.writeheader(); w.writerows(records)
print(mode,collections.Counter(r['observed_reason_simulation'] for r in records), collections.Counter(r['another'] for r in records))

