r"""Silesia only. Full process timings and complete restoration checks.
Run as: python tests/bench_silesia_gpu.py "<Silesia corpus dir>" --base "<baseline zfuse-core.exe>" --output my_run.json
"""
import hashlib
import json
import os
import re
import statistics
import subprocess
import tempfile
import time
import argparse
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent
def sha(path):
    with path.open('rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()
def snapshot(root):
    return {f.relative_to(root).as_posix():[f.stat().st_size,sha(f)] if f.is_file() else None
            for f in sorted(root.rglob('*'))}
def check(ok,msg):
    if not ok: raise RuntimeError(str(msg))
def invoke(exe,args):
    cmd=[str(exe),*map(str,args),'--json']
    env={k:v for k,v in os.environ.items() if not k.startswith(('ZDEV','ZFUSE_','LIGHTPRESS_','ZBWT'))}
    start=time.perf_counter()
    r=subprocess.run(cmd,env=env,capture_output=True,stdin=subprocess.DEVNULL,timeout=1200)
    sec=time.perf_counter()-start
    check(r.returncode==0,(r.returncode,r.stderr[-800:],r.stdout[-400:]))
    event=json.loads(r.stdout.splitlines()[-1])
    check(event.get('event')=='finish' and event.get('status')=='ok',event)
    return event,sec,r.stderr.decode('utf8','replace').strip()
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("corpus",type=Path)
    p.add_argument("--base",type=Path,default=None,help="baseline zfuse-core.exe path (SHA-256 in reports/Silesia.json program_sha256.desktop)")
    p.add_argument("--new",type=Path,default=ROOT/'build/zfuse-core.exe')
    p.add_argument("--rounds",type=int,default=3)
    p.add_argument("--threads",type=int,default=24)
    p.add_argument("--output",required=True,type=Path)
    p.add_argument("--levels",nargs='+',default=[3,4,5],type=int,choices=range(1,6))
    p.add_argument("--work",type=Path,default=None)
    a=p.parse_args()
    if a.base is None:
        p.error("请用 --base 指定基线对照引擎路径（哈希见 reports/Silesia.json 的 program_sha256.desktop）")
    src=a.corpus.resolve(strict=True)
    out=a.output.resolve()
    work=(a.work or Path(tempfile.gettempdir())).resolve()
    check(1<=a.threads<=24 and a.rounds>0 and len(set(a.levels))==len(a.levels),'invalid settings')
    check(not out.exists() and not out.is_relative_to(src) and not work.is_relative_to(src),'use new output paths outside Silesia')
    expected=json.loads((ROOT/'reports/silesia-sha256.json').read_text(encoding='utf-8'))
    n=sum(t[0] for t in expected.values())
    check(n==211938580 and len(expected)==12 and snapshot(src)==expected,'Silesia corpus mismatch')
    base=a.base.resolve(strict=True); new=a.new.resolve(strict=True)
    modes={'desktop':(base,'--gpu-required'),'gpu':(new,'--gpu-required'),'cpu':(new,'--cpu-pipeline')}
    manifest={'input_bytes':n,'manifest':expected,'rounds':a.rounds,'threads':a.threads,
              'program_sha256':{'desktop':sha(base),'dc2':sha(new)},'trials':[],'summary':{}}
    work.mkdir(parents=True,exist_ok=True)
    out.parent.mkdir(parents=True,exist_ok=True)
    for r in range(a.rounds):
        levels=a.levels[r%len(a.levels):]+a.levels[:r%len(a.levels)]
        for lv in levels:
            names=list(modes)
            offset=(r+lv)%3
            for mode in names[offset:]+names[:offset]:
                exe,flag=modes[mode]
                with tempfile.TemporaryDirectory(dir=work,prefix='silesia-') as d:
                    pak=Path(d)/'complete.zpg'; restored=Path(d)/'restored'
                    event,t,accel=invoke(exe,['c',src,pak,a.threads,lv,flag])
                    size=pak.stat().st_size
                    check(event['files']==12 and event['bytes_in']==n and event['bytes_out']==size,'wrong byte counts')
                    calls=sum(event.get(k,0) for k in ('gpu_tiles','gpu_links','gpu_delta'))
                    check(event['gpu_fallback']==0 and bool(calls)==(mode!='cpu'),'incorrect device use')
                    if mode!='cpu':check('ACCEL device=' in accel and 'device=CPU ' not in accel,accel)
                    decoded,td,_=invoke(exe,['d',pak,restored,a.threads])
                    check(decoded['restored_bytes']==n and snapshot(restored)==expected,'SHA-256 or file name mismatch')
                    record={'round':r+1,'level':lv,'mode':mode,'bytes':size,'ratio':n/size,'compress_s':t,
                            'extract_s':td,'MiB_s':n/t/(1<<20),'archive_sha256':sha(pak),'sha256_ok':True,
                            'engine':event,'device_log':'\n'.join(ln for ln in accel.splitlines() if not ln.startswith('ACCEL device='))}
                    manifest['trials'].append(record)
                    print(f"R{r+1} L{lv} {mode:<8} {size:,} B {n/size:.5f}x {t:.4f} s  extract {td:.4f} s  SHA256 OK",flush=True)
    for level in a.levels:
        s=manifest['summary'][str(level)]={}
        for mode in modes:
            rows=[row for row in manifest['trials'] if row['level']==level and row['mode']==mode]
            check(len(rows)==a.rounds and len(set(row['archive_sha256'] for row in rows))==1,'unstable archive')
            s[mode]={k:statistics.median(row[k] for row in rows) for k in ('bytes','ratio','compress_s','extract_s','MiB_s')}
        b=s['desktop']; g=s['gpu']; cpu=s['cpu']
        s.update(speedup=b['compress_s']/g['compress_s'],ratio_gain=b['bytes']/g['bytes'],
                 reduction=1-g['bytes']/b['bytes'],relative_to_cpu=cpu['compress_s']/g['compress_s'])
        print(f"L{level} old/new {s['speedup']:.3f}x  smaller {s['reduction']:.2%}  CPU/new {s['relative_to_cpu']:.3f}x")
    check(sha(new)==manifest['program_sha256']['dc2'] and sha(base)==manifest['program_sha256']['desktop'],'engine changed during test')
    with out.open('x',encoding='utf-8') as f:json.dump(manifest,f,ensure_ascii=False,indent=2)
if __name__=='__main__':main()
