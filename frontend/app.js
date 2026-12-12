import { genreLabel } from "./genres.js";

const byId = (id) => document.getElementById(id);
const profileKey = "reco.product.profile";
const state = {
  profileId: localStorage.getItem(profileKey),
  catalog: null,
  started: false,
  genres: [],
  game: undefined,
  saved: [],
  history: null,
  mode: { kind: "general", filters: {} },
  busy: false,
  retry: null,
  carousels: null,
  interests: null,
  query: "",
  storefrontGenre: "",
};

const views = ["pick", "saved", "history", "storefront", "interests"];
const currentView = () => views.find((view) => location.hash === "#" + view) ?? "storefront";
const profileApi = () => "/profiles/" + encodeURIComponent(state.profileId);
const genreOptions = byId("genre-options");
const eventLabels = { impression: "Показ", launch: "Переход к игре" };
const eventTime = new Intl.DateTimeFormat("ru", { dateStyle: "short", timeStyle: "short" });
const modeDialog = byId("mode-dialog");
const modeForm = byId("mode-form");
const modeKind = byId("mode-kind");
const modeTime = byId("mode-time");
const modeFields = byId("mode-fields");
const contextInputs = [["goal", "Цель"], ["mood", "Настроение"]];
const modeInputs = {
  general: [],
  mechanics: [["mechanics", "Механика"], ...contextInputs],
  skills: [["skills", "Навык"], ...contextInputs],
  spaces: [["spaces", "Пространство"], ...contextInputs],
  context: contextInputs,
  explore: [["genre", "Новый жанр"], ...contextInputs],
};
let modeOptions = {};
const inSession = () => state.mode.kind !== "general" || state.mode.time_minutes != null;

function rememberProfile(profileId) {
  state.profileId = profileId;
  if (profileId) localStorage.setItem(profileKey, profileId);
  else localStorage.removeItem(profileKey);
}

async function request(path, method = "GET", data = undefined) {
  const options = { method, cache: "no-store" };
  if (data !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(data);
  }
  let response;
  try {
    response = await fetch("/api" + path, options);
  } catch {
    throw new Error("Сервис недоступен. Проверьте, что он запущен.");
  }
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const error = new Error(
      typeof body.detail === "string" ? body.detail : "Не удалось выполнить запрос.",
    );
    error.status = response.status;
    throw error;
  }
  return response.status === 204 ? null : response.json();
}

function selectedGenres() {
  return Array.from(genreOptions.querySelectorAll("input:checked"), (input) => input.value);
}

function renderGenreOptions() {
  genreOptions.replaceChildren();
  for (const genre of state.catalog.genres) {
    const input = document.createElement("input");
    input.type = "checkbox";
    input.name = "genre";
    input.value = genre;
    input.checked = state.genres.includes(genre);
    const text = document.createElement("span");
    text.textContent = genreLabel(genre);
    const label = document.createElement("label");
    label.className = "genre-option";
    label.append(input, text);
    genreOptions.append(label);
  }
}

function renderGenresButton() {
  const selected = selectedGenres();
  const changed =
    selected.length !== state.genres.length ||
    selected.some((genre) => !state.genres.includes(genre));
  const apply = byId("apply-genres");
  apply.textContent = state.started ? "Сохранить жанры" : "Начать подбор";
  apply.disabled = state.busy || (state.started && !changed);
}

function renderTags(container, genres) {
  container.replaceChildren();
  for (const genre of genres) {
    const item = document.createElement("li");
    item.textContent = genreLabel(genre);
    container.append(item);
  }
}

function browserUrl(value) {
  const url = new URL(value, location.origin);
  if (!["http:", "https:"].includes(url.protocol)) {
    throw new Error("Ссылка использует неподдерживаемый протокол.");
  }
  return url.href;
}

function gameCover(game) {
  const cover = document.createElement("div");
  cover.className = "game-cover";
  const placeholder = document.createElement("span");
  placeholder.className = "cover-placeholder";
  placeholder.textContent = "Без обложки";
  cover.append(placeholder);
  if (game.image_url) {
    const image = document.createElement("img");
    image.alt = "";
    image.referrerPolicy = "no-referrer";
    image.hidden = true;
    image.addEventListener("load", () => {
      image.hidden = false;
      placeholder.hidden = true;
    });
    image.src = browserUrl(game.image_url);
    cover.append(image);
  }
  return cover;
}

