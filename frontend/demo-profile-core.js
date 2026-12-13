// Small, dependency-injected demo helper. Uses the same signed layout API as the storefront.
export const PRESETS = [
  {id:"cold", title:"Холодный старт", description:"Ничего не знаем о предпочтениях", reactions:[]},
  {id:"warm", title:"Тёплый профиль", description:"Жанр и первые две реакции", reactions:["like","dislike"]},
  {id:"established", title:"Сформированный профиль", description:"Тот же жанр, восемь учебных реакций", reactions:["like","dislike","like","like","dislike","like","like","like"]},
];
export async function createDemoProfile(request, catalog, preset, uuid) {
  if(catalog.synthetic !== false || !catalog.snapshot_id) throw new Error("Нужен проверенный реальный снимок");
  if(!PRESETS.includes(preset)) throw new Error("Unknown preset");
  const {profile_id:id}=await request("/api/profiles",{method:"POST"});
  if(typeof id!=="string"||!id) throw new Error("Missing profile ID");
  const api="/api/profiles/"+encodeURIComponent(id);
  if(preset.reactions.length) {
    if(!catalog.genres.includes("race")) throw new Error("Жанр race отсутствует в снимке");
    await request(api+"/genres",{method:"PUT",body:{genres:["race"]}});
    const session=await request(api+"/carousel-session",{method:"POST",body:{}});
    for(const reaction of preset.reactions) {
      const layout=await request(api+"/carousels?session_id="+encodeURIComponent(session.session_id));
      if(layout.snapshot_id!==catalog.snapshot_id || !layout.layout_token) throw new Error("Снимок изменился или нет подписанного макета");
      const row=layout.carousels.find(r=>r.feed_id==="for-you"&&r.items.length);
      if(!row) throw new Error("Нет доступной карточки в «Для вас»");
      await request(api+"/events",{method:"POST",body:{event_type:"feedback",event_id:uuid(),session_id:session.session_id,layout_token:layout.layout_token,feed_id:row.feed_id,game_id:row.items[0].game_id,reaction}});
    }
  }
  return id;
}
export async function inspectDemoProfile(request,id,catalog) {
  const api="/api/profiles/"+encodeURIComponent(id);
  const [profile,events,layout]=await Promise.all([request(api),request(api+"/events"),request(api+"/carousels")]);
  if(layout.snapshot_id!==catalog.snapshot_id) throw new Error("Снимок изменился");
  return {profile,likes:events.filter(e=>e.kind==="feedback"&&e.reaction==="like").length,
    dislikes:events.filter(e=>e.kind==="feedback"&&e.reaction==="dislike").length,
    rows:layout.carousels};
}
