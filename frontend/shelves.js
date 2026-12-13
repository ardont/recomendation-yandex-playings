import { beginVisit, telemetry, linkCore, finishVisit, captureCore } from "./product-telemetry.js";
import { genreLabel } from "./genres.js";
import { byId as $, element as el, gameReasons, profileKey, request, sessionKey, uuid } from "./shelf-shared.js";

const returnKey = "reco.carousel.return";
const params = new URLSearchParams(location.search);
const pendingReturn = () => JSON.parse(sessionStorage.getItem(returnKey) || "null");
const initialReturn = params.has("resume") ? pendingReturn() : null;
const pilot = params.get("pilot");
const channel = initialReturn?.channel ?? (params.has("study") ? "study"
  : ["single", "shelf"].includes(pilot) ? `pilot-${pilot}` : "main");
const state = { profileId: localStorage.getItem(profileKey), session: null, catalog: null, data: null, busy: false };
let renderedView;
let navigationPending = false;
const profilePath = () => `/api/profiles/${state.profileId}`;
const profileCall = (route, options) => request(profilePath() + route, options);
const query = () => `session_id=${state.session.session_id}`;
const view = () => ["focus", "saved", "history"].includes(location.hash.slice(1)) ? location.hash.slice(1) : "shelves";
const editorKey = () => `reco.carousel.onboarding.${state.profileId}`;

function status(message) { $("app-status").textContent = message; }

function showError(error) {
  telemetry("ui_error");
  $("app-error").hidden = false;
  $("app-error").textContent = error.message;
}

function viewUrl(target) {
  const current = new URL(location.href);
  current.searchParams.delete("resume");
  if (channel === "study") current.searchParams.set("study", "1");
  if (channel.startsWith("pilot-")) current.searchParams.set("pilot", channel.slice(6));
  current.hash = target;
  return current.pathname + current.search + current.hash;
}

function switchView(target, replace = false) {
  history[replace ? "replaceState" : "pushState"](null, "", viewUrl(target));
}

const labels = {
  impression: "Показ", launch: "Переход к игре", save: "Сохранено", skip: "Пропуск",
  undo: "Отмена реакции",
};

function event(kind, fields = {}, layout = null, eventId = uuid()) {
  const visitContext = captureCore(state.profileId,state.session.session_id);
  return profileCall("/events", {
    method: "POST", keepalive: true,
    body: {
      event_type: kind, event_id: eventId, session_id: state.session.session_id,
      ...(layout ? { layout_token: layout.layout_token } : {}), ...fields,
    },
  }).then(result=>{linkCore(visitContext,result.event_id);return result;});
}

const observed = new Map();
const sent = new Set();
const dwellMs = 500;
const observer = new IntersectionObserver((entries) => {
  for (const entry of entries) {
    const target = observed.get(entry.target);
    if (!target) continue;
    if (document.visibilityState !== "visible" || entry.intersectionRatio < .5) {
      clearTimeout(target.timer);
      target.timer = null;
    } else if (target.timer === null && !sent.has(target.key)) {
      target.timer = setTimeout(() => {
        target.timer = null;
        if (!entry.target.isConnected || document.visibilityState !== "visible") return;
        sent.add(target.key);
        event(target.type, target.fields, target.layout, target.id).catch(() => {
          // Telemetry can fail independently of browsing; the API still deduplicates retries.
          sent.delete(target.key);
        });
      }, dwellMs);
    }
  }
}, { threshold: [.5] });

function watch(node, type, layout, feedId, gameId) {
  const key = [layout.request_id, type, feedId, gameId ?? ""].join("|");
  const fields = { feed_id: feedId, ...(gameId ? { game_id: gameId } : {}) };
  observed.set(node, { key, fields, layout, type, id: uuid(), timer: null });
  observer.observe(node);
}

function stopWatching() {
  observer.disconnect();
  for (const target of observed.values()) clearTimeout(target.timer);
  observed.clear();
}

document.addEventListener("visibilitychange", () => {
  observer.disconnect();
  for (const [node, target] of observed) {
    clearTimeout(target.timer);
    target.timer = null;
    if (document.visibilityState === "visible" && !sent.has(target.key)) observer.observe(node);
  }
});

function button(label, fn, className = "secondary") {
  const control = el("button", label, `button ${className}`);
  control.type = "button";
  control.addEventListener("click", () => interact(fn, control));
  return control;
}

