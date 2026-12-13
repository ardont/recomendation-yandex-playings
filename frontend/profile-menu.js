import {finishVisit} from "./product-telemetry.js";
import {profileKey,sessionKey,request,element as el} from "./shelf-shared.js";
const root=document.getElementById("profile-menu"), key="reco.local.profiles.v1";
const names={cold:"Холодный",warm:"Тёплый",established:"Сформированный"};
function read(k,fallback){try{return JSON.parse(localStorage.getItem(k)||"null")??fallback;}catch{return fallback;}}
function registry(){const r=read(key,[]);return Array.isArray(r)?r.filter(x=>x&&typeof x.id==="string"&&typeof x.name==="string"):[];}
function all(){const r=registry(), demos=read("reco.defense.profiles.v1",{}), id=localStorage.getItem(profileKey);
 for(const [k,v] of Object.entries(demos.profiles||{})){if(typeof v==="string"&&!r.some(x=>x.id===v))r.push({id:v,name:names[k]||"Демо"});}
 if(id&&!r.some(x=>x.id===id))r.push({id,name:"Гость "+(r.length+1)});
 localStorage.setItem(key,JSON.stringify(r));return r;}
function switchTo(id){finishVisit();localStorage.setItem(profileKey,id);sessionStorage.removeItem(sessionKey);sessionStorage.removeItem("reco.carousel.return");location.assign(location.pathname==="/pick"?"/pick":"/");}
function render(){if(!root)return;const profiles=all(), active=localStorage.getItem(profileKey);
 const details=el("details","","profile-dropdown"), summary=el("summary","◉ "+(profiles.find(x=>x.id===active)?.name||"Новый гость"));
 const menu=el("div","","profile-options"), status=el("p","","profile-status");status.setAttribute("role","status");
 const button=(label,fn)=>{const b=el("button",label);b.type="button";b.onclick=async()=>{if(details.dataset.busy)return;details.dataset.busy="1";try{await fn();}catch(e){status.textContent=e.message;}finally{delete details.dataset.busy;}};return b;};
 for(const p of profiles){const b=button(p.name+(p.id===active?" · активен":""),async()=>{await request("/api/profiles/"+encodeURIComponent(p.id));switchTo(p.id);});b.disabled=p.id===active;menu.append(b);}
 menu.append(button("+ Новый чистый профиль",async()=>{const p=await request("/api/profiles",{method:"POST"});const r=all();r.push({id:p.profile_id,name:"Гость "+(r.length+1)});localStorage.setItem(key,JSON.stringify(r));switchTo(p.profile_id);}));
 menu.append(button("Завершить текущий визит",async()=>{finishVisit();status.textContent="Визит завершён. Новый поиск начнётся после обновления.";}));
 const link=el("a","Демо-профили 0 / 2 / 8");link.href="/assets/demo-profiles.html";menu.append(link,status);details.append(summary,menu);root.replaceChildren(details);
}
if(root){render();window.addEventListener("igroteka:profile-ready",render);window.addEventListener("storage",e=>{if(e.key===profileKey){finishVisit();location.reload();}else if(e.key==="reco.defense.profiles.v1")render();});}
