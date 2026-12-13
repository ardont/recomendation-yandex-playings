"""Optional visit telemetry for shelves. Actions joined to the validated core journal."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from statistics import mean, median
from math import ceil
import csv
import io
from typing import Literal
from fastapi import APIRouter, Body
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from .carousels import Shelf, ShortId
from .final_views import pseudo

router = APIRouter(prefix="/api")
Kind = Literal["visit_start","visit_end","onboarding_start","onboarding_complete","onboarding_skip",
               "first_cards_ready","context_change","ui_error","retry","api_browse","reaction_refresh",
               "launch_dispatch","core_link","pick_visible","api_pick"]

class Telemetry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: ShortId
    visit_id: ShortId
    kind: Kind
    surface: Literal["shelves","pick"] = "shelves"
    game_id: ShortId | None = None
    cohort: Literal["synthetic","scenario","unknown"] = "unknown"
    elapsed_ms: float | None = Field(default=None,ge=0,le=86400000)
    duration_ms: float | None = Field(default=None,ge=0,le=600000)
    core_event_id: ShortId | None = None
    session_id: ShortId | None = None

@router.post("/profiles/{profile_id}/telemetry",status_code=204)
def ingest(profile_id: str, shelves: Shelf, rows: list[Telemetry] = Body(max_length=32)):
    with shelves.store.connect(write=True) as db:
        shelves.store.profile_row(db,profile_id)
        for row in rows:
            if row.kind=="core_link":
                if row.surface=="shelves":
                    core=db.execute("SELECT session_id,simulated FROM carousel_events WHERE profile_id=? AND event_id=?",(profile_id,row.core_event_id)).fetchone()
                    if core is None or core["simulated"] or core["session_id"]!=row.session_id:continue
                else:
                    core=db.execute("SELECT kind FROM events WHERE profile_id=? AND event_id=?",(profile_id,row.core_event_id)).fetchone()
                    if core is None or core["kind"] not in {"feedback","launch"}:continue
            elif row.core_event_id:
                continue
            elif row.kind=="pick_visible":
                if row.surface!="pick" or not row.game_id or not db.execute("SELECT 1 FROM events WHERE profile_id=? AND game_id=? AND kind='impression'",(profile_id,row.game_id)).fetchone():continue
            db.execute("""INSERT OR IGNORE INTO product_telemetry
                (profile_id,event_id,visit_id,kind,elapsed_ms,duration_ms,core_event_id,session_id,cohort,snapshot_id,algorithm_version,synthetic,surface,game_id)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (profile_id,row.event_id,row.visit_id,row.kind,row.elapsed_ms,row.duration_ms,
                 row.core_event_id,row.session_id,
                 "synthetic" if shelves.catalog.synthetic else ("scenario" if row.cohort=="scenario" else "unknown"),
                 shelves.snapshot_id,shelves.algorithm_version,int(shelves.catalog.synthetic),row.surface,row.game_id))

def ratio(n,d,formula):
    return {"value":n/d if d else None,"numerator":n,"denominator":d,"n":d,"formula":formula}

def distribution(values):
    v=sorted(x for x in values if x is not None)
    def p(q,minimum):
        return v[ceil(q*len(v))-1] if len(v)>=minimum else None
    return {"n":len(v),"mean":mean(v) if v else None,"median":median(v) if v else None,
            "p90":p(.9,10),"p95":p(.95,20),"missing":len(values)-len(v)}

def stamp(s):
    return datetime.fromisoformat(s.replace("Z","+00:00"))