async function interact(fn, control = null) {
  if (state.busy) return;
  state.busy = true;
  if (control) control.disabled = true;
  $("app-error").hidden = true;
  try {
    await fn();
  } catch (error) {
    showError(error);
  } finally {
    state.busy = false;
    if (control?.isConnected) control.disabled = false;
    if (navigationPending) {
      navigationPending = false;
      if (renderedView !== view()) await interact(refresh);
    }
  }
}

function cover(game) {
  const area = el("div", "", "cover");
  // A neutral placeholder gets its tint from a stable game ID, with no inferred attributes.
  const colors = ["#3b3e50", "#3b4149", "#413d4e", "#36424a", "#403e49"];
  const index = [...game.game_id].reduce((sum, char) => sum + char.codePointAt(0), 0);
  area.style.setProperty("--cover", colors[index % colors.length]);
  area.append(el("span", "Без обложки"));
  if (game.image_url) {
    const image = el("img");
    image.src = game.image_url;
    image.alt = "";
    image.loading = "lazy";
    image.referrerPolicy = "no-referrer";
    image.addEventListener("error", () => image.remove(), { once: true });
    area.append(image);
  }
  return area;
}

function tags(game) {
  const list = el("div", "", "tags");
  for (const genre of game.genres) list.append(el("span", genreLabel(genre), "tag"));
  return list;
}

function cardActions(item, row, layout) {
  const fields = { feed_id: row.feed_id, game_id: item.game_id };
  const actions = el("div", "", "actions");
  actions.append(
    button("Нравится", () => react("feedback", fields, layout, "like")),
    button("Не нравится", () => react("feedback", fields, layout, "dislike")),
    button("Пропустить", () => react("skip", fields, layout)),
    button("Сохранить", async () => {
      await event("save", fields, layout);
      status("Игра сохранена.");
    }),
    button("К игре", () => launch(fields, layout), "primary"),
  );
  return actions;
}

function tile(item, row, layout, saved = false) {
  const article = el("article", "", "tile");
  article.dataset.gameId = item.game_id;
  const body = el("div", "", "tile-body");
  const actions = el("div", "", "actions");
  const fields = { feed_id: row.feed_id, game_id: item.game_id };
  if (saved) {
    actions.append(button("К игре", () => launch(fields, layout), "primary"));
  } else {
    actions.append(
      button("Подробнее", () => openFeed(row, layout, item.game_id)),
      button("Нравится", () => react("feedback", fields, layout, "like")),
    );
  }
  body.append(el("h3", item.game.title), tags(item.game),
    el("p", item.game.description, "tile-description"), actions);
  article.append(cover(item.game), body);
  watch(article, "game_impression", layout, row.feed_id, item.game_id);
  return article;
}

function feed(row, layout) {
  const section = el("section", "", "shelf");
  section.dataset.feedId = row.feed_id;
  const heading = el("div", "", "shelf-heading");
  const title = el("h2", row.title);
  title.id = `shelf-${row.feed_id}`;
  section.setAttribute("aria-labelledby", title.id);
  const actions = el("div", "", "shelf-actions");
  const track = el("div", "", "track");
  const prev = button("←", () => track.scrollBy({ left: -.82 * track.clientWidth, behavior: "smooth" }), "arrow");
  const next = button("→", () => track.scrollBy({ left: .82 * track.clientWidth, behavior: "smooth" }), "arrow");
  prev.setAttribute("aria-label", `Прокрутить ленту «${row.title}» назад`);
  next.setAttribute("aria-label", `Прокрутить ленту «${row.title}» вперёд`);
  actions.append(button("Открыть ленту", () => openFeed(row, layout)), prev, next);
  heading.append(title, actions);
  const why = el("details", "", "why");
  const reasons = el("ul");
  const positive = (row.diagnostics?.contributions ?? [])
    .filter((part) => part.value > 0).sort((a, b) => b.value - a.value);
  const labels = positive.length ? positive.slice(0, 3).map((part) => part.label) : row.reasons;
  for (const reason of labels) reasons.append(el("li", reason));
  why.append(el("summary", "Почему эта лента?"), reasons);
  for (const item of row.items) track.append(tile(item, row, layout));
  section.append(heading, why, track);
  watch(section, "carousel_impression", layout, row.feed_id);
  return section;
}

