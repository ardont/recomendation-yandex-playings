"""Bounded deterministic sample of per-game Steam CSV reviews.
No user identifiers; output is auxiliary evidence, never Yandex ground truth.
Review texts may still contain personal information: keep local, inspect before sharing.
"""
import argparse,csv,hashlib,json,re,heapq
from pathlib import Path

def key(text):
    return int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8],"big")
def clean(text):
    text=re.sub(r"https?://\S+|\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b","[redacted]",text)
    text=re.sub(r"\b(?:\d[ -]?){12,19}\b","[redacted]",text)
    return " ".join(text.split())[:1500]
def sentiment(value):
    v=str(value or "").strip().casefold()
    if v in {"true","1","positive","recommended","yes"}: return "positive"
    if v in {"false","0","negative","not recommended","no"}: return "negative"
    return "unknown"
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("input",type=Path)
    p.add_argument("--out",type=Path,default=Path("data/raw/external/steam_review_sample.jsonl"))
    p.add_argument("--review-column",required=True)
    p.add_argument("--rating-column")
    p.add_argument("--language-column")
    p.add_argument("--languages",nargs="*",default=[])
    p.add_argument("--max-games",type=int,default=300)
    p.add_argument("--per-game",type=int,default=20)
    p.add_argument("--max-rows-per-file",type=int,default=50000)
    p.add_argument("--seed",default="stage7")
    a=p.parse_args()
    if min(a.max_games,a.per_game,a.max_rows_per_file)<1: p.error("positive bounds required")
    if a.per_game<3: p.error("per-game >= 3 for polarity strata")
    if not a.out.resolve().is_relative_to((Path.cwd()/"data/raw").resolve()): p.error("output must be in data/raw")
    files=[f for f in a.input.rglob("*.csv") if re.fullmatch(r"\d+(?:_\d+)?",f.stem)]
    files.sort(key=lambda f:(key(a.seed+f.stem),str(f)))
    selected={}
    for f in files:
        gid=f.stem.split("_")[0]; selected.setdefault(gid,f)
        if len(selected)>=a.max_games: break
    a.out.parent.mkdir(parents=True,exist_ok=True); count=0; report={"selected_games":len(selected),"eligible_rows":0,"errors":[]}
    temp=a.out.with_suffix(".tmp")
    with temp.open("w",encoding="utf-8") as out:
        for gid,f in selected.items():
            groups={x:[] for x in ("positive","negative","unknown")}
            try:
                with f.open(encoding="utf-8-sig",errors="replace",newline="") as src:
                    rd=csv.DictReader(src)
                    if a.review_column not in (rd.fieldnames or []): raise ValueError("review column missing")
                    for col in (a.rating_column,a.language_column):
                        if col and col not in rd.fieldnames: raise ValueError("configured column missing")
                    seen=set()
                    for i,row in enumerate(rd):
                        if i>=a.max_rows_per_file: break
                        lang=((row.get(a.language_column) or "") if a.language_column else "").casefold()
                        if a.languages and lang not in a.languages: continue
                        text=clean(row.get(a.review_column) or "")
                        if len(text)<20: continue
                        sig=key(text.casefold())
                        if sig in seen: continue
                        seen.add(sig); report["eligible_rows"]+=1
                        label=sentiment(row.get(a.rating_column)) if a.rating_column else "unknown"
                        item=(-key(a.seed+str(sig)),sig,text,lang,label)
                        h=groups[label]
                        if len(h)<a.per_game: heapq.heappush(h,item)
                        elif item>h[0]: heapq.heapreplace(h,item)
            except (OSError,ValueError,csv.Error) as e:
                report["errors"].append({"game_id":gid,"error":type(e).__name__});continue
            # Reserve slots per observed polarity, then refill from remaining entries.
            ranked={k:sorted(v,reverse=True) for k,v in groups.items() if v}
            chosen=[]
            while ranked and len(chosen)<a.per_game:
                for k in sorted(list(ranked)):
                    if len(chosen)>=a.per_game: break
                    chosen.append(ranked[k].pop(0))
                    if not ranked[k]: del ranked[k]
            for _,sig,text,lang,label in chosen:
                out.write(json.dumps({"item_id":"steam:"+gid,"source":"mendeley-steam-2020-24",
                    "review_ref":format(sig,"016x"),"text":text,"language":lang or None,
                    "overall_sentiment":label,"weak_label":True},ensure_ascii=False)+"\n");count+=1
    temp.replace(a.out);report["sampled_reviews"]=count
    a.out.with_suffix(".report.json").write_text(json.dumps(report,indent=2,ensure_ascii=False))
    print(json.dumps({k:v for k,v in report.items() if k!="errors"},ensure_ascii=False))
    return 0 if count else 2
if __name__=="__main__": raise SystemExit(main())
