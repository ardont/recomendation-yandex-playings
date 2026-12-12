const byId = (id) => document.getElementById(id);
const profileKey = "reco.product.profile";
const genreLabels = new Map([
  ["adventure", "Приключения"],
  ["arcade", "Аркады"],
  ["casual", "Казуальные"],
  ["puzzles", "Головоломки"],
  ["race", "Гонки"],
  ["role", "Ролевые"],
  ["simulator", "Симуляторы"],
  ["strategy", "Стратегии"],
]);
const genreLabel = (genre) => genreLabels.get(genre) ?? genre;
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
};

const views = ["pick", "saved", "history"];
const currentView = () => views.find((view) => location.hash === "#" + view) ?? "pick";
const profileApi = () => "/profiles/" + encodeURIComponent(state.profileId);
const genreOptions = byId("genre-options");
const eventLabels = { impression: "Показ", launch: "Переход к игре" };
const eventTime = new Intl.DateTimeFormat("ru", { dateStyle: "short", timeStyle: "short" });
const modeDialog = byId("mode-dialog");
const modeForm = byId("mode-form");
const modeKind = byId("mode-kind");
const modeFields = byId("mode-fields");
const modeInputs = {
  general: [],
  mechanics: [["mechanics", "Механика"]],
  skills: [["skills", "Навык"]],
  spaces: [["spaces", "Пространство"]],
  context: [["goal", "Цель"], ["mood", "Настроение"]],
  explore: [["genre", "Новый жанр"]],
};
let modeOptions = {};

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

function renderGame(game) {
  byId("game-title").textContent = game.title;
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
  byId("active-mode-filters").textContent = activeFilters.join(" · ");
  byId("active-mode-filters").hidden = !activeFilters.length;
  const general = state.mode.kind === "general";
  byId("exhausted-title").textContent = general ? "Каталог просмотрен" : "Больше игр в этом режиме";
  byId("exhausted-description").textContent = general
    ? "Откройте сохранённую игру или сбросьте профиль, чтобы начать заново."
    : "Измените настройки режима или вернитесь к общим интересам.";
  byId("leave-mode").hidden = general;
  byId("layout").classList.toggle("before-start", !state.started);
  if (state.game && state.game !== renderedGame) renderGame(state.game);
  renderedGame = state.game;

  genreOptions.disabled = state.busy;
  for (const button of document.querySelectorAll(
    ".game-actions button, .saved-item button, #reset-profile, #choose-mode, #leave-mode",
  )) {
    button.disabled = state.busy;
  }
  renderGenresButton();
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
  return (view === "pick" && state.started && state.game === undefined)
    || (view === "history" && state.profileId && state.history === null);
}

async function loadCurrentView() {
  if (!needsViewData()) return;
  if (currentView() === "history") {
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
  return { kind: modeKind.value, filters };
}

function renderModeButton() {
  const { kind, filters } = selectedMode();
  byId("apply-mode").disabled = kind !== "general" && !Object.keys(filters).length;
}

function renderModeFields() {
  modeFields.replaceChildren();
  const kind = modeKind.value;
  const currentFilters = kind === state.mode.kind ? state.mode.filters : {};
  for (const [field, label] of modeInputs[kind]) {
    const select = document.createElement("select");
    select.name = field;
    select.id = "mode-filter-" + field;
    select.add(new Option(kind === "context" ? "Не указано" : "Выберите вариант", ""));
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
  const unavailable = kind !== "general" && !modeInputs[kind].some(([field]) => modeOptions[field].length);
  byId("mode-hint").textContent = unavailable
    ? (kind === "explore" ? "Новых жанров пока нет." : "В каталоге пока нет меток для этого режима.")
    : (kind === "context" ? "Достаточно указать цель или настроение." : "");
  renderModeButton();
}

function applyMode(selection) {
  perform(async () => {
    await request(profileApi() + "/mode", "PUT", selection);
    state.game = undefined;
    await loadMode();
    await loadCurrentView();
    byId("notice").textContent = "Режим применён.";
  });
}

byId("choose-mode").addEventListener("click", () => {
  perform(async () => {
    await loadMode();
    modeKind.value = state.mode.kind;
    renderModeFields();
    modeDialog.showModal();
  });
});
modeKind.addEventListener("change", renderModeFields);
modeFields.addEventListener("change", renderModeButton);
byId("cancel-mode").addEventListener("click", () => modeDialog.close());
modeForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const selection = selectedMode();
  modeDialog.close();
  applyMode(selection);
});
byId("leave-mode").addEventListener("click", () => applyMode({ kind: "general", filters: {} }));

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
    state.started = false;
    state.history = [];
    state.mode = { kind: "general", filters: {} };
    renderGenreOptions();
    renderSaved();
    byId("notice").textContent = "Профиль сброшен.";
  });
});

window.addEventListener("hashchange", () => {
  render();
  if (needsViewData()) perform(loadCurrentView);
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted) perform(hydrate);
});
perform(hydrate);