function renderGenres(genres) {
  $("genre-options").replaceChildren();
  $("genre-summary").textContent = genres.map(genreLabel).join(", ");
  for (const genre of state.catalog.genres) {
    const label = el("label");
    const input = el("input");
    input.type = "checkbox";
    input.value = genre;
    input.checked = genres.includes(genre);
    label.append(input, document.createTextNode(" " + genreLabel(genre)));
    $("genre-options").append(label);
  }
  const current = state.session.context.theme;
  const theme = $("theme");
  theme.replaceChildren(new Option("Любой новый жанр", ""));
  for (const genre of state.catalog.genres) {
    if (!genres.includes(genre) || genre === current) theme.add(new Option(genreLabel(genre), genre));
  }
  theme.value = current ?? "";
}

function renderContext() {
  const context = state.session.context;
  $("goal").value = context.goal ?? "";
  $("mood").value = context.mood ?? "";
  $("time").value = context.time_minutes ?? "";
  $("theme").value = context.theme ?? "";
  const active = Object.values(context).some(Boolean);
  $("end-context").hidden = !active;
  $("context-status").hidden = !active;
}

function updateControls(data) {
  const canUndo = Boolean(data.latest_reaction_id);
  $("undo").hidden = !canUndo;
  $("undo-focus").hidden = !canUndo;
  $("profile-link").href = `/research/carousels?${query()}`;
}

function renderBrowse(data) {
  $("catalog-label").textContent = data.synthetic ? "Синтетический каталог" : "Каталог игр";
  $("experiment-label").hidden = !state.session.experiment_id;
  if (state.session.experiment_id) $("experiment-label").textContent = "Учебный режим сравнения";
  renderGenres(data.profile_genres);
  renderContext();
  updateControls(data);
  const oldTracks = new Map([...$("rows").querySelectorAll(".shelf")].map((row) =>
    [row.dataset.feedId, row.querySelector(".track").scrollLeft]));
  const rows = data.carousels;
  $("rows").replaceChildren(...rows.map((row) => feed(row, data)));
  for (const row of $("rows").querySelectorAll(".shelf")) {
    row.querySelector(".track").scrollLeft = oldTracks.get(row.dataset.feedId) ?? 0;
  }
  $("surprise").disabled = !rows.length;
  $("surprise").onclick = () => interact(async () => {
    if (data.surprise) {
      await openFeed(data.surprise, data);
    } else {
      const firstGenre = state.catalog.genres.find((genre) => !data.profile_genres.includes(genre));
      if (!firstGenre) {
        status("Все жанры каталога уже в вашем профиле.");
        return;
      }
      await selectContext({ theme: firstGenre });
      const themed = await profileCall(`/carousels?${query()}`);
      const today = themed.carousels.find((row) => row.scope === "session");
      if (today) await openFeed(today, themed);
      else await refresh();
    }
  }, $("surprise"));
  if (rows.some((row) => row.scope === "session")) {
    $("context-status").textContent = "Реакции в этой сессии учитываются до её завершения.";
  } else {
    $("context-status").textContent = $("time").value
      ? "Для запроса пока нет игр с подтверждённой длительностью."
      : "В каталоге пока нет игр, подходящих под заданные параметры.";
  }
  $("empty-shelves").hidden = rows.length > 0;
}

function renderFocus(data) {
  const area = $("focus-content");
  area.replaceChildren();
  $("focus-title").textContent = data?.feed.title ?? "Карточка игры";
  updateControls(data ?? {});
  if (!data?.item) {
    area.append(el("p", "Карточки в этой ленте закончились. В подборках могут быть другие игры.", "notice"));
    return;
  }
  const item = data.item;
  const game = item.game;
  const article = el("article", "", "focus-card");
  article.dataset.gameId = item.game_id;
  const body = el("div", "", "focus-content");
  body.append(el("h2", game.title), tags(game), el("p", game.description), gameReasons(item));
  if (game.how_to_play) {
    const instructions = el("details", "", "why");
    instructions.append(el("summary", "Как играть"), el("p", game.how_to_play));
    body.append(instructions);
  }
  if (item.unknown_duration) body.append(el("p", "Длительность неизвестна", "small muted"));
  else if (game.session_minutes) body.append(el("p", `Длительность по каталогу · ${game.session_minutes} мин`, "small muted"));
  else body.append(el("p", `Раунд по данным источника · ${item.session_properties.round_minutes} мин`, "small muted"));
  if (game.synthetic) body.append(el("p", "Синтетическая запись", "small muted"));
  body.append(cardActions(item, data.feed, data));
  article.append(cover(game), body);
  area.append(article);
  watch(article, "game_impression", data, data.feed.feed_id, item.game_id);
}