def aggregate(rows,now):
    groups=defaultdict(list)
    for row in rows:groups[(row["profile_id"],row["visit_id"])].append(row)
    funnel=Counter(); samples=defaultdict(list); missing=Counter(); counts=Counter()
    outcomes=Counter(); budgets=Counter(); eligible=0; open_visits=0
    for events in groups.values():
        if not any(e["kind"]=="visit_start" for e in events):
            missing["visit_start"]+=1;continue
        events.sort(key=lambda e:(e["elapsed_ms"] is None,e["elapsed_ms"] or 0,e["ts"],e["event_id"]))
        closed=any(e["kind"]=="visit_end" for e in events) or (now-max(stamp(e["ts"]) for e in events)).total_seconds()>=1800
        eligible+=closed;open_visits+=not closed;funnel["visits"]+=1
        seen=[]; seen_ids=set(); feeds=set(); first={}; yes=None; launch=None; answered=False; explicit_no=False
        for e in events:
            kind=e["kind"];counts[kind]+=1
            if kind in {"game_impression","pick_visible"}:
                identifier=e.get("core_event_id") or e["event_id"]
                if identifier not in seen_ids:
                    seen_ids.add(identifier);seen.append((identifier,e.get("game_id")))
                first.setdefault("visible",e)
            if kind=="carousel_impression":feeds.add(e.get("feed_id"))
            if kind in {"click","feedback","skip","save","feed_open"}:first.setdefault("interaction",e)
            if kind=="feedback":first.setdefault("feedback",e)
            if kind=="launch" and launch is None:launch=e;first["launch"]=e
            if kind=="discovery_answer":
                answered|=e.get("answer") in {"yes","no"}
                explicit_no|=e.get("answer")=="no"
                if e.get("answer")=="yes" and yes is None:yes=e;first["confirmed"]=e
            if kind in {"first_cards_ready","onboarding_start","onboarding_complete","onboarding_skip","return"}:first.setdefault(kind,e)
            if kind in {"api_browse","api_pick","reaction_refresh","launch_dispatch"}:samples[kind].append(e.get("duration_ms"))
            if e is launch or e is yes:
                name="launch" if kind=="launch" else "confirmed"
                samples["impressions_to_"+name].append(len(seen))
                samples["distinct_games_to_"+name].append(len({g for _,g in seen if g}))
                samples["feeds_to_"+name].append(len(feeds))
                bound=e.get("impression_id")
                if e.get("surface")=="pick" and kind=="launch" and not bound:
                    bound=next((ident for ident,game in reversed(seen) if game==e.get("game_id")),None)
                position=next((i for i,(ident,_) in enumerate(seen,1) if ident==bound),None)
                if position is None:missing["unattributed_"+name]+=1
                elif closed:
                    for k in (1,3,5,10):budgets[(name,k)]+=position<=k
        for k,e in first.items():
            funnel[k]+=1
            if k in {"visible","interaction","feedback","launch","confirmed","first_cards_ready"}:
                samples["time_to_"+k+"_ms"].append(e["elapsed_ms"])
        if closed:
            outcomes["launch"]+=launch is not None
            outcomes["confirmed"]+=yes is not None
            outcomes["answered"]+=answered
            outcomes["explicit_no_only"]+=explicit_no and yes is None
            outcomes["no_answer"]+=not answered
            outcomes["onboarding_start"]+="onboarding_start" in first
            outcomes["onboarding_complete"]+="onboarding_start" in first and "onboarding_complete" in first
            outcomes["onboarding_skip"]+="onboarding_start" in first and "onboarding_skip" in first
    rates={
        "launch_rate":ratio(outcomes["launch"],eligible,"closed visits with launch / closed visits"),
        "confirmation_rate":ratio(outcomes["confirmed"],eligible,"closed visits with yes / closed visits"),
        "no_confirmed_choice":ratio(eligible-outcomes["confirmed"],eligible,"closed visits without observed yes / closed visits; includes unknown"),
        "explicit_no_rate":ratio(outcomes["explicit_no_only"],eligible,"closed visits with no and no yes / closed visits"),
        "answer_response_rate":ratio(outcomes["answered"],eligible,"closed visits with yes/no / closed visits"),
        "yes_among_answered":ratio(outcomes["confirmed"],outcomes["answered"],"closed visits with yes / closed visits with yes/no"),
        "onboarding_completion":ratio(outcomes["onboarding_complete"],outcomes["onboarding_start"],"closed visits with start and complete / closed visits with start"),
        "onboarding_skip":ratio(outcomes["onboarding_skip"],outcomes["onboarding_start"],"closed visits with start and skip / closed visits with start"),
    }
    for k in (1,3,5,10):
        for name,label in (("confirmed","success"),("launch","launch")):
            rates[f"{label}@{k}"]=ratio(budgets[(name,k)],eligible,f"closed visits with attributed {name} among first {k} visible impressions / closed visits")
    for key in ["time_to_"+k+"_ms" for k in ("visible","interaction","feedback","launch","confirmed","first_cards_ready")]+["api_browse","api_pick","reaction_refresh","launch_dispatch"]+[prefix+k for prefix in ("impressions_to_","distinct_games_to_","feeds_to_") for k in ("launch","confirmed")]:
        samples.setdefault(key,[])
    return {"funnel":dict(funnel),"counts":dict(counts),"eligible_closed_visits":eligible,"open_censored_visits":open_visits,
            "without_launch":eligible-outcomes["launch"],"without_confirmation":eligible-outcomes["confirmed"],
            "without_answer":outcomes["no_answer"],"missing":dict(missing),"rates":rates,
            "distributions":{k:distribution(v) for k,v in samples.items()}}