function describeInfluences(influences, formatter = (label) => label) {
  return influences.map(({label, direction}) => (
    formatter(label) + (direction === "down" ? " (понизило приоритет)" : "")
  )).join(", ");
}

function explanationLine(id, text) {
  const line = byId(id);
  line.hidden = !text;
  line.textContent = text;
}

function renderExplanation(recommendation) {
  const details = byId("game-explanation");
  details.hidden = !recommendation;
  details.open = false;
  if (!recommendation) return;
  const reasons = byId("recommendation-reasons");
  reasons.replaceChildren();
  for (const reason of recommendation.reasons) {
    const item = document.createElement("li");
    item.textContent = reason;
    reasons.append(item);
  }
  const interests = describeInfluences(recommendation.interests, genreLabel);
  explanationLine("recommendation-interests", interests ? "Учтённые жанры — " + interests + "." : "");
  const mechanics = describeInfluences(recommendation.mechanics);
  explanationLine("recommendation-mechanics", mechanics ? "Вклад механик — " + mechanics + "." : "");
  const change = recommendation.change;
  let changeText = "";
  if (change) {
    const reaction = change.reaction === "like" ? "«Интересно»" : "«Неинтересно»";
    const scope = change.scope === "session" ? "в этой сессии" : "в общем подборе";
    changeText = "Реакция " + reaction + " на «" + change.title + "» учтена " + scope + ".";
    if (change.position_before !== change.position_after) {
      changeText += " Место этой игры изменилось с " + change.position_before
        + " на " + change.position_after + ".";
    }
    if (change.signals.length) {
      const signals = change.signals.map(({label, direction}) => (
        label.toLowerCase() + (direction === "up" ? " — вклад вырос" : " — вклад снизился")
      )).join(", ");
      changeText += " Для этой игры " + signals + ".";
    } else {
      changeText += change.position_before === change.position_after
        ? " Место и вклад признаков для этой игры сохранились."
        : " Вклад признаков для этой игры сохранился.";
    }
  }
  explanationLine("recommendation-change", changeText);
}

function renderGame(game) {
  byId("game-title").textContent = game.title;
  byId("launch-label").textContent = game.synthetic && game.launch_url.startsWith("/demo?") ? "Демо-переход" : "Играть";
  byId("game-description").textContent = game.description;
  byId("game-synthetic").hidden = !game.synthetic || state.catalog.synthetic;
  renderTags(byId("game-genres"), game.genres);
  const sourceTags = game.source_tags.filter((tag) => tag.toLowerCase() !== "synthetic");
  byId("game-source-tags").hidden = !sourceTags.length;
  renderTags(byId("game-source-tags"), sourceTags);
  byId("game-cover").replaceChildren(gameCover(game));
  const instructions = byId("game-instructions");
  instructions.hidden = !game.how_to_play;
  instructions.open = false;
  byId("game-how-to-play").textContent = game.how_to_play || "";
  const unknown = byId("game-unknown");
  unknown.hidden = game.unknown_characteristics?.length === 0;
  unknown.open = false;
  byId("game-unknown-text").textContent = game.unknown_characteristics?.join(", ")
    ?? "Для этой игры характеристики неизвестны.";
  renderExplanation(game.recommendation);
}

function renderSaved() {
  const list = byId("saved-games");
  list.replaceChildren();
  for (const game of state.saved) {
    const item = document.createElement("li");
    item.className = "panel saved-item";
    const summary = document.createElement("div");
    summary.className = "saved-summary";
    const details = document.createElement("div");
    const title = document.createElement("h2");
    title.textContent = game.title;
    const tags = document.createElement("ul");
    tags.className = "tags";
    renderTags(tags, game.genres);
    details.append(title, tags);
    if (game.synthetic && !state.catalog.synthetic) {
      const label = document.createElement("p");
      label.className = "record-label";
      label.textContent = "Синтетическая запись";
      details.append(label);
    }

    const open = document.createElement("button");
    open.type = "button";
    open.className = "button button-outline";
    open.textContent = "К игре";
    open.setAttribute("aria-label", "К игре «" + game.title + "»");
    open.addEventListener("click", () => launch(game));
    summary.append(gameCover(game), details);
    item.append(summary, open);
    list.append(item);
  }
  byId("saved-count").textContent = state.saved.length;
  byId("saved-empty").hidden = state.saved.length > 0;
}

