import { genreLabel } from "./genres.js";
import { byId as $, element as el, number, profileKey, request, sessionKey } from "./shelf-shared.js";

function addTable(parent, heads, rows) {
  const box = el("div", "", "table-scroll");
  box.tabIndex = 0;
  const table = el("table");
  const head = el("thead");
  const heading = el("tr");
  for (const cell of heads) heading.append(el("th", cell));
  head.append(heading);
  const body = el("tbody");
  for (const cells of rows) {
    const row = el("tr");
    for (const cell of cells) {
      const field = el("td");
      field.append(cell instanceof Node ? cell : String(cell ?? "—"));
      row.append(field);
    }
    body.append(row);
  }
  table.append(head, body);
  box.append(table);
  parent.append(box);
}

function parts(contributions) {
  const details = el("details");
  const nonzero = contributions.filter((part) => part.value !== 0);
  details.append(el("summary", nonzero.length ? "Вклады" : "Равный счёт"));
  const list = el("ul");
  for (const part of nonzero) {
    const feature = part.feature?.title;
    list.append(el("li", `${part.label}${feature ? " · " + feature : ""} ${number(part.value)}`));
  }
  details.append(list);
  return details;
}

function renderProfile(data) {
  $("research-status").textContent = `Ранжирование · ${data.algorithm_version}`;
  $("signals").hidden = false;
  $("positions").hidden = false;
  const selected = data.profile.genres.map(genreLabel);
  $("selected-genres").textContent = selected.length ? `Жанры: ${selected.join(", ")}` : "Жанры пока не выбраны.";
  const signals = data.interests.filter((row) => row.strength > 1e-12);
  if (!signals.length) $("interests").append(el("p", "Выберите жанр или оцените игру, чтобы увидеть сигналы профиля."));
  const previous = new Map(data.previous_interests.map((row) => [row.block, row.strength]));
  const maximum = Math.max(.001, ...signals.map((row) => row.strength), ...previous.values());
  for (const row of signals) {
    const signal = el("div", "", "signal");
    const strength = el("meter");
    strength.min = 0;
    strength.max = maximum;
    strength.value = row.strength;
    strength.setAttribute("aria-label", row.label);
    const list = el("ul");
    for (const feature of row.features) list.append(el("li", `${genreLabel(feature.title)} · ${number(feature.value)}`));
    const prior = previous.get(row.block) ?? 0;
    const value = data.feedback ? `${number(prior)} → ${number(row.strength)}` : number(row.strength);
    signal.append(el("strong", row.label), strength, el("small", value), list);
    $("interests").append(signal);
  }

  const before = new Map(data.before.map((row, index) => [row.feed_id, { row, position: index + 1 }]));
  const after = new Map(data.after.map((row, index) => [row.feed_id, { row, position: index + 1 }]));
  const keys = new Set([...after.keys(), ...before.keys()]);
  const last = data.feedback;
  $("reaction-caption").textContent = last
    ? `«${data.games[last.game_id]?.title ?? last.game_id}» · ${last.reaction === "like" ? "лайк" : "дизлайк"}. Сравнение на одном пуле без оценённой карточки. Область реакции: ${last.scope === "session" ? "сессия" : "профиль"}.`
    : "После первой оценки здесь появится сравнение. Сейчас показаны текущие позиции и вклады.";
  addTable($("deltas"), ["Лента", "Было", "Стало", "Оценка ленты", "Вклады"], [...keys].map((id) => {
    const a = before.get(id);
    const b = after.get(id);
    const row = b?.row ?? a.row;
    return [row.title, a?.position, b?.position, b ? number(row.score) : "—",
      parts(row.diagnostics?.contributions ?? [])];
  }));
  for (const id of keys) {
    const a = before.get(id)?.row;
    const b = after.get(id)?.row;
    const details = el("details");
    details.append(el("summary", (b ?? a).title));
    const old = new Map((a?.items ?? []).map((item, index) => [item.game_id, index + 1]));
    const items = (b?.items ?? []).map((item, index) => [
      data.games[item.game_id].title, data.games[item.game_id].genres.map(genreLabel).join(", "),
      old.get(item.game_id), index + 1, number(item.score), parts(item.contributions),
    ]);
    const visible = new Set((b?.items ?? []).map((item) => item.game_id));
    for (const item of a?.items ?? []) {
      if (!visible.has(item.game_id)) items.push([
        data.games[item.game_id].title, data.games[item.game_id].genres.map(genreLabel).join(", "),
        old.get(item.game_id), null, "—", parts(item.contributions),
      ]);
    }
    addTable(details, ["Игра", "Жанры", "Было", "Стало", "Оценка", "Расчёт"], items);
    $("deltas").append(details);
  }
}