def feed_breakdown(rows,catalog_ids,current_snapshot):
    grouped=defaultdict(list)
    for row in rows:
        if row.get("feed_id") and row.get("core_event_id"):
            grouped[(row["feed_id"],row["algorithm_version"],row["snapshot_id"] or "unverified")].append(row)
    result=[]
    for (feed,algorithm,snapshot),events in sorted(grouped.items()):
        visible={(e["profile_id"],e["core_event_id"]):e for e in events if e["kind"]=="game_impression"}
        counts=Counter(e["kind"] for e in events)
        undo={(e["profile_id"],e.get("parent_event_id")) for e in rows if e["kind"]=="undo"}
        actions=defaultdict(set);unattributed=Counter();raw=Counter();effective=Counter()
        for e in events:
            kind=e["reaction"] if e["kind"]=="feedback" else ("confirmed" if e["kind"]=="discovery_answer" and e["answer"]=="yes" else e["kind"])
            if kind not in {"click","launch","save","like","dislike","skip","confirmed"}:continue
            raw[kind]+=1
            if (e["profile_id"],e["core_event_id"]) in undo:continue
            effective[kind]+=1
            if (e["profile_id"],e.get("impression_id")) in visible:actions[kind].add((e["profile_id"],e["impression_id"]))
            else:unattributed[kind]+=1
        games={e["game_id"] for e in visible.values() if e.get("game_id")}
        positions=[e["feed_position"] for e in events if e["kind"]=="carousel_impression" and e["feed_position"] is not None]
        rates={kind:ratio(len(actions[kind]),len(visible),"unique attributed impressions / visible game impressions") for kind in ("click","launch","save","like","dislike","skip","confirmed")}
        result.append(dict(feed_id=feed,algorithm_version=algorithm,snapshot_id=snapshot,counts=dict(counts),raw=dict(raw),effective=dict(effective),
                           unattributed=dict(unattributed),rates=rates,unique_games=len(games),
                           coverage=ratio(len(games & catalog_ids),len(catalog_ids) if current_snapshot and snapshot==current_snapshot else 0,"visible distinct games / current catalog"),
                           mean_feed_position=mean(positions) if positions else None,
                           chosen_item_positions=dict(Counter(e["item_position"] for e in events if e["kind"]=="launch" and e.get("item_position") is not None)),
                           diversity=None))
    return result