const infoDialog = byId("game-info-dialog");
let infoGame = null;
const categoryIcons = {"":"▦", adventure:"♧", adventures:"♧", arcade:"★", casual:"☘", puzzles:"▧", race:"⚑", role:"♜", rpg:"♜", simulator:"◉", strategy:"♟"};
function openGameInfo(game, item, feed, saved) {
  infoGame = saved ? game : null;
  byId("info-cover").replaceChildren(gameCover(game));
  byId("info-title").textContent = game.title;
  renderTags(byId("info-genres"), game.genres);
  byId("info-description").textContent = game.description;
  byId("info-instructions").textContent = game.how_to_play || "";
  byId("info-instructions-block").hidden = !game.how_to_play;
  renderTags(byId("info-tags"), (game.source_tags || []).filter(t => t.toLowerCase() !== "synthetic"));
  byId("info-feed").textContent = feed ? "Подборка «" + feed.title + "»" : "Вы сохранили эту игру.";
  const reasons = byId("info-reasons");
  reasons.replaceChildren();
  for (const part of (item.contributions || []).filter(p => p.value > 0).sort((a,b) => b.value-a.value).slice(0,3)) {
    const li = document.createElement("li");
    const friendly = {
      semantic: "По смыслу близка к вашим игровым интересам.",
      tfidf: "В описании есть совпадения с вашими предпочтениями.",
      genres: "Жанр совпадает с вашими интересами.",
      source_tags: "Знакомые игровые особенности",
      theme: "Подходит тематике подборки",
      bridge: "Связана со знакомыми игровыми механиками.",
      novelty: "Жанр за пределами привычных интересов.",
      time_fit: "Подходит по известной длительности."
    };
    const block = part.block.replace(/^session\./, "");
    const text = friendly[block] || part.label;
    li.textContent = text + (part.feature?.title && !["semantic","tfidf","genres"].includes(block) ? ": " + part.feature.title : "");
    reasons.append(li);
  }
  if (!saved && !reasons.children.length) {
    const li = document.createElement("li"); li.textContent = "Игра входит в число подходящих кандидатов этой подборки."; reasons.append(li);
  }
  byId("info-launch").hidden = !saved;
  byId("info-launch").textContent = game.synthetic && game.launch_url.startsWith("/demo?") ? "Демо-переход" : "Играть";
  byId("info-limit").hidden = saved;
  byId("info-limit").textContent = saved ? "" : "Запуск этой игры из подборки пока недоступен.";
  if (!infoDialog.open) infoDialog.showModal();
}
byId("info-close").addEventListener("click", () => infoDialog.close());
byId("info-pick").addEventListener("click", () => infoDialog.close());
byId("info-launch").addEventListener("click", () => { if (infoGame) { infoDialog.close(); launch(infoGame); } });
infoDialog.addEventListener("click", event => { if (event.target === infoDialog) { const b=infoDialog.getBoundingClientRect(); if(event.clientX<b.left||event.clientX>b.right||event.clientY<b.top||event.clientY>b.bottom) infoDialog.close(); } });

function renderCatalogFilters() {
  const root = byId("catalog-categories");
  const chips = byId("storefront-filters");
  root.replaceChildren();
  chips.replaceChildren();
  for (const [value, label] of [["", "Все игры"], ...(state.catalog?.genres ?? []).map(genre => [genre, genreLabel(genre)])]) {
    for (const target of [root, chips]) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = label;
      if (target === root) { const symbol = document.createElement("span"); symbol.className = "category-icon"; symbol.textContent = categoryIcons[value] || "◆"; symbol.setAttribute("aria-hidden", "true"); button.prepend(symbol); button.title = label; }
      button.setAttribute("aria-pressed", String(state.storefrontGenre === value));
      button.addEventListener("click", () => {
        state.storefrontGenre = value;
        if (currentView() !== "storefront") location.hash = "storefront";
        renderStorefront();
      });
      target.append(button);
    }
  }
}

