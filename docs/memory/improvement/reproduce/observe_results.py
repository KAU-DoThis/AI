"""Read-only comparison of frozen evaluator runs. Does not import the AI server."""
from __future__ import annotations
import bisect, collections, contextlib, csv, hashlib, json, sqlite3, time, sys, math
from collections import Counter,defaultdict
from pathlib import Path
from statistics import mean,median
from evaluation.infra import ROOT, TARGET, read, lines, write, dump
from evaluation.json_output import strict_object
from evaluation.grade import grade, norm, UPDATES
from evaluation.data import dataset
from evaluation.stats import quality,dist
from run_suite import OLD,EV,verify
D=TARGET.parent/'fintris-memory-diagnostics'
OUT=ROOT/'analysis'
DATA=OUT/'data'
DATA.mkdir(exist_ok=True,parents=True)
def csvout(path,rows):
    if not rows:return
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
        w.writeheader()
        for r in rows:
            w.writerow({k:dump(v) if isinstance(v,(dict,list,tuple)) else v for k,v in r.items()})
def jlines(path,rows):
    with path.open('w',encoding='utf8') as f:
        for row in rows:f.write(dump(row)+'\n')
def op(req):
    return hashlib.sha256(json.dumps(["coach.chat",req['sessionId'],req['requestId']],ensure_ascii=False).encode()).hexdigest()
