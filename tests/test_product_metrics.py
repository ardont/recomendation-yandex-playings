from datetime import datetime,timezone
from src.api.product_metrics import aggregate, distribution

def test_closed_unsuccessful_and_censored_are_not_hidden():
    def e(v,i,kind,**extra):
        return dict(profile_id="p",visit_id=v,event_id=str(i),kind=kind,elapsed_ms=i*1000,
                    ts="2026-12-13T10:00:00Z",**extra)
    rows=[e("a",0,"visit_start"),e("a",1,"game_impression",core_event_id="i",game_id="g"),
          e("a",2,"launch",impression_id="i"),e("a",3,"discovery_answer",answer="yes",impression_id="i"),
          e("a",4,"visit_end"),e("b",0,"visit_start"),e("b",1,"visit_end"),e("c",0,"visit_start")]
    d=aggregate(rows,datetime(2026,12,13,10,1,tzinfo=timezone.utc))
    assert d["eligible_closed_visits"]==2 and d["open_censored_visits"]==1
    assert d["rates"]["success@1"]["value"]==.5
    assert d["without_launch"]==d["without_confirmation"]==1
    assert d["without_answer"]==1
    assert d["distributions"]["time_to_launch_ms"]["median"]==2000
    assert distribution([1,2])["p95"] is None

def test_telemetry_idempotent_and_empty(client):
    assert client.get("/api/research/product-metrics").json()["rates"]["launch_rate"]["value"] is None
    p=client.post("/api/profiles").json()["profile_id"]
    row={"event_id":"e","visit_id":"v","kind":"visit_start","elapsed_ms":0}
    for _ in range(2):assert client.post(f"/api/profiles/{p}/telemetry",json=[row]).status_code==204
    d=client.get("/api/research/product-metrics").json()
    assert d["funnel"]["visits"]==1 and d["counts"]["visit_start"]==1
    assert d["open_censored_visits"]==1
    assert client.get("/api/research/product-metrics?format=csv").status_code==200

def test_pick_visible_is_not_prefetch(client):
    p=client.post("/api/profiles").json()["profile_id"]
    base=f"/api/profiles/{p}"
    g=client.get(base+"/next").json()["game_id"]
    def e(i,kind,**extra):return dict(event_id=i,visit_id="v",kind=kind,surface="pick",elapsed_ms=1000,**extra)
    assert client.post(base+"/telemetry",json=[e("start","visit_start")]).status_code==204
    assert client.get("/api/research/product-metrics").json()["funnel"].get("visible",0)==0
    assert client.post(base+"/telemetry",json=[e("visible","pick_visible",game_id=g)]).status_code==204
    assert client.get("/api/research/product-metrics").json()["funnel"]["visible"]==1
