"""Same-machine cold process and warm HTTP measurements; never uses a personal DB."""
import argparse
import json
import os
import platform
import re
import subprocess
import sys
from contextlib import contextmanager
from math import ceil
from pathlib import Path
from statistics import median, mean
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.request import Request, urlopen

from scripts.run_stage7_release import MANIFEST_SHA, SNAPSHOT_ID

def fetch(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    with urlopen(Request(url, data=data, headers={"Content-Type": "application/json"}), timeout=10) as response:
        return json.load(response)

def stats(values):
    values = sorted(values)
    return dict(n=len(values), mean_ms=mean(values), median_ms=median(values),
                p90_ms=values[ceil(.90*len(values))-1] if len(values)>=10 else None,
                p95_ms=values[ceil(.95*len(values))-1] if len(values)>=20 else None)

@contextmanager
def process(repo, db, snapshot):
    env = {k:v for k,v in os.environ.items() if not k.startswith("RECO_")}
    env.update(RECO_DB_PATH=str(db), HF_HUB_OFFLINE="1")
    if snapshot:
        env.update(RECO_SNAPSHOT_PATH=str(snapshot), RECO_SNAPSHOT_MANIFEST_SHA256=MANIFEST_SHA)
    log = db.with_suffix(".log")
    with log.open("wb") as out:
        started = monotonic()
        p = subprocess.Popen([sys.executable,"-m","uvicorn","src.api.main:app","--host","127.0.0.1","--port","0"],cwd=repo,env=env,stdout=out,stderr=subprocess.STDOUT)
        try:
            while p.poll() is None and monotonic()-started<60:
                address = re.search(r"Uvicorn running on (http://127\.0\.0\.1:[0-9]+)",log.read_text())
                if address:
                    base=address.group(1)
                    catalog=fetch(base+"/api/catalog")
                    elapsed=(monotonic()-started)*1000
                    if snapshot:
                        assert catalog["synthetic"] is False and catalog["snapshot_id"]==SNAPSHOT_ID
                    else:
                        assert catalog["synthetic"] is True
                    yield base, elapsed
                    return
                sleep(.01)
            raise RuntimeError(log.read_text())
        finally:
            if p.poll() is None:
                p.terminate()
                try:p.wait(timeout=5)
                except subprocess.TimeoutExpired:p.kill();p.wait()

def measure(repo, snapshot, n, runs):
    cold=[]; warm=[]; first=[]
    with TemporaryDirectory() as tmp:
        for i in range(runs):
            with process(repo,Path(tmp)/f"{i}.sqlite3",snapshot) as (base,elapsed):
                cold.append(elapsed)
                profile=fetch(base+"/api/profiles",{})["profile_id"]
                endpoint=base+"/api/profiles/"+profile
                session=fetch(endpoint+"/carousel-session",{})["session_id"]
                url=endpoint+"/carousels?session_id="+session
                t=monotonic(); layout=fetch(url);first.append((monotonic()-t)*1000)
                assert layout["carousels"]
                for _ in range(n):
                    t=monotonic(); layout=fetch(url);warm.append((monotonic()-t)*1000)
                    assert layout["carousels"]
    return dict(commit=subprocess.check_output(["git","rev-parse","HEAD"],cwd=repo,text=True).strip(),
                process_start_to_catalog=stats(cold),first_browse_http=stats(first),warm_browse_http=stats(warm))

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--synthetic",action="store_true")
    mode.add_argument("--snapshot",type=Path)
    parser.add_argument("--baseline-repo",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--calls",type=int,default=30)
    parser.add_argument("--runs",type=int,default=3)
    args=parser.parse_args()
    if args.calls<1 or args.runs<1:parser.error("positive sample sizes required")
    snapshot=args.snapshot.resolve() if args.snapshot else None
    root=Path(__file__).resolve().parents[1]
    if snapshot:
        subprocess.run([sys.executable,"-m","scripts.run_stage7_release","--snapshot",str(snapshot),"--verify-only"],cwd=root,check=True)
    report=dict(synthetic=args.synthetic,snapshot_id=SNAPSHOT_ID if snapshot else None,
                platform=platform.platform(),machine=platform.machine(),cpu_count=os.cpu_count(),python=platform.python_version(),
                method="fresh process and DB per run; OS cache uncontrolled; sequential local HTTP including JSON parse; no browser, network games, or human traffic",
                baseline=measure(args.baseline_repo.resolve(),snapshot,args.calls,args.runs),
                candidate=measure(root,snapshot,args.calls,args.runs))
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,indent=2))
    print(json.dumps(report,indent=2))
if __name__=="__main__":main()
