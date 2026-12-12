"""Conservative public HTML collector. JSON-LD only; extend with verified fixtures.
No private APIs, cookies, bypass or fabricated fields. Raw HTML stays outside git.
"""
import argparse
import datetime as dt
import hashlib
import json
import re
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.request import Request, urlopen, HTTPRedirectHandler, build_opener
from urllib.error import HTTPError

ROOT = "https://yandex.ru/games/"
HOSTS = {"yandex.ru", "www.yandex.ru"}
APP = re.compile(r"^/games/app/(?:[^/]+-)?([0-9]+)/?$")
CATEGORIES = ("puzzles", "race", "strategy", "simulator", "casual", "arcade", "adventure", "economic")
GENRES = {"головоломки":"puzzles","головоломка":"puzzles","puzzle":"puzzles","puzzles":"puzzles",
          "гонки":"race","racing":"race","race":"race","стратегии":"strategy","strategy":"strategy",
          "симуляторы":"simulator","simulation":"simulator","simulator":"simulator",
          "казуальные":"casual","casual":"casual","аркады":"arcade","arcade":"arcade",
          "приключения":"adventure","adventure":"adventure","экономические":"economic",
          "economic":"economic","action":"action","экшен":"action","role-playing":"role",
          "ролевые":"role","role":"role","midcore":"midcore"}

def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()

def public_url(url):
    p = urlsplit(url)
    if p.scheme != "https" or p.hostname not in HOSTS or p.username or p.password or p.port not in (None,443) or not p.path.startswith("/games/"):
        raise ValueError("not a supported public Yandex Games URL")
    return urlunsplit(("https", p.hostname, p.path, "", ""))

def game_id(url):
    m = APP.fullmatch(urlsplit(url).path)
    return m.group(1) if m else None

class RestrictedRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, public_url(newurl))

class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self.ld, self.meta = [], [], {}
        self.buf = None
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and a.get("href"): self.links.append(a["href"])
        if tag == "meta" and a.get("content"):
            self.meta[a.get("property", a.get("name", ""))] = a["content"]
        if tag == "script" and a.get("type","").lower() == "application/ld+json": self.buf = []
    def handle_data(self, data):
        if self.buf is not None: self.buf.append(data)
    def handle_endtag(self, tag):
        if tag == "script" and self.buf is not None:
            try: self.ld.append(json.loads("".join(self.buf)))
            except (ValueError, TypeError): pass
            self.buf = None

def walk(x):
    if isinstance(x, dict):
        yield x
        for v in x.values(): yield from walk(v)
    elif isinstance(x, list):
        for v in x: yield from walk(v)

def strings(v):
    if isinstance(v,str): return [v]
    if isinstance(v,list): return [s for s in v if isinstance(s,str)]
    return []

def clean(v):
    if not isinstance(v,str): return ""
    class Text(HTMLParser):
        def __init__(self): super().__init__(); self.parts=[]
        def handle_data(self,d): self.parts.append(d)
    p=Text(); p.feed(v); return " ".join(" ".join(p.parts).split())

def parse_card(html,url,collected_at,observed_genres=()):
    page=Page(); page.feed(html)
    candidates=[]
    for root in page.ld:
        for obj in walk(root):
            kinds=strings(obj.get("@type"))
            if any(k.rsplit("/",1)[-1] in ("VideoGame","Game") for k in kinds):
                candidates.append(obj)
    # Avoid accepting a generic listing, or a recommendation about another app.
    gid=game_id(url)
    if not gid: return None
    def matches(obj):
        for u in strings(obj.get("url")) + strings(obj.get("@id")):
            if game_id(urljoin(url,u)) == gid: return True
        return False
    matches_list=[x for x in candidates if matches(x)]
    if not matches_list and len(candidates)!=1: return None
    o=matches_list[0] if matches_list else candidates[0]
    for u in strings(o.get("url")) + strings(o.get("@id")):
        other=game_id(urljoin(url,u))
        if other and other!=gid: return None
    title,description=clean(o.get("name")),clean(o.get("description"))
    genre_raw=strings(o.get("genre"))
    mapped=list(dict.fromkeys(GENRES[x.strip().casefold()] for x in genre_raw if x.strip().casefold() in GENRES))
    genres=mapped or list(dict.fromkeys(observed_genres))
    if not title or not description or not genres: return None
    images=strings(o.get("image"))
    image=images[0] if images and urlsplit(images[0]).scheme=="https" else None
    row={"game_id":gid,"title":title,"description":description,"genres":genres,
         "launch_url":url,"image_url":image,"how_to_play":None,"source_tags":[],
         "source_url":url,"collected_at":collected_at,"synthetic":False}
    ev={"game_id":gid,"source_url":url,"collected_at":collected_at,
        "genre_basis":"card_jsonld" if mapped else "observed_listing",
        "raw_genres":genre_raw,"release_date":o.get("datePublished") if isinstance(o.get("datePublished"),str) else None,
        "notes":"JSON-LD metadata, not gameplay verification; how-to and tags not extracted by baseline."}
    return row,ev

def listing_links(html,url):
    p=Page(); p.feed(html)
    out={}
    for link in p.links:
        try: absolute=public_url(urljoin(url,link))
        except ValueError: continue
        gid=game_id(absolute)
        if gid: out.setdefault(gid,absolute)
    return out

