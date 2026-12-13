import {byId as $,element as el,request,profileKey,number} from "./shelf-shared.js";
import {genreLabel} from "./genres.js";
const names={like:"Лайки",dislike:"Дизлайки",feedback:"Реакция",impression:"Показ /pick",game_impression:"Показ игры",carousel_impression:"Показ ленты",skip:"Пропуск",undo:"Отмена",save:"Сохранение",launch:"Переход",return:"Возврат",discovery_answer:"Ответ"};
function table(target,headers,rows){
 const wrap=el("div","","table-scroll");wrap.tabIndex=0;
 const t=el("table"),head=el("thead"),tr=el("tr"),body=el("tbody");
 for(const h of headers)tr.append(el("th",h));head.append(tr);
 for(const cells of rows){const row=el("tr");for(const value of cells)row.append(el("td",String(value??"—")));body.append(row);}
 t.append(head,body);wrap.append(t);target.replaceChildren(wrap);
}
function stats(target,entries){target.replaceChildren();for(const [label,value] of entries){const d=el("div","","stat");d.append(el("strong",String(value??"—")),el("span",label));target.append(d);}}
function point(index,radius){const angle=-Math.PI/2+index*Math.PI/3;return [180+radius*Math.cos(angle),160+radius*Math.sin(angle)];}
function svg(tag,attrs){const node=document.createElementNS("http://www.w3.org/2000/svg",tag);for(const [k,v] of Object.entries(attrs))node.setAttribute(k,String(v));return node;}
function chart(data){
 const s=svg("svg",{viewBox:"0 0 360 320",class:"chart",role:"img","aria-label":"Диаграмма постоянных и временных интересов"});
 for(const r of [25,50,75,100])s.append(svg("polygon",{points:data.permanent.map((_,i)=>point(i,r).join(",")).join(" "),fill:"none",stroke:"#303b4c"}));
 data.permanent.forEach((axis,i)=>{const [x,y]=point(i,100),[tx,ty]=point(i,127);s.append(svg("line",{x1:180,y1:160,x2:x,y2:y,stroke:"#303b4c"}));const text=svg("text",{x:tx,y:ty,fill:"#f2f5f8","font-size":10,"text-anchor":"middle"});text.textContent=axis.label;s.append(text);});
 for(const [values,color,dash] of [[data.permanent,"#d3f793",""],[data.temporary,"#8ed8ff","6 5"]]){
  if(!values)continue;
  const pts=values.map((a,i)=>a.value===null?null:point(i,100*a.value));
  for(let i=0;i<6;i++){const a=pts[i],b=pts[(i+1)%6];if(a&&b)s.append(svg("line",{x1:a[0],y1:a[1],x2:b[0],y2:b[1],stroke:color,"stroke-width":2,"stroke-dasharray":dash}));if(a)s.append(svg("circle",{cx:a[0],cy:a[1],r:3,fill:color}));}
 }
 $("radar").replaceChildren(s);if(data.permanent.every(a=>a.value===null)&&(!data.temporary||data.temporary.every(a=>a.value===null)))$("radar").append(el("p","Нет известных признаков оценённых игр.","muted"));
 const fmt=a=>a&&a.value!==null?number(a.value)+" ("+a.known+"/"+a.total+"; знак "+number(a.signed_value)+")":"Неизвестно";
 table($("axes"),["Ось","Постоянные","Временные"],data.permanent.map((a,i)=>[a.label,fmt(a),data.temporary?fmt(data.temporary[i]):"Нет сессии"]));
}
async function profile(){
 const id=localStorage.getItem(profileKey);if(!id)throw Error("Сначала откройте витрину и создайте гостевой профиль.");
 const base="/api/profiles/"+encodeURIComponent(id);
 const [d,saved,history]=await Promise.all([request(base+"/dashboard"),request(base+"/saved"),request(base+"/events")]);
 chart(d);
 const p=$("profile-summary");p.replaceChildren(el("p","Жанры: "+(d.genres.map(genreLabel).join(", ")||"Не выбраны")),el("p","Постоянные: "+d.permanent_counts.likes+" лайков, "+d.permanent_counts.dislikes+" дизлайков"),el("p",d.context?"Текущий контекст: "+Object.entries(d.context).map(([k,v])=>k+": "+(typeof v==="object"?JSON.stringify(v):v)).join(" · "):"Нет временного контекста"));
 if(d.session_counts)p.append(el("p","Сессия: "+d.session_counts.likes+" лайков, "+d.session_counts.dislikes+" дизлайков"));
 $("saved").replaceChildren(...(saved.length?saved.map(g=>el("p",g.title)): [el("p","Нет сохранённых игр.","muted")]));
 table($("history"),["Время","Событие","Игра"],history.slice(0,100).map(e=>[e.created_at,names[e.reaction||e.kind]||e.kind,e.title||e.game_id]));
 $("status").textContent=(d.synthetic?"Синтетический каталог":"Реальный каталог")+" · "+d.algorithm_version;
}
async function admin(){
 const d=await request("/api/research/final-overview");
 const root=$("overview");root.replaceChildren(el("p",(d.synthetic?"Синтетический":"Реальный")+" каталог · "+d.algorithm_version),el("p","Снимок: "+(d.snapshot_id||"не закреплён"),"muted"));
 const numbers=el("div","","stats");stats(numbers,[["Игры",d.games],["Жанры",d.genres],["Векторы",d.semantic_rows],["Размерность",d.embedding_dimensions.join(", ")||"—"],["Игры с аспектами",d.aspect_games],["Локальные профили",d.profiles]]);root.append(numbers);
 stats($("counts"),Object.entries(d.counts).map(([k,v])=>[names[k]||k,v]));
 
 const saved=JSON.parse(localStorage.getItem("reco.defense.profiles.v1")||"null");
 const rows=[],labels=new Map();if(saved?.snapshot===d.snapshot_id){for(const [k,id] of Object.entries(saved.profiles||{})){try{const p=await request("/api/profiles/"+encodeURIComponent(id)+"/dashboard");const label={cold:"Холодный",warm:"Тёплый",established:"Сформированный"}[k]||"Сценарный";labels.set(p.profile_label,label);rows.push([label,p.genres.map(genreLabel).join(", ")||"—",p.permanent_counts.likes,p.permanent_counts.dislikes]);}catch{rows.push([k,"Недоступен",null,null]);}}}
 table($("demo"),["Сценарий","Жанры","Лайки","Дизлайки"],rows);if(!rows.length)$("demo").append(el("p","Демо-профили ещё не созданы в этом браузере.","muted"));
 table($("journal"),["Время","Профиль / источник","Каталог","Действие","Игра","Лента / место","Версия","Снимок"],d.recent.map(e=>[e.ts,(labels.has(e.profile_id)?labels.get(e.profile_id)+" · сценарный":"Не классифицирован")+" · "+e.profile_id,e.synthetic===null?"Неизвестен":e.synthetic?"Синтетический":"Реальный",names[e.reaction||e.kind]||e.kind,e.title||e.game_id,[e.feed_id,e.item_position].filter(x=>x!=null).join(" / ")||"—",e.algorithm_version,e.snapshot_id?.slice(0,12)]));
 try{const b=await request("/api/research/carousel-benchmark");if(b.synthetic!==true)throw Error("Неизвестное происхождение benchmark");table($("carousel-benchmark"),["Модель","P@5","NDCG@5","p50, мс","p95, мс"],b.summary.map(r=>[r.model,number(Number(r.precision_at_5)),number(Number(r.ndcg_at_5)),number(Number(r.latency_p50_ms)),number(Number(r.latency_p95_ms))]));$("carousel-benchmark").prepend(el("p","Профилей: "+b.profiles+" · сессионных сценариев: "+b.session_cases+" · архивный эксперимент","muted"));table($("carousel-by-profile"),["Профиль","Модель","P@5","NDCG@5"],b.by_profile.map(r=>[r.case,r.model,number(Number(r.precision_at_5)),number(Number(r.ndcg_at_5))]));}catch(e){$("carousel-benchmark").textContent="Артефакт недоступен: "+e.message;}
 $("status").textContent="Обновлено: "+new Date().toLocaleTimeString("ru-RU")+" · локальная база, происхождение действий не подтверждено как человеческий пилот.";
}
async function refresh(){const b=$("refresh");b.disabled=true;$("status").classList.remove("error");try{await ($("radar")?profile():admin());}catch(e){$("status").textContent=e.message;$("status").classList.add("error");}finally{b.disabled=false;}}
$("refresh").addEventListener("click",refresh);refresh();