function renderSnapshots(data) {
  const content = $("evidence");
  if (!data.snapshots.length) {
    content.append(el("p", "Ревизии обогащения пока не подключены."));
    return;
  }
  const sources = {
    title: "Название", description: "Описание", how_to_play: "Инструкция",
    source_tags: "Теги", reviews: "Отзывы", mixed: "Смешанные источники",
  };
  if (data.trace?.length) {
    const trace = el("details");
    trace.append(el("summary", "Пять шагов обогащения"));
    trace.append(el("p", "Позиции из опубликованного прогона одиночного подбора по темам «Сортировка» и «Логика»."));
    const steps = { description: "Описание", instruction: "Инструкция", reviews: "Три отзыва",
      conflict: "Противоречие", duplicate: "Дубликат" };
    addTable(trace, ["Шаг", "Характеристики", "Сортировка", "Логика"], data.trace.map((row) => [
      steps[row.stage] ?? row.stage, row.evidence.aspects.map((a) => `${a.tag_id} · ${number(a.score)}`).join(", "),
      row.topics.sorting?.position, row.topics.logic?.position,
    ]));
    content.append(trace);
  }
  for (const snapshot of data.snapshots) {
    const group = el("details");
    group.append(el("summary", snapshot.label));
    for (const row of snapshot.games) {
      group.append(el("h3", row.title));
      group.append(el("p", `Версия признаков · ${row.evidence?.feature_version ?? "неизвестна"}`));
      const aspects = row.evidence?.aspects ?? [];
      if (aspects.length) addTable(group,
        ["Характеристика", "Оценка", "Поддержка", "Источники", "Тональность"],
        aspects.map((aspect) => [
          aspect.tag_id, number(aspect.score), number(aspect.evidence_strength),
          [sources[aspect.source_kind] ?? aspect.source_kind, ...aspect.evidence_refs].filter(Boolean).join(" · "),
          aspect.sentiment ?? "—",
        ]));
      if (row.memberships.length) addTable(group, ["Лента", "Позиция", "Оценка", "Расчёт"],
        row.memberships.map((member) => [member.title, member.position, number(member.score), parts(member.contributions)]));
      else group.append(el("p", "Игра пока не попала в рассчитанные ленты."));
    }
    content.append(group);
  }
}

function renderRealEnrichment(data) {
  if (!data) return;
  const container = $("real-enrichment");
  container.hidden = false;
  container.append(el("h3", data.title),
    el("p", "Реальные данные · «Гонки», динамичное настроение. Позиция в полной подборке «Сегодня»."));
  const steps = { before: "До добавления", description: "Описание", instruction: "Инструкция",
    source_tags: "Проверенные теги", reviews: "Отзывы" };
  addTable(container, ["Этап", "Характеристики", "Позиция", "Оценка", "Расчёт"], data.stages.map((row) => [
    steps[row.step] ?? row.step,
    row.available ? row.aspects.map((a) => `${a.tag_id} · ${number(a.score)}`).join(", ") || "Неизвестны" : "Игры нет в снимке",
    row.item ? `${row.item.position} из ${row.item.candidate_count}` : "Вне ленты",
    row.item ? number(row.item.score) : "—",
    row.item ? parts(row.item.contributions) : "—",
  ]));
}

const profile = localStorage.getItem(profileKey);
const session = new URLSearchParams(location.search).get("session_id") ?? sessionStorage.getItem(sessionKey);
if (profile && session) {
  request(`/api/profiles/${encodeURIComponent(profile)}/carousel-research?session_id=${encodeURIComponent(session)}`)
    .then(renderProfile).catch((error) => { $("research-status").textContent = error.message; });
} else $("research-status").textContent = "Откройте витрину, чтобы завести игровой профиль.";
request("/api/research/enrichment-demo").then(renderSnapshots).catch((error) => {
  $("evidence").append(el("p", error.message));
});

request("/api/research/real-enrichment-demo").then(renderRealEnrichment).catch(() => {
  const panel = $("real-enrichment");
  panel.hidden = false;
  panel.append(el("p", "Не удалось загрузить проверку реальных ревизий."));
});
