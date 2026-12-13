import {element as el,request,number} from "./shelf-shared.js";
const root=document.getElementById("product-metrics");
const labels={visits:"Визиты",visible:"Видимый показ",interaction:"Взаимодействие",launch:"Переход",confirmed:"Подтверждённый выбор"};
const controls=el("div","","links"),cohort=el("select"),profile=el("select"),algorithm=el("select"),catalog=el("select");
for(const [v,t] of [["all","Все источники"],["scenario","Сценарии"],["synthetic","Синтетика"],["unknown","Не классифицировано"]])cohort.add(new Option(t,v));
for(const [v,t] of [["all","Все каталоги"],["real","Реальные"],["synthetic","Синтетические"]])catalog.add(new Option(t,v));
profile.add(new Option("Все профили",""));algorithm.add(new Option("Все версии",""));
for(const [node,name] of [[cohort,"Источник"],[profile,"Профиль"],[algorithm,"Алгоритм"],[catalog,"Каталог"]]){const l=el("label",name+" ");l.append(node);controls.append(l);node.onchange=load;}
const content=el("div"),csv=el("a","CSV агрегаты"),json=el("a","JSON агрегаты");controls.append(csv,json);root.append(controls,content);
function table(headers,rows){const wrap=el("div","","table-scroll"),t=el("table"),h=el("tr");headers.forEach(x=>h.append(el("th",x)));t.append(h);for(const cells of rows){const row=el("tr");cells.forEach(x=>row.append(el("td",String(x??"N/A"))));t.append(row);}wrap.append(t);return wrap;}
async function load(){const params=new URLSearchParams({cohort:cohort.value,profile:profile.value,algorithm:algorithm.value,catalog:catalog.value});const url="/api/research/product-metrics?"+params;csv.href=url+"&format=csv";json.href=url;try{const d=await request(url);
for(const [node,values] of [[profile,d.profiles],[algorithm,d.algorithms]])for(const v of values)if(![...node.options].some(o=>o.value===v))node.add(new Option(v,v));
content.replaceChildren(el("p","Завершённые: "+d.eligible_closed_visits+" · открытые: "+d.open_censored_visits+" · без перехода: "+d.without_launch+" · без подтверждения: "+d.without_confirmation+" · без ответа: "+d.without_answer));
const count=d.funnel.visits||0;if(!count)content.append(el("p","Нет данных новых визитов.","muted"));
for(const k of ["visits","visible","interaction","launch","confirmed"]){const n=d.funnel[k]||0,l=el("div","","stat");const bar=el("progress");bar.max=Math.max(count,1);bar.value=n;l.append(el("span",labels[k]+": "+n),bar);content.append(l);}
content.append(table(["Метрика","Значение","Числитель","Знаменатель","Формула"],Object.entries(d.rates).map(([k,v])=>[k,v.value===null?"N/A":number(v.value*100)+"%",v.numerator,v.denominator,v.formula])));
content.append(el("h3","Время и количество карточек · мс / штуки"),table(["Метрика","N","Среднее","Медиана","p90","p95","Неизвестно"],Object.entries(d.distributions).map(([k,v])=>[k,v.n,number(v.mean),number(v.median),number(v.p90),number(v.p95),v.missing])));
content.append(el("p","Неатрибутированные/пропущенные: "+JSON.stringify(d.missing),"muted"));
const feeds=el("select");feeds.add(new Option("Все ленты",""));for(const id of new Set(d.feeds.map(x=>x.feed_id)))feeds.add(new Option(id,id));
const feedTable=el("div");function renderFeeds(){feedTable.replaceChildren(table(["Лента / версия","Показы игр","Открытия","Лайки / дизлайки","Пропуски / сохранения","Переходы / yes","CTR · переход · лайк · дизлайк · skip · save · yes (n/d)","Покрытие","Позиция"],d.feeds.filter(x=>!feeds.value||x.feed_id===feeds.value).map(x=>[x.feed_id+" / "+x.algorithm_version,x.counts.game_impression||0,(x.counts.feed_open||0)+(x.counts.click||0),(x.effective.like||0)+" / "+(x.effective.dislike||0),(x.effective.skip||0)+" / "+(x.effective.save||0),(x.effective.launch||0)+" / "+(x.effective.confirmed||0),["click","launch","like","dislike","skip","save","confirmed"].map(k=>{const r=x.rates[k];return (r.value===null?"N/A":number(r.value*100)+"%")+" ("+r.numerator+"/"+r.denominator+")";}).join(" · "),x.coverage.value===null?"N/A":number(x.coverage.value*100)+"%",number(x.mean_feed_position)])));}feeds.onchange=renderFeeds;content.append(el("h3","Эффективность лент"),feeds,feedTable);renderFeeds();
}catch(e){content.textContent=e.message;}}
document.getElementById("refresh").addEventListener("click",load);load();
