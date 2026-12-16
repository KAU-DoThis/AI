"""Run frozen paired inputs first. Keep the original runner, labels, configuration and grader."""
import sys,time,json,contextlib
from statistics import mean
from collections import defaultdict,Counter
from evaluation.infra import ROOT, TARGET, read, lines, write, append, dump
from evaluation.runner import start
from evaluation.data import dataset
from evaluation.grade import grade

EV=TARGET.parent/'fintris-memory-eval'
OLD=EV/'reports'/'report_20261215_193749_b2082347'
DATA={p.name.split('_')[0]:p.name for p in (ROOT/'datasets').iterdir() if p.is_dir()}
ORDER=['stability-H']+[s+'-'+g for s in ['smoke','regression','stability','standard','full'] for g in 'GHI' if (s,g)!=('stability','H')]
def verify():
    for f in [*(ROOT/'configs').glob('*.json'),*(ROOT/'datasets').glob('*/*'),*(ROOT/'evaluation'/p for p in ['data.py','runner.py','stats.py','grade.py','report.py'])]:
        if f.is_file():
            assert (EV/f.relative_to(ROOT)).read_bytes()==f.read_bytes(), f
def score(folder):
    cfg=read(folder/'config.json')
    es=dataset(cfg['dataset'])[1]
    if cfg['limit']:es=[e for e in es if e['user']<cfg['limit']]
    rows=lines(folder/'responses.jsonl')
    ws=defaultdict(list)
    for w in lines(folder/'worker.jsonl'):ws[w['event']].append(w)
    assert [x['id'] for x in rows]==[x['id'] for x in es]
    judgments=[grade(e,r,ws[r['id']]) for e,r in zip(es,rows)]
    if folder.parent==ROOT/'results':
        (folder/'judgments.jsonl').write_text(''.join(dump(j)+'\n' for j in judgments),encoding='utf8')
    return dict(run=folder.name, jobs=len(rows),status=dict(Counter(r['status'] for r in rows)),scores=dict(Counter(j['score'] for j in judgments)),calls=sum(map(len,ws.values())),mean_sec=mean(r['elapsed'] for r in rows if r.get('elapsed')))
def baseline():
    old={}
    for name in read(OLD/'manifest.json')['runs']:
        p=EV/'results'/name
        cfg=read(p/'config.json')
        old[cfg['dataset'].split('_')[0]+'-'+cfg['experiment']]=score(p)
    return old
def suite():
    verify()
    old=baseline()
    out=ROOT/'verified-runs.jsonl'
    done={e['key']:e for e in lines(out)}
    for key in ORDER:
        if key in done:continue
        if key.startswith('full-') and not (ROOT/'paired.json').exists():
            assert all(done[k]['jobs']==old[k]['jobs'] for k in old)
            comparison={k:dict(before=old[k],after=done[k]) for k in old}
            write(ROOT/'paired.json',dict(at=time.time(),paired=comparison))
            print('paired check complete',sum(v['jobs'] for v in old.values()),flush=True)
        s,g=key.split('-')
        data=DATA['standard' if s=='full' else s]
        print('starting',key,time.ctime(),flush=True)
        with (ROOT/'suite.log').open('a',encoding='utf8') as stream, contextlib.redirect_stdout(stream):
            name=start(g,data,limit=2 if s=='standard' else None)
        complete=dict(key=key,at=time.time(),**score(ROOT/'results'/name))
        append(out,complete)
        done[key]=complete
        print(complete,flush=True)
    verify()
    print('finished',sum(r['jobs'] for r in done.values()),time.ctime())
if __name__=='__main__':suite()