async function renderSaved(offset = 0) {
  const data = await profileCall(`/carousel-saved?${query()}&offset=${offset}`);
  const grid = $("saved-games");
  if (!offset) grid.replaceChildren();
  else grid.querySelector("#more-saved")?.remove();
  for (const item of data.items) grid.append(tile(item, { feed_id: "saved" }, data, true));
  if (!offset && !data.items.length) grid.append(el("p", "Сохранённых игр пока нет.", "notice"));
  if (data.next_offset !== null) {
    const more = button("Показать ещё", () => renderSaved(data.next_offset));
    more.id = "more-saved";
    grid.append(more);
  }
}

async function renderHistory() {
  const events = await profileCall("/events");
  const format = new Intl.DateTimeFormat("ru", { dateStyle: "short", timeStyle: "short" });
  $("history-events").replaceChildren(...events.map((entry) => {
    const row = el("li");
    const time = el("time", format.format(new Date(entry.created_at)));
    time.dateTime = entry.created_at;
    row.append(el("strong", entry.title ?? entry.game_id),
      el("span", labels[entry.kind] ?? (entry.reaction === "like" ? "Нравится" : "Не нравится")), time);
    return row;
  }));
  $("history-empty").hidden = events.length > 0;
}

async function refresh() {
  stopWatching();
  const target = view();
  for (const name of ["shelves", "focus", "saved", "history"]) {
    if (name !== target) $(`${name}-view`).hidden = true;
  }
  for (const name of ["shelves", "saved", "history"]) {
    if (name === target) $(`${name}-link`).setAttribute("aria-current", "page");
    else $(`${name}-link`).removeAttribute("aria-current");
  }
  if (target === "shelves") {
    const started = performance.now();
    state.data = await profileCall(`/carousels?${query()}`);
    telemetry("api_browse",{duration_ms:performance.now()-started});
    if (channel === "pilot-single" && state.data.carousels.length) {
      await openFeed(state.data.carousels[0], state.data);
      return;
    }
    renderBrowse(state.data);
  } else if (target === "focus") {
    state.data = await profileCall(`/carousel-card?${query()}`);
    renderFocus(state.data);
  } else if (target === "saved") await renderSaved();
  else await renderHistory();
  if (target === view()) {
    $(`${target}-view`).hidden = false;
    renderedView = target;
    if (["shelves","focus"].includes(target) && document.querySelector(`#${target}-view .tile, #${target}-view .focus-card`)) requestAnimationFrame(()=>{if(document.visibilityState==="visible")telemetry("first_cards_ready",{},true);});
  }
}

async function openFeed(row, layout, gameId = null) {
  const fields = { feed_id: row.feed_id, ...(gameId ? { game_id: gameId } : {}) };
  await event(gameId ? "click" : "feed_open", fields, layout);
  switchView("focus");
  await refresh();
  window.scrollTo(0, 0);
}

async function react(kind, fields, layout, reaction = null) {
  const started=performance.now();
  await event(kind, { ...fields, ...(reaction ? { reaction } : {}) }, layout);
  status(kind === "skip" ? "Игра пропущена." : "Реакция учтена. Подбор обновлён.");
  await refresh();
  telemetry("reaction_refresh",{duration_ms:performance.now()-started});
}

async function launch(fields, layout) {
  const started=performance.now();
  const result = await event("launch", fields, layout);
  sessionStorage.setItem(returnKey, JSON.stringify({
    channel, view: view(), sessionId: state.session.session_id, eventId: result.event_id,
  }));
  const target = new URL(result.launch_url, location.href);
  if (target.origin === location.origin && target.pathname === "/demo") target.searchParams.set("surface", "shelf");
  telemetry("launch_dispatch",{duration_ms:performance.now()-started});
  location.assign(target);
}

async function restoreAfterLaunch() {
  const pending = pendingReturn();
  if (!pending || pending.sessionId !== state.session.session_id) return;
  await event("return", { parent_event_id: pending.eventId }, null, `return-${pending.eventId}`);
  sessionStorage.removeItem(returnKey);
  state.answerLaunch = pending;
  $("question").hidden = false;
  $("question").scrollIntoView({ block: "nearest" });
}

async function selectContext(context = null) {
  state.session = await profileCall("/carousel-session", { method: "POST", body: { channel, context } });
  if(context!==null)telemetry("context_change",{session_id:state.session.session_id});
  if (state.answerLaunch?.sessionId !== state.session.session_id) state.answerLaunch = null;
  sessionStorage.setItem(sessionKey, state.session.session_id);
}

