import test from "node:test";
import assert from "node:assert/strict";
import {PRESETS,createDemoProfile,inspectDemoProfile} from "../frontend/demo-profile-core.js";
const catalog={synthetic:false,snapshot_id:"test-snapshot",genres:["race","puzzle"]};
function backend(){
  const profiles=new Map();let seq=0, events=0;
  async function request(path,opt={}){
    if(path==="/api/profiles"&&opt.method==="POST"){let id="p"+(++seq);profiles.set(id,{genres:[],events:[]});return {profile_id:id};}
    const m=path.match(/^\/api\/profiles\/([^/]+)(.*)$/);assert.ok(m);const [,id,route]=m,p=profiles.get(id);
    if(route==="/genres"){p.genres=opt.body.genres;return opt.body;}
    if(route==="/carousel-session")return {session_id:id+"s"};
    if(route.startsWith("/carousels"))return {snapshot_id:catalog.snapshot_id,layout_token:"token"+p.events.length,carousels:[{feed_id:"for-you",items:[{game_id:"g"+p.events.length}]}]};
    if(route==="/events"&&opt.method==="POST"){assert.equal(opt.body.layout_token,"token"+p.events.length);assert.equal(opt.body.session_id,id+"s");assert.equal(opt.body.game_id,"g"+p.events.length);p.events.push({kind:"feedback",reaction:opt.body.reaction});events++;return {ok:true};}
    if(route==="/events")return p.events;
    if(!route)return {profile_id:id,genres:p.genres};
    throw Error(route);
  }
  return {request,uuid:()=>String(++seq),count:()=>events};
}
test("three isolated demo histories via signed layout API contract",async()=>{
  const b=backend(),ids=[];
  for(const p of PRESETS)ids.push(await createDemoProfile(b.request,catalog,p,b.uuid));
  const stats=await Promise.all(ids.map(id=>inspectDemoProfile(b.request,id,catalog)));
  assert.equal(new Set(ids).size,3);
  assert.deepEqual(stats.map(s=>[s.likes,s.dislikes]),[[0,0],[1,1],[6,2]]);
  assert.deepEqual(stats.map(s=>s.profile.genres),[[],["race"],["race"]]);
  assert.equal(b.count(),10);
});
test("synthetic snapshot refused before profile creation",async()=>{
  await assert.rejects(createDemoProfile(()=>{throw Error("unexpected request")},{...catalog,synthetic:true},PRESETS[0],()=>""),/реальный снимок/);
});