const quickChoices = [
  ["general", "", "", "Все интересы", "✦"],
  ["context", "goal", "solve", "Подумать", "🧩"],
  ["context", "mood", "dynamic", "Адреналин", "⚡"],
  ["context", "mood", "calm", "Расслабиться", "☘"],
  ["context", "goal", "collect", "Собрать коллекцию", "◇"]
];
function renderQuickContext() {
  const root = byId("quick-context");
  root.replaceChildren();
  for (const [kind, field, value, label, icon] of quickChoices) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "quick-choice";
    button.textContent = icon + "  " + label;
    const available = !field || !state.profileId || (modeOptions[field] || []).some(o => o.value === value);
    button.disabled = state.busy || !state.catalog || !available;
    const active = kind === state.mode.kind && (field ? state.mode.filters[field] === value : !inSession());
    button.setAttribute("aria-pressed", String(active));
    button.addEventListener("click", () => {
      perform(async () => {
        if (!state.profileId) {
          const profile = await request("/profiles", "POST");
          rememberProfile(profile.profile_id);
        }
        await loadMode();
        if (field && !(modeOptions[field] || []).some(o => o.value === value)) {
          byId("notice").textContent = "Для этой темы пока нет подходящих признаков в каталоге.";
          return;
        }
        await request(profileApi() + "/mode", "PUT", {kind, filters: field ? {[field]: value} : {}, time_minutes: null});
        state.started = true;
        state.game = undefined;
        state.carousels = null;
    state.interests = null;
        await loadMode();
        // Start via the existing single-card path; it persists started and records the actual card.
        location.hash = "pick";
        await loadCurrentView();
      });
    });
    root.append(button);
  }
  byId("quick-context-note").textContent = inSession() ? "Активна временная тема. Реакции в ней не меняют долгосрочные предпочтения." : "Выберите настроение — это временный запрос, а не изменение ваших интересов.";
}
function renderInterests() {
  const root = byId("interests-content");
  root.replaceChildren();
  const report = state.interests;
  const panel = document.createElement("div");
  panel.className = "panel interest-panel";
  const heading = document.createElement("h2");
  heading.textContent = "Долгосрочные интересы";
  panel.append(heading);
  const summary = document.createElement("p");
  summary.textContent = !state.profileId ? "Начните подбор, чтобы сформировать профиль." : !report ? "Загружаем профиль…" : "Лайков: " + report.likes + " · Дизлайков: " + report.dislikes;
  panel.append(summary);
  const signals = report?.signals || [];
  if (report) {
    const note = document.createElement("p");
    note.className = "context-note";
    note.textContent = signals.length ? "Положительные и отрицательные сигналы модели, не оценки ваших навыков." : "Пока недостаточно именованных сигналов. Оцените несколько игр.";
    panel.append(note);
    for (const signal of signals) {
      const row = document.createElement("div"); row.className = "interest-signal";
      const title = document.createElement("strong"); title.textContent = signal.label;
      const tags = document.createElement("div"); tags.className = "interest-tags";
      for (const feature of signal.features) {
        const tag = document.createElement("span"); tag.className = feature.value > 0 ? "positive-interest" : "negative-interest";
        tag.textContent = (feature.value > 0 ? "+ " : "− ") + feature.title;
        tags.append(tag);
      }
      row.append(title, tags); panel.append(row);
    }
    const session = document.createElement("p"); session.textContent = report.session_active ? "Временная сессия: " + report.session_likes + " положительных и " + report.session_dislikes + " отрицательных реакций. Они показаны отдельно." : "Временная сессия не активна."; panel.append(session);
  }
  root.append(panel);
}
function renderStorefront() {
  const root = byId("storefront-rows");
  root.replaceChildren();
  const savedRoot = byId("storefront-saved");
  savedRoot.replaceChildren();
  renderCatalogFilters();
  renderQuickContext();
  byId("storefront-welcome").textContent = "Во что сыграть сегодня?";
  byId("storefront-hint").textContent = state.started ? "Продолжите персональный подбор." : "Оцените игры, чтобы настроить рекомендации.";
  const status = byId("storefront-status");
  status.textContent = state.carousels === null ? "Загружаем подборки…" : !state.carousels.length ? "Новых подборок пока нет. Можно открыть сохранённые игры." : state.started ? "Подборки с учётом ваших интересов." : "Подборки без истории: оцените несколько игр для персонализации.";
  function row(title, items, saved = false, feed = null, featured = false) {
    items = items.filter(item => { const game = item.game ?? item; return (!state.storefrontGenre || game.genres.includes(state.storefrontGenre)) && (!state.query || (game.title + " " + game.description).toLocaleLowerCase("ru").includes(state.query)); });
    if (!items.length) return;
    const section = document.createElement("section");
    section.className = "storefront-row" + (saved ? " compact-shelf" : featured ? " featured-shelf" : "");
    const heading = document.createElement("h2");
    heading.textContent = title;
    const titleWrap = document.createElement("div");
    titleWrap.className = "shelf-title";
    titleWrap.append(heading);
    const subtitleText = {
      "Для вас": "Игры, подобранные по вашим интересам",
      "Знакомые механики — новые жанры": "Откройте новые жанры через знакомый игровой опыт",
      "Подумать": "Задачи, логика и поиск решений",
      "На реакцию": "Динамика, скорость и точность",
      "Расслабиться": "Спокойные игровые сессии",
      "Собрать коллекцию": "Собирайте, открывайте и развивайте",
      "Сегодня": "Подборка с учётом текущего настроения",
      "Удиви меня": "Неожиданные игры за пределами привычных жанров",
    }[title];
    if (subtitleText) {
      const subtitle = document.createElement("p");
      subtitle.className = "shelf-subtitle";
      subtitle.textContent = subtitleText;
      titleWrap.append(subtitle);
    }
    const track = document.createElement("ul");
    track.className = "storefront-track";
    track.tabIndex = 0;
    track.setAttribute("aria-label", title);
    track.setAttribute("aria-roledescription", "горизонтальная лента игр");
    for (const item of items) {
      const game = item.game ?? item;
      const card = document.createElement("li");
      card.className = "panel storefront-card";
      const name = document.createElement("h3");
      name.textContent = game.title;
      const genres = document.createElement("ul");
      genres.className = "tags";
      renderTags(genres, game.genres);
      const coverButton = document.createElement("button");
      coverButton.type = "button"; coverButton.className = "cover-button";
      coverButton.setAttribute("aria-label", "Об игре «" + game.title + "»");
      coverButton.append(gameCover(game));
      coverButton.addEventListener("click", () => openGameInfo(game, item, feed, saved));
      card.append(coverButton, name, genres);
      track.append(card);
    }
    const header = document.createElement("div");
    header.className = "shelf-header";
    const controls = document.createElement("div");
    controls.className = "shelf-controls";
    const hint = document.createElement("span");
    hint.className = "shelf-hint";
    hint.textContent = "Листайте";
    controls.append(hint);
    for (const [direction, label, glyph] of [[-1, "Назад", "‹"], [1, "Вперёд", "›"]]) {
      const button = document.createElement("button");
      button.type = "button"; button.className = "shelf-arrow"; button.textContent = glyph;
      button.dataset.direction = String(direction);
      button.setAttribute("aria-label", label + ": " + title);
      controls.append(button);
    }
    header.append(titleWrap, controls);
    section.append(header, track);
    (saved ? savedRoot : root).append(section);
    const updateArrows = () => {
      const end = track.scrollWidth - track.clientWidth;
      const canScroll = end > 2;
      controls.hidden = !canScroll;
      hint.hidden = !canScroll;
      controls.querySelector('[data-direction="-1"]').disabled = track.scrollLeft <= 2;
      controls.querySelector('[data-direction="1"]').disabled = track.scrollLeft >= end - 2;
    };
    for (const [direction, button] of [
      [-1, controls.querySelector('[data-direction="-1"]')],
      [1, controls.querySelector('[data-direction="1"]')],
    ]) {
      button.addEventListener("click", () => track.scrollBy({
        left: direction * track.clientWidth * .82,
        behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
      }));
    }
    let drag = null;
    track.addEventListener("pointerdown", event => {
      if (event.pointerType !== "mouse" || event.button !== 0) return;
      drag = {x: event.clientX, y: event.clientY, left: track.scrollLeft, moved: false};
      track.setPointerCapture(event.pointerId);
    });
    track.addEventListener("pointermove", event => {
      if (!drag) return;
      const dx = event.clientX - drag.x;
      const dy = event.clientY - drag.y;
      if (!drag.moved && Math.abs(dy) > 8 && Math.abs(dy) > Math.abs(dx)) {
        drag = null;
        return;
      }
      if (Math.abs(dx) > 6 && Math.abs(dx) > Math.abs(dy)) drag.moved = true;
      if (drag.moved) {
        track.classList.add("is-dragging");
        track.scrollLeft = drag.left - dx;
        event.preventDefault();
      }
    });
    const finishDrag = () => {
      if (drag && drag.moved) {
        track.dataset.dragged = "true";
        setTimeout(() => { delete track.dataset.dragged; }, 0);
      }
      drag = null;
      track.classList.remove("is-dragging");
    };
    track.addEventListener("pointerup", finishDrag);
    track.addEventListener("pointercancel", finishDrag);
    track.addEventListener("click", event => {
      if (track.dataset.dragged === "true") {
        delete track.dataset.dragged;
        event.preventDefault();
        event.stopPropagation();
      }
    }, true);
    track.addEventListener("keydown", event => {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      event.preventDefault();
      track.scrollBy({left: (event.key === "ArrowRight" ? 1 : -1) * track.clientWidth * .65, behavior:"smooth"});
    });
    track.addEventListener("scroll", updateArrows, {passive:true});
    requestAnimationFrame(updateArrows);
    if (typeof ResizeObserver !== "undefined") { const observer = new ResizeObserver(() => { if (!track.isConnected) { observer.disconnect(); return; } updateArrows(); }); observer.observe(track); }
  }
  row("Мои игры", state.saved.slice(0, 12), true);
  for (const [index, feed] of (state.carousels ?? []).entries()) row(feed.title, feed.items, false, feed, index === 0);
  if (state.carousels !== null && !root.children.length && (state.query || state.storefrontGenre)) status.textContent = "В текущих подборках ничего не найдено. Измените фильтр.";
}

