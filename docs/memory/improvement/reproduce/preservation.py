
"""Check tracked inputs without writing to evaluation or diagnostics directories."""
from pathlib import Path
import hashlib,json,subprocess,sys
from evaluation.infra import ROOT, TARGET, lines, read, write, source_state
from run_suite import EV, verify
D=TARGET.parent/'fintris-memory-diagnostics'
OUT=ROOT/'analysis/data'
def digest(p):
    with p.open('rb') as f:return hashlib.file_digest(f,"sha256").hexdigest()
def collect():
    verify()
    b=read(D/'archive/before.json')
    mismatches=[p for p,h in b['evaluation'].items() if not (EV/p).exists() or digest(EV/p)!=h]
    assert not mismatches,mismatches
    frozen=b['server']
    changes=[p for p,h in frozen['files'].items() if not (TARGET/p).is_file() or digest(TARGET/p)!=h]
    now=source_state()
    assert now['commit']==frozen['commit']
    newpaths=[p for p in now['files'] if p not in frozen['files'] and not p.startswith('docs/memory/improvement/')]
    runs=lines(ROOT/'verified-runs.jsonl')
    envs=[read(ROOT/'results'/r['run']/'environment.json') for r in runs]
    assert len({e['target']['sha256'] for e in envs})==1
    assert len({e['model']['digest'] for e in envs})==1
    selected=envs[0]['target']
    for field in selected['files']:
        if field.startswith(('app/','tests/')):assert now['files'][field]==selected['files'][field],field
    evidence=[]
    for r,e in zip(runs,envs):
        path=ROOT/'results'/r['run'];cfg=read(path/'config.json')
        assert not cfg['idle_memory'] and cfg['model']=='gemma4:26b'
        assert cfg['enabled']==(r['key'][-1]!='G')
        evidence.append(dict(**r,source=e['target']['sha256'],model=e['model']['digest'],dataset=cfg['dataset'],
                idle_memory=cfg['idle_memory'],limit=cfg['limit'],encoder=cfg['encoder'],namespace=cfg['namespace'],
                checksums={f:digest(path/f) for f in ['responses.jsonl','worker.jsonl','memory.jsonl','evaluation.sqlite3',
                                'judgments.jsonl','config.json','environment.json','dataset_manifest.json'] if (path/f).is_file()}))
    assert len({r['namespace'] for r in evidence})==len(evidence)
    write(OUT/'manifest.json',dict(commit=frozen['commit'],prior_status_entries=len(frozen['status']),
          initial_files=len(frozen['files']),changed=changes,added=newpaths,verified_original_files=len(b['evaluation']),
          mismatches=mismatches,model=envs[0]['model'],ollama=envs[0]['ollama'],gpu=envs[0]['gpu'],embedding_revision=envs[0]['revision'],
          dataset_checksums={p.relative_to(ROOT).as_posix():digest(p) for p in (ROOT/'datasets').glob('*/*')},
          scripts={p:digest(ROOT/p) for p in ['evaluation/grade.py','evaluation/runner.py','evaluation/infra.py','evaluation/json_output.py','observer.py','run_suite.py']},runs=evidence))
    print('preserved',len(b['evaluation']),'changed',len(changes),'new',newpaths,'source',selected['sha256'],'runs',len(runs))
if __name__=='__main__':collect()