def dbstate(p):
    path=p/'evaluation.sqlite3'
    if not path.exists():return [],set(),set(),[]
    # Result folders are closed before this is called. Never create a journal or upgrade schema.
    with contextlib.closing(sqlite3.connect(path.absolute().as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        db.row_factory=sqlite3.Row
        assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
        owners={k:int(v) for k,v in db.execute('SELECT user_key,user_id FROM memory_user_state')}
        records=[dict(r,owner=owners[r['user_key']]) for r in db.execute('SELECT * FROM memory_records')]
        commits={(owners[k],s) for k,s in db.execute('SELECT user_key,operation_id FROM memory_operations')}
        index={(owners[k],s) for k,s in db.execute('SELECT user_key,id FROM memory_embeddings')}
        versions=[dict(r) for r in db.execute('SELECT encoder,version,dimension,count(*) AS n FROM memory_embeddings GROUP BY encoder,version,dimension')]
    return records,commits,index,versions
def wire(w):
    for m in reversed(w.get('payload',{}).get('messages',[])):
        if m['role']!='user':continue
        try:c=json.loads(m['content'])
        except (TypeError,ValueError):continue
        if isinstance(c,dict) and 'context' in c:return c['context'].get('memory',{})
    return {}
def parsed(w):
    try:return strict_object(w.get('raw'))
    except (ValueError,TypeError,RecursionError):return None
def planner_calls(key,ps,old):
    first=[]
    decoded=[]
    for w in ps:
        obj=parsed(w)
        decoded.append(obj)
        prompt=w.get('payload',{}).get('messages',[{}])[0].get('content','')
        retry=not old and '출력 형식 오류로 한 번 다시 판단해.' in prompt
        if retry:
            assert first and not first[-1]['retry'] and not first[-1]['initial']
            record=first[-1]
            assert record['wid']!=w['request_id']
            record.update(retry=True,final=obj is not None,second=w['request_id'],retry_error=w.get('error'))
        else:
            first.append(dict(run=key,event=w['event'],wid=w['request_id'],initial=obj is not None,final=obj is not None,
                       retry=False,error=w.get('error'),done=w.get('done'),schema=w.get('schema_valid')))
    return first,decoded
def truth_data(k,e,t,ops,items,ctx,searches,is_old,visible):
    support=t['evidenceMessageIds']
    docs=[v for v in items.values() if v['kind']!='topic' and v['source_id'] in {s for evt in support for s in ops[evt]}]
    why=('negative' if not t['expectedFacts'] else 'current_finance' if t['category']=='finance_update' else
         'ambiguous_location' if k.startswith('smoke') and t['expectedFacts']==['세종'] else None)
    # Original diagnostic matching is literal, including the selected source operation.
    aliases=[[d['id'] for d in docs if any(norm(a) in norm(d['content']) for a in choices)] for choices in t['acceptable']]
    ids=list(dict.fromkeys(opt[0] for opt in aliases if opt))
    stored=bool(not why and all(aliases) and ids)
    first=searches[0] if searches else []
    last=searches[-1] if searches else []
    non=[i for i in ids if items[i]['kind']!='profile']
    prof=[i for i in ids if i not in non]
    def contains(i):
        doc=items[i]
        if i in prof:return doc['content'] in visible.get('userProfile',{}).values()
        rows=[r for entries in visible.values() if isinstance(entries,list) for r in entries]
        if is_old:return any(r['id']==i and r.get('content') for r in rows)
        expected=next((r for entries in ctx.values() if isinstance(entries,list) for r in entries if r.get('id')==i),None)
        return bool(expected and any(r.get('content') and r['content']==expected.get('content') and
                              r.get('kind')==doc['kind'] and r.get('status')==doc['status'] and
                              (r.get('target') or r.get('id')==i) for r in rows))
    profile_ok=all(items[i]['content'] in ctx.get('userProfile',{}).values() for i in prof)
    rank=max((first.index(i)+1 for i in non),default=None) if set(non)<=set(first) else None
    found=stored and profile_ok and set(non)<=set(last)
    supplied=stored and all(contains(i) for i in ids)
    return dict(eligible=not why,exclusion=why,stored=stored,recalled=found,context=supplied,ids=ids,
         evidence=support,expected=t['expectedFacts'],kinds=sorted({items[i]['kind'] for i in ids}) if stored else [],
         nonprofile=bool(non),first_rank=rank,fallback=len(searches)>1,first=first,returned=last,
         docs=[{k:d.get(k) for k in ('id','kind','content','status','source_id')} for d in docs])
def source_fault(proposals,version,w):
    refs=set()
    for m in w.get('payload',{}).get('messages',[]):
        if m['role']!='user':continue
        try:d=json.loads(m['content'])
        except (TypeError,ValueError):continue
        if isinstance(d,dict):refs.update(r['sourceId'] for r in d.get('currentJobMessages',[]))
    for a in proposals:
        if not isinstance(a,dict):continue
        if len(a.keys() & {'questionId','sourceId','sourceMessageSeq'})>1:return True
        if 'sourceId' in a and a['sourceId'] not in refs:return True
        if 'sourceMessageSeq' in a and (type(a['sourceMessageSeq'])!=int or not 1<=a['sourceMessageSeq']<=version):return True
        # No human interactions are answered by the frozen runner.
        if 'questionId' in a or (version>1 and not a.keys() & {'sourceMessageSeq','sourceId'}):return True
    return False
def loadrun(p,key,old,legacy,replay):
    cfg=read(p/'config.json')
    rows=lines(p/'responses.jsonl')
    events=dataset(cfg['dataset'])[1]
    if cfg.get('limit'):events=[e for e in events if e['user']<cfg['limit']]
    assert len(rows)==len(events)==read(p/'finished.json')['total']
    idx=defaultdict(list)
    for w in lines(p/'worker.jsonl'):idx[w['event']].append(w)
    db,receipts,index,versions=dbstate(p)
    byuid=defaultdict(list)
    for record in db:byuid[record['owner']].append(record)
    eligible_idx={(r['owner'],r['id']) for r in db if r['kind']!='profile'}
    audits=[] if old else lines(p/'memory.jsonl')
    times=[t['at'] for t in audits]
    assert times==sorted(times)
    ops={r['id']:[op(b) for b in r['requests'] if 'text' in b] for r in rows}
    expected_ops={(b['userId'],op(b)) for r in rows for b in r['requests'] if 'text' in b}
    assert receipts<=expected_ops and all((r['owner'],r['source_id']) in receipts for r in db)
    summary=dict(key=key,run=p.name,record_count=len(db),counts=dict(Counter(r['kind'] for r in db)),profiles=sum(r['kind']=='profile' for r in db),
                 statuses=dict(Counter(r['status'] for r in db)),index=len(eligible_idx & index),needed=len(eligible_idx),
                 extra=len(index-eligible_idx),formats=versions,operations=len(receipts),owners=len(byuid),db_bytes=read(p/'finished.json')['db_bytes'])
    jobs=[];plans=[];traces=[];failed=[]
    for n,(r,e) in enumerate(zip(rows,events)):
        eid=e['id'];t=e['truth'];uid=cfg['base']+e['user']
        assert eid==r['id'] and all(b['userId']==uid for b in r['requests'])
        ws=idx[eid]
        ps=[w for w in ws if w.get('stage')=='planner']
        attempts,decoded=planner_calls(key,ps,old)
        plans.extend(attempts)
        g=grade(e,r,ws)
        g['peer_test']=bool(t and t['peerMarkers'])
        start=r.get('at',float('inf'))
        stop=next((s['at'] for s in rows[n+1:] if 'at' in s),float('inf'))
        a=audits[bisect.bisect_left(times,start):bisect.bisect_left(times,stop)]
        assert all(rec.get('uid',uid)==uid for rec in a)
        project=next((rec for rec in reversed(a) if rec['stage']=='_project'),{})
        calls=[rec for rec in a if rec['stage']=='search' and rec['at']<=project.get('at',0)]
        if len(calls)>1:
            calls=calls[-2:] if calls[-1]['query']['query'] is None else calls[-1:]
        searches=[j['ids'] for j in calls]
        items={doc['id']:doc for doc in project.get('records',[])}
        ctx=project.get('context',{}).get('memory',{})
        visible=wire(ps[-1]) if ps else {}
        raw=ws[-1].get('raw') if ws else None
        if ws and ws[-1].get('stage')=='planner':raw=(decoded[-1] or {}).get('text')
        raw_grade=grade(e,dict(text=raw,status='completed',elapsed=0),ws)['score'] if raw and r['status']=='completed' else None
        val=[rec for rec in a if rec['stage']=='planner_memory']
        check=val[-1] if val else {}
        proposed=(decoded[-1] or {}).get('memoryActions',[]) if decoded else []
        actions=proposed if isinstance(proposed,list) else []
        version=len(r['requests'])
        invalid=source_fault(actions,version,ps[-1]) if actions else False
        passed=bool(actions and not check.get('rejected') and len(check.get('validated',[]))==len(actions))
        accepted=any((uid,s) in receipts for s in ops[eid])
        if old:
            before=legacy[key,eid]
            assert g['score']==before['grade']
            if before['text'] and cfg['enabled']:
                a0=replay[key,eid]
                items=a0['loaded'];ctx=visible=a0['diagnostics']['context'].get('memory',{})
                searches=[v['returned'] for v in a0['diagnostics']['calls']]
                assert accepted==before['receipt'], (key,eid)
            actions=before['actions'];passed=before['validated'];invalid=before['rejected']
        truth=truth_data(key,e,t,ops,items,ctx,searches,old,visible) if t and e['op']=='chat' and cfg['enabled'] else {}
        guarded=next((rec for rec in reversed(a) if rec['stage']=='_guard_reply'),{})
        commits=[rec for rec in a if rec['stage']=='commit' and rec['success']]
        if not old and cfg['enabled']:
            assert accepted==bool(commits), (key,eid,accepted,len(commits))
            if guarded:assert guarded['final']==r['text']
        changed=(commits[-1]['records'] if commits else []) if not old else before['rows']
        types=sorted({x['kind'] for x in changed if x['kind']!='topic' and x['source_id'] in ops[eid]})
        declared=bool(e['changes'] and not t and cfg['enabled'])
        phase=('off' if not cfg['enabled'] else 'commit' if accepted else 'syntax' if decoded and decoded[-1] is None else 'no_action' if not actions else 'source' if invalid else 'schema' if not passed else 'policy_or_manager')
        rec=dict(run=key,event=eid,scenario=e['case'],uid=uid,session=e['session'],op=e['op'],prior=e['prior'],text=e['text'],follow=e['follow'],
                 status=r['status'],error=(r.get('snapshot',{}).get('error') or {}).get('code'),reply=r['text'],category=g['category'],score=g['score'],reason=g['reason'],
                 exact=g['score']=='exact',positive=bool(g['required']),question=bool(t),changes=e['changes'],declared=declared,actions=actions,
                 validated=passed,source_failure=invalid,receipt=accepted,phase=phase,written_types=types,
                 input_version=version,calls=len(ws),tokens_in=sum(w.get('input_tokens') or 0 for w in ws),tokens_out=sum(w.get('output_tokens') or 0 for w in ws),
                 elapsed=r.get('elapsed'),elapsed_llm=sum(w.get('elapsed',0) for w in ws),raw_reply=raw,raw_score=raw_grade,
                 after_guard=guarded.get('final'),retry=any(x['retry'] for x in attempts),tools=[name for w in ws for name in w.get('tools',[])],
                 syntax=attempts[-1]['final'] if attempts else None,peer_test=g['peer_test'],leaks=g['peer'],**truth)
        jobs.append(rec)
        if not old:
            trace=dict(run=key,event=eid,scenario=e['case'],repeat=e['repeat'],uid=uid,session=e['session'],job=r['receipts'][0].get('jobId') if r.get('receipts') else None,
                       input=e['text'],follow=e['follow'],attempts=attempts,planner=[dict(id=w['request_id'],original=w.get('raw'),syntax=obj is not None,schema=w.get('schema_valid'),error=w.get('error'),finish=w.get('done'),actions=(obj or {}).get('memoryActions',[])) for w,obj in zip(ps,decoded)],
                       validation=check,source=('none' if not actions else 'invalid' if invalid else 'valid' if passed else 'not_validated'),
                       accepted=accepted,operations=ops[eid],db_before=list(items.values()),commit=commits,
                       search=[rec for rec in a if rec['stage']=='search'],planner_context=visible,tools=rec['tools'],guard=guarded,
                       original=raw,final=r['text'],status=r['status'],grade=g,metrics=truth)
            if key.startswith('stability-'):trace.update(final_db=byuid[uid])
            traces.append(trace)
            if any(not q['initial'] for q in attempts) or r['status']=='failed':failed.append(trace)
    if not old:
        jlines(OUT/(key+'.jsonl'),traces)
        if key.startswith('stability-'):jlines(DATA/(key+'.jsonl'),traces)
        if failed:jlines(DATA/(key+'-errors.jsonl'),failed)
    return jobs,plans,summary

def ratio(sub,fn):
    y=sum(bool(fn(x)) for x in sub)
    return [y,len(sub)]
def met(rows,plans,db):
    questions=[x for x in rows if x['question']]
    on=[x for x in questions if 'eligible' in x]
    chat=[x for x in questions if x['op']=='chat']
    decl=[x for x in rows if x['declared']]
    acts=[x for x in decl if x['actions']]
    val=[x for x in acts if x['validated']]
    eligible=[x for x in on if x['eligible']]
    stored=[x for x in eligible if x['stored']]
    recall=[x for x in stored if x['recalled']]
    context=[x for x in stored if x['context']]
    direct=[x for x in rows if x['op']=='chat' and x['raw_score'] is not None]
    retry=[x for x in plans if x['retry']]
    d=dict()
    def add(name,xs,by='exact'):
        d[name]=ratio(xs,by if callable(by) else lambda i:i[by])
    def q(name,cats):add(name,[x for x in questions if x['category'] in cats])
    add('json_initial',plans,'initial');add('json_retry',plans,'retry');add('json_recovered',retry,'final')
    add('json_final',plans,'final')
    add('candidate',decl,'actions');add('invalid_source',acts,'source_failure');add('validated',acts,'validated')
    add('saved',val,'receipt');add('overall',decl,'receipt')
    add('all_questions',questions);add('chat_questions',chat);add('on_questions',on);add('positive',[x for x in questions if x['positive']])
    add('on_positive',[x for x in on if x['positive']])
    add('sample_positive',[x for x in on if x['run'].startswith('standard-') and x['positive']])
    add('full_positive',[x for x in on if x['run'].startswith('full-') and x['positive']])
    q('update',UPDATES)
    for cat in ['past','current','schedule','ended','cancel','resolved','unknown','profile','nickname','hobby','plan','delete']:
        q(cat,{cat})
    q('abstain',{'unknown','hypothetical'})
    add('unsupported',questions,lambda i:i['reason']=='HALLUCINATED_MEMORY')
    add('leak',[i for i in questions if i['peer_test']],'leaks')
    add('failed',rows,lambda i:i['status']=='failed')
    add('uncompleted',rows,lambda i:i['status']!='completed')
    add('stored',eligible,'stored');add('recall',stored,'recalled');add('context',recall,'context');add('given_context',context)
    add('preserved',direct,lambda i:i['raw_reply']==i['reply'])
    add('lost_after',[i for i in direct if i['question'] and i['raw_score'] in ('exact','partial')],lambda i:i['score']=='wrong')
    add('no_evidence_writes',[i for i in on if not i['positive']],'receipt')
    add('question_writes',on,'receipt')
    docs=[i for i in stored if i['nonprofile']]
    add('nonprofile',docs,'recalled')
    for k in [1,3,5,10]:
        add('recall'+str(k),docs,lambda i:i['first_rank'] and i['first_rank']<=k)
    for kind in ['profile','fact','plan']:
        attempts=[i for i in acts if any(isinstance(a,dict) and a.get('kind','fact')==kind and a.get('action') not in ('noop','delete') for a in i['actions'])]
        add(kind+'_write',attempts,'receipt')
        add(kind+'_present',[i for i in stored if kind in i['kinds']],'recalled')
        add(kind+'_exact',[i for i in stored if kind in i['kinds']])
    d['index']=[sum(e['index'] for e in db),sum(e['needed'] for e in db)]
    return dict(rates=d,jobs=len(rows),calls=sum(x['calls'] for x in rows),latency=dist(x['elapsed'] for x in rows),
                llm=dist(x['elapsed_llm'] for x in rows),calls_per_job=mean(x['calls'] for x in rows),
                tokens={a:sum(x[a] for x in rows) for a in ('tokens_in','tokens_out')},
                statuses=dict(Counter(x['status'] for x in rows)),write_reasons=dict(Counter(x['phase'] for x in decl)),
                grades=dict(Counter(x['score'] for x in questions)),failures=dict(Counter(x['reason'] for x in questions if not x['exact'])),
                context_from_projection=sum(x['context'] and not x['recalled'] for x in stored),
                cases={case:ratio([x for x in questions if x['scenario']==case],lambda x:x['exact']) for case in sorted(set(x['scenario'] for x in questions))},
                stages_by_category={c:ratio([x for x in questions if x['category']==c],lambda x:x['exact']) for c in sorted(set(x['category'] for x in questions))},
                stages_by_reason=dict(Counter('unavailable' if not i['stored'] else 'retrieval' if not i['context'] and not i['recalled'] else 'context' if not i['context'] else 'answer' if not i['exact'] else 'exact' for i in eligible)))
def build():
    verify()
    legacy={(e['run'],e['event']):e for e in lines(D/'records/events.jsonl')}
    replay={(e['run'],e['event']):e for e in lines(D/'records/replay.jsonl')}
    history={}
    for name in read(OLD/'manifest.json')['runs']:
        p=EV/'results'/name;c=read(p/'config.json')
        history[c['dataset'].split('_')[0]+'-'+c['experiment']]=p
    new={e['key']:ROOT/'results'/e['run'] for e in lines(ROOT/'verified-runs.jsonl')}
    results={};grids={}
    for k,paths in [('before',history),('after',new)]:
        rows=[];attempts=[];db=[]
        for key,p in paths.items():
            batch,plans,dbrow=loadrun(p,key,k=='before',legacy,replay)
            rows.extend(batch);attempts.extend(plans);db.append(dbrow)
            results[k+'_'+key]=met(batch,plans,[dbrow])
        grids[k]={(j['run'],j['event']):j for j in rows}
        csvout(DATA/(k+'-jobs.csv'),rows)
        csvout(DATA/(k+'-planner.csv'),attempts)
        csvout(DATA/(k+'-db.csv'),db)
        jlines(OUT/(k+'.jsonl'),rows)
        for group,keys in {'paired':set(history),'common':set(history)&set(new),'on':{x for x in history if x[-1]!='G'},
            'full':{'full-'+g for g in 'GHI'},'full_on':{'full-'+g for g in 'HI'},'all':set(paths),
            'standard_on':{'standard-H','standard-I'},'stability':{'stability-'+g for g in 'GHI'}}.items():
            if not keys or not keys<=paths.keys():continue
            results[k+'_'+group]=met([j for j in rows if j['run'] in keys],[a for a in attempts if a['run'] in keys],[r for r in db if r['key'] in keys])
    b=results['before_paired']['rates']
    for name,expected in {'json_initial':[909,947],'candidate':[250,296],'invalid_source':[99,250],'validated':[151,250],
        'saved':[141,151],'overall':[141,296],'recall':[68,92],'context':[68,68],'given_context':[67,68],
        'sample_positive':[14,76],'index':[210,210],'nonprofile':[32,56]}.items():
        assert b[name]==expected,(name,b[name],expected)
    found=[]
    for key,prev in grids['before'].items():
        if key not in grids['after']:continue
        now=grids['after'][key]
        assert prev['text']==now['text'] and prev['follow']==now['follow']
        if prev['declared'] and prev['source_failure']:
            found.append(dict(run=key[0],event=key[1],text=prev['text'],past_actions=prev['actions'],**{n:now[n] for n in ('actions','validated','phase','source_failure','receipt','status')}))
    if set(history)<=set(new):assert len(found)==99
    csvout(DATA/'source-99.csv',found)
    results['matched_sources']=dict(n=len(found),causes=dict(Counter(i['phase'] for i in found)),validated=sum(i['validated'] for i in found),actions=sum(bool(i['actions']) for i in found))
    write(DATA/'metrics.json',results)
    print('before',b['overall'],b['recall'],b['given_context'])
    print('after',list(new),results['matched_sources'])
    print(results['after_common']['rates'])
if __name__=='__main__':build()