function renderHistory(events) {
  const list = byId("history-events");
  list.replaceChildren();
  for (const event of events) {
    const item = document.createElement("li");
    item.className = "panel history-item";
    const title = document.createElement("strong");
    title.textContent = event.title ?? event.game_id;
    const action = document.createElement("span");
    action.textContent = eventLabels[event.kind] ?? (
      event.reaction === "like" ? "Интересно" : "Неинтересно"
    );
    const time = document.createElement("time");
    time.dateTime = event.created_at;
    time.textContent = eventTime.format(new Date(event.created_at));
    item.append(title, action, time);
    list.append(item);
  }
}

let renderedGame;
function render() {
  const view = currentView();
  for (const name of views) {
    byId(name + "-view").hidden = view !== name;
    byId(name + "-link").setAttribute("aria-current", view === name ? "page" : "false");
  }
  const historyLoading = state.profileId && state.history === null;
  byId("history-loading").hidden = !historyLoading;
  byId("history-events").hidden = !state.history?.length;
  byId("history-empty").hidden = Boolean(historyLoading || state.history?.length);
  byId("catalog-label").hidden = !state.catalog?.synthetic;
  byId("preferences").hidden = !state.catalog;
  byId("start-panel").hidden = !state.catalog || state.started;
  byId("loading").hidden = Boolean(state.catalog && (!state.started || state.game !== undefined));
  byId("game-card").hidden = !state.game;
  byId("exhausted").hidden = !state.started || state.game !== null;
  byId("profile-controls").hidden = !state.started;
  byId("mode-controls").hidden = !state.started;
  byId("active-mode").textContent = Array.from(modeKind.options).find(
    (option) => option.value === state.mode.kind,
  ).textContent;
  const activeFilters = Object.entries(state.mode.filters).map(([field, value]) => (
    field === "genre" ? genreLabel(value) : modeOptions[field]?.find((option) => option.value === value)?.label
  )).filter(Boolean);
  if (state.mode.time_minutes != null) activeFilters.push("До " + state.mode.time_minutes + " мин");
  byId("active-mode-filters").textContent = activeFilters.join(" · ");
  byId("active-mode-filters").hidden = !activeFilters.length;
  const general = !inSession();
  byId("session-scope").hidden = general;
  byId("end-session").hidden = general;
  byId("exhausted-title").textContent = general ? "Каталог просмотрен" : "Больше игр в этом режиме";
  byId("exhausted-description").textContent = general
    ? "Откройте сохранённую игру или сбросьте профиль, чтобы начать заново."
    : "Измените настройки режима или вернитесь к общим интересам.";
  byId("leave-mode").hidden = general;
  byId("layout").classList.toggle("before-start", !state.started);
  if (state.game && state.game !== renderedGame) renderGame(state.game);
  renderedGame = state.game;
  const duration = state.game?.session_minutes;
  const durationText = duration != null ? "Длительность партии — " + duration + " мин."
    : "Длительность партии неизвестна.";
  explanationLine("game-duration", state.game ? durationText : "");

  genreOptions.disabled = state.busy;
  for (const button of document.querySelectorAll(
    ".game-actions button, .saved-item button, #reset-profile, #choose-mode, #leave-mode, #end-session, #skip-genres",
  )) {
    button.disabled = state.busy;
  }
  renderGenresButton();
  if (view === "interests") renderInterests();
  if (view === "storefront") renderStorefront();
  else renderCatalogFilters();
}