def collect(shelves,cohort,profile,algorithm,catalog):
    with shelves.store.connect() as db:
        rows=db.execute("""SELECT t.*,c.event_type AS core_kind,c.game_id,c.feed_id,c.impression_id,c.answer,c.reaction
            ,p.kind AS pick_kind,p.game_id AS pick_game,p.reaction AS pick_reaction,c.game_id AS shelf_game,c.feed_version,c.feed_position,c.item_position,c.parent_event_id
            FROM product_telemetry t LEFT JOIN carousel_events c ON t.surface='shelves' AND t.profile_id=c.profile_id AND t.core_event_id=c.event_id AND c.simulated=0
            LEFT JOIN events p ON t.surface='pick' AND t.profile_id=p.profile_id AND t.core_event_id=p.event_id""").fetchall()
    result=[]
    for row in rows:
        e=dict(row)
        if cohort!="all" and e["cohort"]!=cohort:continue
        if catalog!="all" and bool(e["synthetic"])!=(catalog=="synthetic"):continue
        if algorithm and e["algorithm_version"]!=algorithm:continue
        if profile and pseudo(shelves.secret,e["profile_id"])!=profile:continue
        if e["kind"]=="core_link":
            e["kind"]=e["core_kind"] or e["pick_kind"]
            if not e["kind"]:continue
            e["game_id"]=e["shelf_game"] or e["pick_game"]
            e["reaction"]=e["reaction"] or e["pick_reaction"]
        result.append(e)
    return result

@router.get("/research/product-metrics")
def metrics(shelves:Shelf,cohort:Literal["all","scenario","synthetic","unknown"]="all",
            profile:str="",algorithm:str="",catalog:Literal["all","real","synthetic"]="all",
            format:Literal["json","csv"]="json"):
    rows=collect(shelves,cohort,profile,algorithm,catalog)
    output=aggregate(rows,datetime.now(timezone.utc))
    output["feeds"]=feed_breakdown(rows,set(shelves.catalog.games),shelves.snapshot_id)
    for kind in ("click","launch","like","dislike","skip","save","confirmed"):
        rates=[feed["rates"][kind] for feed in output["feeds"]]
        output["rates"]["shelf_"+("ctr" if kind=="click" else kind+"_rate")]=ratio(sum(v["numerator"] for v in rates),sum(v["denominator"] for v in rates),"unique attributed impressions / visible shelf game impressions")
    observed=defaultdict(set)
    for e in rows:
        if e["kind"]=="visit_start":observed[e["profile_id"]].add(e["visit_id"])
    output["rates"]["return_to_service"]=ratio(sum(len(v)>1 for v in observed.values()),len(observed),"local profiles with >=2 observed visits / observed profiles; not retention")
    output.update(source="observed_with_visit_links",cohort=cohort,catalog=catalog,
                  algorithm=algorithm or "all",profile=profile or "all",human_pilot=None,
                  profiles=sorted({pseudo(shelves.secret,e["profile_id"]) for e in rows}),
                  algorithms=sorted({e["algorithm_version"] for e in rows}),
                  snapshots=sorted({e["snapshot_id"] or "unverified" for e in rows}))
    if format=="json":return output
    stream=io.StringIO();w=csv.writer(stream);w.writerow(["metric","value","numerator","denominator","formula"])
    for k,v in output["rates"].items():w.writerow([k,v["value"],v["numerator"],v["denominator"],v["formula"]])
    for k,v in output["distributions"].items():
        for stat in ("mean","median","p90","p95"):w.writerow([k+"_"+stat,v[stat],"",v["n"],"observed samples only"])
    for feed in output["feeds"]:
        for k,v in feed["rates"].items():w.writerow([feed["feed_id"]+"/"+k,v["value"],v["numerator"],v["denominator"],v["formula"]])
    return Response(stream.getvalue(),media_type="text/csv",headers={"Content-Disposition":"attachment; filename=product-aggregates.csv","Cache-Control":"no-store"})
