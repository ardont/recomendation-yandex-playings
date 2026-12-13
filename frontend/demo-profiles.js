import {PRESETS,createDemoProfile,inspectDemoProfile} from "./demo-profile-core.js";
import {request,uuid,profileKey,sessionKey,element as el,gameReasons} from "./shelf-shared.js";
import {genreLabel} from "./genres.js";
const $=id=>document.getElementById(id);
const key="reco.defense.profiles.v1", previousKey="reco.defense.previous.v1";
let catalog, saved={}, selected="cold", busy=false;
const status=(s,error=false)=>{$("status").textContent=s;$("status").classList.toggle("error",error);};
const button=(text,action,cls="button")=>{const b=el("button",text,cls);b.type="button";b.onclick=()=>run(action);return b;};
async function run(action){if(busy)return;busy=true;$("prepare").disabled=true;try{await action();}catch(e){status(e.message,true);}finally{busy=false;$("prepare").disabled=!catalog;}}
function clearSession(){sessionStorage.removeItem(sessionKey);sessionStorage.removeItem("reco.carousel.return");}
function openProfile(id){if(!localStorage.getItem(previousKey))localStorage.setItem(previousKey,JSON.stringify({id:localStorage.getItem(profileKey)}));localStorage.setItem(profileKey,id);clearSession();location.assign("/");}
function rowsView(rows){
  const root=$("rows");root.replaceChildren();
  for(const row of rows){
    const sec=el("section","","row"),head=el("div","","row-head");
    head.append(el("h3",row.title),el("span","Позиция "+(row.position??"—"),"label"));sec.append(head);
    const why=el("details","","label");why.append(el("summary","Почему эта лента?"));
    const ul=el("ul");const positive=(row.diagnostics?.contributions??[]).filter(p=>p.value>0).sort((a,b)=>b.value-a.value);
    for(const reason of (positive.length?positive.slice(0,3).map(p=>p.label):row.reasons??[]))ul.append(el("li",reason));
    if(!ul.children.length)ul.append(el("li","Дополнительные сигналы не выделены"));
    why.append(ul);sec.append(why);
    const grid=el("div","","games");
    for(const item of row.items.slice(0,5)){
      const g=item.game, card=el("article","","game"),cover=el("div",g.title.slice(0,2),"cover"),body=el("div","","game-body");
      if(g.image_url){try{const u=new URL(g.image_url);if(u.protocol==="https:"){const img=document.createElement("img");img.alt="";img.loading="lazy";img.referrerPolicy="no-referrer";img.onerror=()=>cover.replaceChildren(document.createTextNode(g.title.slice(0,2)));img.src=u.href;cover.replaceChildren(img);}}catch{}}
      const tags=el("div");for(const genre of g.genres.slice(0,3))tags.append(el("span",genreLabel(genre),"tag"));
      body.append(el("h3",g.title),tags,gameReasons(item,false));card.append(cover,body);grid.append(card);
    }sec.append(grid);root.append(sec);
  }if(!rows.length)root.append(el("p","Подборки исчерпаны.","label"));
}
async function render(){
  const root=$("profiles");root.replaceChildren();let active;
  for(const p of PRESETS){
    const card=el("article","","profile"+(p.id===selected?" active":""));card.append(el("h3",p.title),el("p",p.description,"label"));
    if(saved[p.id]){
      let data;
      try{data=await inspectDemoProfile(request,saved[p.id],catalog);}catch(e){if(e.status!==404)throw e;delete saved[p.id];localStorage.setItem(key,JSON.stringify({snapshot:catalog.snapshot_id,profiles:saved}));}
      if(data){
        const counts=el("div","","counts");for(const [v,label] of [[data.likes,"лайки"],[data.dislikes,"дизлайки"],[data.rows.length,"ленты"]]){const d=el("div");d.append(el("strong",String(v)),el("span",label,"label"));counts.append(d);}card.append(counts,el("p",data.profile.genres.map(genreLabel).join(", ")||"Без жанров","label"));
        const actions=el("div","","actions");actions.append(button("Сравнить",async()=>{selected=p.id;await render();}),button("Открыть витрину",()=>openProfile(saved[p.id]),"button primary"));card.append(actions);
        if(p.id===selected)active=data;
      }
    }
    if(!saved[p.id])card.append(el("p","Ещё не создан","label"));
    root.append(card);
  }
  $("preview-title").textContent=active?PRESETS.find(p=>p.id===selected).title+" · текущая выдача":"Витрина выбранного профиля";
  if(active)rowsView(active.rows);else $("rows").replaceChildren(el("p","Создайте демо-профили для просмотра живой выдачи.","label"));
  $("restore").disabled=!localStorage.getItem(previousKey);
}
$("prepare").onclick=()=>run(async()=>{
  if(!confirm("Подтвердите, что сервер запущен с ОТДЕЛЬНОЙ базой для защиты. Будут созданы три учебных гостевых профиля и записаны 10 демонстрационных реакций. Старые профили не удаляются."))return;
  const next={};
  for(const p of PRESETS){status("Создаём: "+p.title);next[p.id]=await createDemoProfile(request,catalog,p,uuid);}
  saved=next;selected="cold";localStorage.setItem(key,JSON.stringify({snapshot:catalog.snapshot_id,profiles:saved}));
  await render();status("Готово: три независимых профиля. Выберите профиль и откройте живую витрину.");
});
$("restore").onclick=()=>run(async()=>{const old=JSON.parse(localStorage.getItem(previousKey)||"null");if(!old)return;if(old.id)localStorage.setItem(profileKey,old.id);else localStorage.removeItem(profileKey);localStorage.removeItem(previousKey);clearSession();location.assign("/");});
(async()=>{try{catalog=await request("/api/catalog");if(catalog.synthetic!==false||!catalog.snapshot_id)throw new Error("Нужен реальный снимок. Макет не создаёт профили.");const prior=JSON.parse(localStorage.getItem(key)||"null");if(prior?.snapshot===catalog.snapshot_id)saved=prior.profiles||{};$("snapshot-label").textContent="Реальный снимок "+catalog.snapshot_id.slice(0,12);await render();$("prepare").disabled=false;status("API доступен. Для создания используйте отдельную базу защиты.");}catch(e){catalog=null;status("Статический макет: "+e.message,true);}})();