async function perform(action) {
  if (state.busy) return;
  state.busy = true;
  state.retry = null;
  byId("error-panel").hidden = true;
  byId("notice").textContent = "";
  render();
  try {
    await action();
  } catch (error) {
    state.retry = [404, 409].includes(error.status) ? hydrate : action;
    byId("error-message").textContent = error.message;
    byId("error-panel").hidden = false;
  } finally {
    state.busy = false;
    render();
    if (!state.retry && needsViewData()) {
      perform(loadCurrentView);
    }
  }
}

function needsViewData() {
  const view = currentView();
  return (view === "interests" && state.profileId && state.interests === null)
    || (view === "storefront" && state.catalog && state.carousels === null)
    || (view === "pick" && state.started && state.game === undefined)
    || (view === "history" && state.profileId && state.history === null);
}

async function loadCurrentView() {
  if (!needsViewData()) return;
  if (currentView() === "interests") {
    state.interests = await request(profileApi() + "/interests");
  } else if (currentView() === "storefront") {
    state.carousels = await request(state.started && state.profileId ? profileApi() + "/carousels" : "/carousels");
  } else if (currentView() === "history") {
    state.history = await request(profileApi() + "/events");
    renderHistory(state.history);
  } else {
    state.game = await request(profileApi() + "/next");
    state.history = null;
  }
}

