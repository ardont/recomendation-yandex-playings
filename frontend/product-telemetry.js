// Optional bounded queue; core actions never await this transport.
import {uuid} from "./shelf-shared.js";
const key="reco.telemetry.visit.v1",qkey="reco.telemetry.queue.v1",idle=1800000;
let current=null,busy=false;
function read(k,d){try{return JSON.parse(sessionStorage.getItem(k)||"null")??d;}catch{return d;}}
function write(k,v){try{sessionStorage.setItem(k,JSON.stringify(v));}catch{}}
function clock(){return performance.timeOrigin+performance.now();}
function cohort(id,synthetic){if(synthetic)return "synthetic";try{const d=JSON.parse(localStorage.getItem("reco.defense.profiles.v1")||"{}");if(Object.values(d.profiles||{}).includes(id))return "scenario";}catch{}return "unknown";}
export function beginVisit(profileId,synthetic,surface="shelves"){
 if(!profileId)return;
 const t=clock(),saved=read(key,null);
 if(saved?.profileId===profileId&&t>=saved.started&&t-saved.last<idle&&!saved.ended){current={...saved,surface};}
 else {current={profileId,synthetic,surface,cohort:cohort(profileId,synthetic),id:uuid(),started:saved?.profileId===profileId?t:Math.min(t,performance.timeOrigin),last:t,once:[]};}
 write(key,current);telemetry("visit_start",{},true);void flush();
}
export function telemetry(kind,fields={},once=false){
 if(!current||current.ended)return;
 const t=clock();
 if(t-current.last>=idle&&kind!=="visit_end"){const {profileId,synthetic,surface}=current;beginVisit(profileId,synthetic,surface);}
 const mark=kind+(fields.game_id?":"+fields.game_id:"");
 if(once&&current.once.includes(mark))return;
 if(once)current.once.push(mark);
 const elapsed=t-current.started;current.last=t;write(key,current);
 const row={event_id:uuid(),visit_id:current.id,kind,surface:current.surface||"shelves",cohort:current.cohort,elapsed_ms:elapsed>=0&&elapsed<=86400000?elapsed:null,...fields};
 const q=read(qkey,[]);q.push({profileId:current.profileId,row});write(qkey,q.slice(-256));
 if(["visit_start","visit_end","core_link","launch_dispatch"].includes(kind))void flush();
}
export function captureCore(profileId,sessionId){if(current&&!current.ended&&clock()-current.last>=idle)beginVisit(current.profileId,current.synthetic,current.surface);return {profileId,sessionId,surface:current?.surface,visitId:current?.id,elapsed:current?clock()-current.started:null};}
export function linkCore(context,eventId){if(current?.profileId!==context.profileId||current?.id!==context.visitId||current?.surface!==context.surface||!eventId)return;telemetry("core_link",{core_event_id:eventId,session_id:context.sessionId??null,elapsed_ms:Number.isFinite(context.elapsed)&&context.elapsed>=0&&context.elapsed<=86400000?context.elapsed:null});}
export function finishVisit(){if(!current)current=read(key,null);if(!current||current.ended)return;telemetry("visit_end");current.ended=true;write(key,current);void flush();}
async function flush(){
 if(busy)return;const q=read(qkey,[]);if(!q.length)return;busy=true;
 const id=q[0].profileId,rows=q.filter(x=>x.profileId===id).slice(0,32).map(x=>x.row);
 try{const response=await fetch("/api/profiles/"+encodeURIComponent(id)+"/telemetry",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(rows),keepalive:true});
 if(response.ok||[404,422].includes(response.status)){const ids=new Set(rows.map(x=>x.event_id));write(qkey,read(qkey,[]).filter(x=>!ids.has(x.row.event_id)));}
 }catch{}finally{busy=false;}
}
setInterval(flush,2500);
window.addEventListener("pagehide",()=>{void flush();});
window.addEventListener("pageshow",()=>{void flush();});