async function findProfile() {
  if (state.profileId) {
    try {
      return await profileCall("");
    } catch (error) {
      if (error.status !== 404) throw error;
    }
  }
  const profile = await request("/api/profiles", { method: "POST" });
  state.profileId = profile.profile_id;
  localStorage.setItem(profileKey, state.profileId);
  window.dispatchEvent(new Event("igroteka:profile-ready"));
  return profile;
}

async function init() {
  const [catalog, profile] = await Promise.all([request("/api/catalog"), findProfile()]);
  state.catalog = catalog;
  beginVisit(state.profileId,catalog.synthetic);
  const isPilot = channel.startsWith("pilot-");
  $("pilot-form").hidden = !isPilot;
  $("context-form").hidden = isPilot;
  $("onboarding").hidden = isPilot;
  await selectContext(channel.startsWith("pilot-") && !initialReturn ? { goal: "solve" } : null);
  $("onboarding").open = !isPilot && !localStorage.getItem(editorKey()) && !profile.genres?.length && !profile.started;
  if ($("onboarding").open) telemetry("onboarding_start",{},true);
  if (initialReturn) switchView(initialReturn.view, true);
  await refresh();
  await restoreAfterLaunch();
}

window.addEventListener("popstate", () => {
  if (state.busy) navigationPending = true;
  else interact(refresh);
});
window.addEventListener("pageshow", (page) => {
  if (page.persisted && state.session) interact(restoreAfterLaunch);
});

$("genres-form").addEventListener("submit", (submit) => {
  submit.preventDefault();
  interact(async () => {
    const genres = [...$("genre-options").querySelectorAll("input:checked")].map((input) => input.value);
    await profileCall("/genres", { method: "PUT", body: { genres } });
    localStorage.setItem(editorKey(), "done");
    $("onboarding").open = false;
    telemetry("onboarding_complete",{},true);
    status("Жанры сохранены.");
    await refresh();
  });
});

$("skip-onboarding").addEventListener("click", () => {
  localStorage.setItem(editorKey(), "done");
  $("onboarding").open = false;
  telemetry("onboarding_skip",{},true);
});

$("context-form").addEventListener("submit", (submit) => {
  submit.preventDefault();
  interact(async () => {
    await selectContext({
      goal: $("goal").value || null, mood: $("mood").value || null,
      time_minutes: Number($("time").value) || null, theme: $("theme").value || null,
    });
    status("Подбор обновлён.");
    await refresh();
  });
});

$("end-context").addEventListener("click", () => interact(async () => {
  await selectContext({});
  status("Возвращаемся к вашей обычной выдаче.");
  await refresh();
}));

function undo() {
  return interact(async () => {
    await event("undo", { parent_event_id: state.data.latest_reaction_id });
    status("Последняя реакция отменена.");
    await refresh();
  });
}
$("undo").addEventListener("click", undo);
$("undo-focus").addEventListener("click", undo);

$("ask").addEventListener("click", () => {
  state.answerLaunch = null;
  $("question").hidden = false;
  $("question").scrollIntoView({ block: "nearest" });
});

for (const choice of $("question").querySelectorAll("[data-answer]")) {
  choice.addEventListener("click", () => interact(async () => {
    await event("discovery_answer", {
      answer: choice.dataset.answer,
      ...(state.answerLaunch ? { parent_event_id: state.answerLaunch.eventId } : {}),
    });
    state.answerLaunch = null;
    $("question").hidden = true;
    status(choice.dataset.answer === "skip" ? "" : "Ответ сохранён.");
  }, choice));
}

$("reset").addEventListener("click", () => interact(async () => {
  stopWatching();
  await profileCall("/reset", { method: "POST" });
  finishVisit();beginVisit(state.profileId,state.catalog.synthetic);
  localStorage.removeItem(editorKey());
  sessionStorage.removeItem(returnKey);
  await selectContext();
  $("onboarding").open = true;
  $("reset-details").open = false;
  $("question").hidden = true;
  switchView("shelves", true);
  status("Профиль очищен.");
  await refresh();
  window.scrollTo(0, 0);
}));

$("pilot-form").addEventListener("submit", (submit) => {
  submit.preventDefault();
  interact(async () => {
    await profileCall("/carousel-pilot-note", {
      method: "PUT",
      body: { session_id: state.session.session_id, ease: Number($("pilot-ease").value),
        obstacle: $("pilot-obstacle").value },
    });
    status("Отзыв сохранён.");
  });
});

interact(init);