async function loadSaved() {
  state.saved = await request(profileApi() + "/saved");
  renderSaved();
}

async function loadMode() {
  const mode = await request(profileApi() + "/mode");
  state.mode = mode.selection;
  modeOptions = mode.options;
}

async function hydrate() {
  state.catalog = await request("/catalog");
  let profile = null;
  if (state.profileId) {
    try {
      profile = await request(profileApi());
    } catch (error) {
      if (error.status !== 404) throw error;
      rememberProfile(null);
    }
  }
  state.genres = profile?.genres || [];
  state.started = profile?.started || false;
  state.game = undefined;
    state.carousels = null;
    state.interests = null;
  state.history = null;
  renderGenreOptions();
  if (profile) {
    await loadSaved();
    await loadMode();
  } else {
    state.saved = [];
    state.mode = { kind: "general", filters: {} };
    renderSaved();
  }
  await loadCurrentView();
}

function feedback(reaction) {
  if (!state.game || state.busy) return;
  const data = { game_id: state.game.game_id, reaction, event_id: crypto.randomUUID() };
  perform(async () => {
    await request(profileApi() + "/feedback", "POST", data);
    state.game = undefined;
    state.carousels = null;
    state.interests = null;
    state.history = null;
    await loadSaved();
    await loadCurrentView();
    byId("notice").textContent = reaction === "like" ? "Добавлено в сохранённое." : "Реакция учтена.";
  }).then(() => {
    if (state.game && currentView() === "pick" && !state.retry) byId("game-title").focus();
  });
}

function launch(game) {
  if (!game || state.busy) return;
  const data = { game_id: game.game_id, event_id: crypto.randomUUID() };
  perform(async () => {
    const result = await request(profileApi() + "/launch", "POST", data);
    state.history = null;
    location.assign(browserUrl(result.launch_url));
  });
}

genreOptions.addEventListener("change", renderGenresButton);
byId("skip-genres").addEventListener("click", () => {
  if (state.started || state.busy) return;
  for (const input of genreOptions.querySelectorAll("input")) input.checked = false;
  byId("genre-form").requestSubmit();
});
byId("genre-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const genres = selectedGenres();
  const wasStarted = state.started;
  perform(async () => {
    if (!state.profileId) {
      const profile = await request("/profiles", "POST");
      rememberProfile(profile.profile_id);
    }
    const selection = await request(profileApi() + "/genres", "PUT", { genres });
    state.genres = selection.genres;
    state.started = true;
    state.game = undefined;
    state.carousels = null;
    state.interests = null;
    renderGenreOptions();
    await loadCurrentView();
    if (wasStarted) byId("notice").textContent = "Жанры сохранены.";
  });
});