class Collector:
    def __init__(self,cache,delay,timeout):
        self.cache=cache; self.cache.mkdir(parents=True,exist_ok=True)
        self.delay=delay; self.timeout=timeout; self.opener=build_opener(RestrictedRedirect()); self.last=0.
    def get(self,url):
        url=public_url(url); key=hashlib.sha256(url.encode()).hexdigest()
        body,meta=self.cache/(key+".html"),self.cache/(key+".json")
        if body.exists() and meta.exists():
            m=json.loads(meta.read_text()); raw=body.read_bytes()
            if hashlib.sha256(raw).hexdigest()==m["sha256"]: return raw.decode("utf-8","replace"),m
        time.sleep(max(0,self.delay-(time.monotonic()-self.last)))
        try:
            with self.opener.open(Request(url,headers={"User-Agent":"HackathonCatalogResearch/1.0","Accept":"text/html","Accept-Language":"ru"}),timeout=self.timeout) as r:
                final=public_url(r.geturl())
                if "text/html" not in r.headers.get("Content-Type","").lower(): raise ValueError("not HTML")
                raw=r.read(8*1024*1024+1)
                if len(raw)>8*1024*1024: raise ValueError("HTML exceeds 8 MiB")
        finally: self.last=time.monotonic()
        m={"url":url,"final_url":final,"collected_at":now(),"sha256":hashlib.sha256(raw).hexdigest()}
        body.write_bytes(raw); meta.write_text(json.dumps(m),encoding="utf-8")
        return raw.decode("utf-8","replace"),m

def write_json(path,value):
    tmp=path.with_suffix(path.suffix+".tmp")
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    tmp.replace(path)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--permission-ref",required=True,help="Non-secret permission reference; store actual proof separately")
    p.add_argument("--limit",type=int,default=30)
    p.add_argument("--out",type=Path,default=Path("data/raw/live_yandex"))
    p.add_argument("--seeds",type=Path,default=Path("data/fixtures/acquisition/yandex_seed_urls.tsv"))
    p.add_argument("--categories",nargs="*",default=list(CATEGORIES))
    p.add_argument("--delay",type=float,default=2.0)
    p.add_argument("--timeout",type=float,default=15.)
    p.add_argument("--max-pages",type=int,default=200)
    a=p.parse_args()
    if not a.permission_ref.strip() or a.delay<1 or a.limit<1 or a.max_pages<1 or a.timeout<=0: p.error("invalid limits or permission reference")
    if a.out.resolve()==Path.cwd() or not a.out.resolve().is_relative_to((Path.cwd()/"data/raw").resolve()): p.error("output must be inside data/raw (gitignored)")
    a.out.mkdir(parents=True,exist_ok=True); c=Collector(a.out/"cache",a.delay,a.timeout)
    seeds,observed,errors={}, {}, []
    rows,provenance=[],[]
    stopped=False
    def get(url):
        nonlocal stopped
        try: return c.get(url)
        except HTTPError as e:
            errors.append({"url":url,"status":e.code})
            if e.code in (401,403,429): stopped=True
        except (OSError,ValueError) as e: errors.append({"url":url,"error":type(e).__name__})
        return None
    for line in a.seeds.read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or not line.strip(): continue
        gid,_,url=line.split("\t"); url=public_url(url)
        if game_id(url)!=gid: raise ValueError("seed ID mismatch")
        seeds[gid]=url
    # Fresh membership evidence only; never use historical seed genre as truth.
    for category in a.categories:
        if stopped: break
        if not re.fullmatch(r"[a-z0-9_-]+",category): raise ValueError("invalid category")
        link=urljoin(ROOT,"category/"+category)
        got=get(link)
        if not got: continue
        html,m=got
        for gid,url in listing_links(html,m["final_url"]).items():
            seeds.setdefault(gid,url); observed.setdefault(gid,[]).append(category)
    for i,(gid,url) in enumerate(seeds.items()):
        if stopped or len(rows)>=a.limit or i>=a.max_pages: break
        got=get(url)
        if not got: continue
        html,m=got
        if game_id(m["final_url"])!=gid: errors.append({"url":url,"error":"redirected game ID"}); continue
        result=parse_card(html,m["final_url"],m["collected_at"],observed.get(gid,()))
        if not result: errors.append({"url":url,"error":"unresolved JSON-LD/genre; requires verified adapter"}); continue
        row,ev=result; rows.append(row); provenance.append({**ev,"sha256":m["sha256"],"observed_listing_categories":observed.get(gid,[])})
    write_json(a.out/"catalog.json",rows)
    write_json(a.out/"provenance.json",provenance)
    write_json(a.out/"package.json",{"catalog":"catalog.json","source":{"kind":"authorized","source_url":ROOT,"collected_at":now(),"permission_ref":a.permission_ref}})
    report={"valid_rows":len(rows),"desired":a.limit,"seed_or_discovered_urls":len(seeds),"stopped_for_http_restriction":stopped,"errors":errors,"how_to_coverage":0,"tags_coverage":0,"verified_launches":0}
    write_json(a.out/"collection_report.json",report)
    print(json.dumps({k:v for k,v in report.items() if k!="errors"},ensure_ascii=False))
    return 0 if len(rows)>=a.limit else 2

if __name__=="__main__": raise SystemExit(main())
