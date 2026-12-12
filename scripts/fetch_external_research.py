"""Download selected external research files; no automatic bulk download.
License review is required for each source. Raw files stay gitignored.
"""
import argparse, hashlib, json, os, shutil, subprocess
from pathlib import Path
from urllib.request import urlopen, Request
from urllib.parse import urlsplit

REGISTRY=Path(__file__).resolve().parents[1]/"data/fixtures/acquisition/external_sources.json"
def digest(path):
    h=hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""): h.update(chunk)
    return h.hexdigest()
def download(url,dest,max_bytes):
    if urlsplit(url).scheme!="https": raise ValueError("HTTPS required")
    if dest.exists():
        if dest.stat().st_size>max_bytes: raise ValueError("existing file exceeds budget")
        return
    temp=dest.with_suffix(dest.suffix+".part")
    try:
        with urlopen(Request(url,headers={"User-Agent":"ResearchDatasetAcquisition/1.0"}),timeout=45) as r:
            if urlsplit(r.geturl()).scheme!="https": raise ValueError("insecure redirect")
            n=r.headers.get("Content-Length")
            if n and int(n)>max_bytes: raise ValueError("remote file exceeds budget")
            count=0
            with temp.open("wb") as f:
                for chunk in iter(lambda:r.read(1024*1024),b""):
                    count+=len(chunk)
                    if count>max_bytes: raise ValueError("download exceeds budget")
                    f.write(chunk)
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)
def main():
    sources=json.loads(REGISTRY.read_text())
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source",choices=sorted(sources))
    p.add_argument("--list",action="store_true")
    p.add_argument("--license-reviewed",action="store_true")
    p.add_argument("--license-note",help="Non-secret local record of reviewed terms/attribution")
    p.add_argument("--out",type=Path,default=Path("data/raw/external"))
    p.add_argument("--max-mib",type=int,default=256)
    p.add_argument("--file",help="Exact Kaggle file from datasets files listing, or HF path")
    p.add_argument("--revision",help="Pinned HF revision SHA")
    p.add_argument("--local-file",type=Path,help="File obtained manually from verified landing page")
    a=p.parse_args()
    if a.list:
        print(json.dumps(sources,indent=2,ensure_ascii=False));return 0
    if not a.source or not a.license_reviewed or not a.license_note or a.max_mib<=0: p.error("source, license review/note and byte budget required")
    if not a.out.resolve().is_relative_to((Path.cwd()/"data/raw").resolve()): p.error("output must be inside gitignored data/raw")
    s=sources[a.source]; d=a.out/a.source;d.mkdir(parents=True,exist_ok=True)
    budget=a.max_mib*1024*1024
    if a.local_file:
        src=a.local_file
        if not src.is_file() or src.stat().st_size>budget: raise ValueError("manual file missing or over budget")
        dest=d/src.name
        if src.resolve()!=dest.resolve():
            if dest.exists() and digest(dest)!=digest(src): raise ValueError("destination exists with different checksum")
            if not dest.exists(): shutil.copyfile(src,dest)
    elif s["method"]=="https":
        dest=d/s["file"];download(s["url"],dest,budget)
    elif s["method"]=="hf":
        if not a.revision or not a.file: p.error("choose exact HF file and pinned revision")
        import re
        if not re.fullmatch(r"[a-f0-9]{40}",a.revision) or a.file!=s["file"]: p.error("only selected registered file and full revision SHA supported")
        dest=d/Path(a.file).name
        download("https://huggingface.co/datasets/"+s["repo_id"]+"/resolve/"+a.revision+"/"+a.file,dest,budget)
    elif s["method"]=="kaggle":
        # Kaggle's own client manages credentials and license acceptance. It cannot
        # guarantee our byte budget during transfer, so manual selected download
        # is deliberately required; never fetch the entire archive automatically.
        print("Inspect: kaggle datasets files -d "+s["slug"])
        print("Download only the selected small file using the official client, then rerun --local-file. Check advertised size and license first.")
        return 2
    else:
        print("Open verified landing page, select permitted file, then rerun --local-file: "+s["landing"]);return 2
    manifest={"source":a.source,"landing":s["landing"],"license_record":a.license_note,
              "file":dest.name,"bytes":dest.stat().st_size,"sha256":digest(dest),"revision":a.revision,"purpose":s["purpose"]}
    (d/(dest.name+".manifest.json")).write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps(manifest,ensure_ascii=False));return 0
if __name__=="__main__": raise SystemExit(main())
