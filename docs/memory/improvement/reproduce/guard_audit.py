
from pathlib import Path
import sys,csv,json
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from app.agent.chat_manager import ChatExecution,_guard_reply
from app.modules.agent.contracts import AgentResult
from app.modules.memory.general.service import Outcome
from evaluation.grade import grade
from evaluation.infra import lines,ROOT,TARGET
D=TARGET.parent/'fintris-memory-diagnostics'
subs=list(csv.DictReader((D/'metrics/postprocessing.csv').open(encoding='utf-8-sig')))
src={(r["run"],r["event"]):r for r in lines(D/'records/replay.jsonl')}
earlier={(r["run"],r["event"]):r for r in lines(D/'records/events.jsonl')}
out=[]
for k in subs:
    if k['question']!='True' or k['original_score'] not in ('exact','partial') or k['http_score']!='wrong':continue
    run=k['run'];eid=k['event']
    e=next(r for r in lines(next((ROOT/'datasets').glob(run.split('-')[0]+'*/events.jsonl'))) if r['id']==eid)
    t=src[run,eid]
    job=earlier[run,eid]
    assert not job['receipt']
    r=AgentResult(k['raw'],[dict(role='assistant',content=k['raw'])])
    x=ChatExecution("local",job['uid'],job['session'],"audit",r)
    fixed=_guard_reply(x,Outcome(False),(e['text'],),history=t['history'],context=t['diagnostics']['context']).result
    assert fixed.messages[-1]['content']==fixed.message
    new=grade(e,dict(text=fixed.message,status='completed',elapsed=0),[])['score']
    out.append(dict(run=run,event=eid,question=e['text'],raw=k['raw'],old=k['http'],new=fixed.message,raw_score=k['original_score'],old_score=k['http_score'],new_score=new))
assert len(out)==5
with (ROOT/'analysis/data/guard-replay.csv').open('w',newline='',encoding='utf-8-sig') as file:
    writer=csv.DictWriter(file,fieldnames=list(out[0]))
    writer.writeheader();writer.writerows(out)
for i in out:print(i['run'],i['raw_score'],i['new_score'],i['new'][:60])