function selectedMode() {
  const data = new FormData(modeForm);
  const filters = {};
  for (const [field] of modeInputs[modeKind.value]) {
    const value = data.get(field);
    if (value) filters[field] = value;
  }
  return { kind: modeKind.value, filters, time_minutes: modeTime.value ? Number(modeTime.value) : null };
}

function renderModeButton() {
  const { kind, filters, time_minutes } = selectedMode();
  const primary = modeInputs[kind][0]?.[0];
  const enabled = kind === "general" || (kind === "context"
    ? Boolean(Object.keys(filters).length || time_minutes)
    : Boolean(filters[primary]));
  byId("apply-mode").disabled = !enabled;
}

function renderModeFields() {
  modeFields.replaceChildren();
  const kind = modeKind.value;
  const currentFilters = kind === state.mode.kind ? state.mode.filters : {};
  for (const [field, label] of modeInputs[kind]) {
    const select = document.createElement("select");
    select.name = field;
    select.id = "mode-filter-" + field;
    const optional = field === "goal" || field === "mood";
    select.add(new Option(optional ? "Не указано" : "Выберите вариант", ""));
    for (const option of modeOptions[field]) {
      select.add(new Option(field === "genre" ? genreLabel(option.value) : option.label, option.value));
    }
    select.disabled = !modeOptions[field].length;
    select.value = currentFilters[field] ?? "";
    if (select.selectedIndex === -1) select.selectedIndex = 0;
    const caption = document.createElement("label");
    caption.htmlFor = select.id;
    caption.className = "mode-field";
    caption.textContent = label;
    modeFields.append(caption, select);
  }
  const primary = modeInputs[kind][0]?.[0];
  const unavailable = kind !== "general" && kind !== "context" && !modeOptions[primary].length;
  byId("mode-hint").textContent = unavailable
    ? (kind === "explore" ? "Новых жанров пока нет." : "В каталоге пока нет меток для этого режима.")
    : (kind === "context" ? "Выберите цель, настроение или доступное время." : "");
  renderModeButton();
}

function applyMode(selection) {
  perform(async () => {
    await request(profileApi() + "/mode", "PUT", selection);
    state.game = undefined;
    state.carousels = null;
    state.interests = null;
    await loadMode();
    await loadCurrentView();
    byId("notice").textContent = "Режим применён.";
  });
}

byId("choose-mode").addEventListener("click", () => {
  perform(async () => {
    await loadMode();
    modeKind.value = state.mode.kind;
    modeTime.value = state.mode.time_minutes ?? "";
    renderModeFields();
    modeDialog.showModal();
  });
});
modeKind.addEventListener("change", renderModeFields);
modeTime.addEventListener("change", renderModeButton);
modeFields.addEventListener("change", renderModeButton);
byId("cancel-mode").addEventListener("click", () => modeDialog.close());
modeForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const selection = selectedMode();
  modeDialog.close();
  applyMode(selection);
});
function endSession() {
  applyMode({ kind: "general", filters: {} });
}
byId("leave-mode").addEventListener("click", endSession);
byId("end-session").addEventListener("click", endSession);

byId("dislike").addEventListener("click", () => feedback("dislike"));
byId("like").addEventListener("click", () => feedback("like"));
byId("launch").addEventListener("click", () => launch(state.game));
byId("retry").addEventListener("click", () => {
  if (state.retry) perform(state.retry);
});

const resetDialog = byId("reset-dialog");
byId("reset-profile").addEventListener("click", () => {
  resetDialog.returnValue = "";
  resetDialog.showModal();
});
resetDialog.addEventListener("close", () => {
  if (resetDialog.returnValue !== "reset") return;
  perform(async () => {
    await request(profileApi() + "/reset", "POST");
    state.genres = [];
    state.saved = [];
    state.game = undefined;
    state.carousels = null;
    state.interests = null;
    state.started = false;
    state.history = [];
    state.mode = { kind: "general", filters: {} };
    renderGenreOptions();
    renderSaved();
    byId("notice").textContent = "Профиль сброшен.";
  });
});

byId("catalog-search").addEventListener("submit", event => event.preventDefault());
byId("catalog-query").addEventListener("input", event => {
  state.query = event.target.value.trim().toLocaleLowerCase("ru");
  if (currentView() !== "storefront") location.hash = "storefront";
  renderStorefront();
});
window.addEventListener("hashchange", () => {
  render();
  if (needsViewData()) perform(loadCurrentView);
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted) perform(hydrate);
});
perform(hydrate);
