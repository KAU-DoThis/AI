"""Evaluation copy only. Record the native return values. Never change arguments or results."""
import time, os, json, dataclasses, threading
from pathlib import Path
from functools import wraps
from app.main import app
from app.modules.agent.tools import ToolExecutor
from app.modules.memory.general.retrieval.hybrid import HybridRetriever
from app.modules.memory.general.repository.sqlalchemy import Repository
from app.modules.memory.general.service import GeneralMemoryService
from app.modules.memory import coordinator
from app.agent import chat_manager

lock=threading.Lock()
file=Path(os.environ['GM_TRACE'])
def record(stage, **fields):
    row=json.dumps(dict(stage=stage,at=time.time(),**fields),ensure_ascii=False,default=str)
    with lock,file.open('a',encoding='utf8') as f:
        f.write(row+'\n')
def rows(state):
    return dict(uid=state.user_id,version=state.version,index=list(state.embeddings),records=[dataclasses.asdict(r) for r in state.records.values()])
def tap(obj, name, capture):
    fn=getattr(obj,name)
    @wraps(fn)
    def around(*args,**kwargs):
        res=fn(*args,**kwargs)
        record(name,**capture(res,*args,**kwargs))
        return res
    setattr(obj,name,around)
tap(HybridRetriever,"search",lambda res,h,s,q:dict(uid=s.user_id,query=q.model_dump(),ids=[i.id for i in res]))
tap(coordinator,"_project",lambda res,s,*args:dict(**rows(s),context=res))
tap(ToolExecutor,"planner_memory",lambda res,t,v,a:dict(version=v,validated=res[0],rejected=res[1]))
tap(ToolExecutor,"memory_candidates",lambda res,t,v:dict(version=v,validated=res[0],rejected=res[1]))
tap(Repository,"commit",lambda res,r,b,a,*args,**kw:dict(success=res,**rows(a)))
tap(chat_manager,"_guard_reply",lambda res,e,outcome,texts,**kw:dict(outcome=dataclasses.asdict(outcome),raw=e.result.message,final=res.result.message))
