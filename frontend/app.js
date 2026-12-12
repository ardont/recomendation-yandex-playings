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
  busy: false,
  retry: null,
};

const isSavedView = () => location.hash === "#saved";
const profileApi = () => "/profiles/" + encodeURIComponent(state.profileId);
const genreOptions = byId("genre-options");
const gameImage = byId("game-image");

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

function renderGame(game) {
  byId("game-title").textContent = game.title;
  byId("game-description").textContent = game.description;
  byId("game-synthetic").hidden = !game.synthetic || state.catalog.synthetic;
  renderTags(byId("game-genres"), game.genres);
  gameImage.hidden = !game.image_url;
  if (game.image_url) gameImage.src = browserUrl(game.image_url);
  else gameImage.removeAttribute("src");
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
    item.append(details, open);
    list.append(item);
  }
  byId("saved-count").textContent = state.saved.length;
  byId("saved-empty").hidden = state.saved.length > 0;
}

let renderedGame;
function render() {
  const saved = isSavedView();
  byId("pick-view").hidden = saved;
  byId("saved-view").hidden = !saved;
  byId("pick-link").setAttribute("aria-current", saved ? "false" : "page");
  byId("saved-link").setAttribute("aria-current", saved ? "page" : "false");
  byId("catalog-label").hidden = !state.catalog?.synthetic;
  byId("preferences").hidden = !state.catalog;
  byId("start-panel").hidden = !state.catalog || state.started;
  byId("loading").hidden = Boolean(state.catalog && (!state.started || state.game !== undefined));
  byId("game-card").hidden = !state.game;
  byId("exhausted").hidden = !state.started || state.game !== null;
  byId("profile-controls").hidden = !state.started;
  byId("layout").classList.toggle("before-start", !state.started);
  if (state.game && state.game !== renderedGame) renderGame(state.game);
  renderedGame = state.game;

  genreOptions.disabled = state.busy;
  for (const button of document.querySelectorAll(".game-actions button, .saved-item button, #reset-profile")) {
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
    if (!state.retry && state.started && state.game === undefined && !isSavedView()) {
      perform(loadNext);
    }
  }
}

async function loadNext() {
  if (state.started && state.game === undefined && !isSavedView()) {
    state.game = await request(profileApi() + "/next");
  }
}

async function loadSaved() {
  state.saved = await request(profileApi() + "/saved");
  renderSaved();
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
  renderGenreOptions();
  if (profile) await loadSaved();
  else {
    state.saved = [];
    renderSaved();
  }
  await loadNext();
}

function feedback(reaction) {
  if (!state.game || state.busy) return;
  const data = { game_id: state.game.game_id, reaction, event_id: crypto.randomUUID() };
  perform(async () => {
    await request(profileApi() + "/feedback", "POST", data);
    state.game = undefined;
    await loadSaved();
    await loadNext();
    byId("notice").textContent = reaction === "like" ? "Добавлено в сохранённое." : "Реакция учтена.";
  }).then(() => {
    if (state.game && !isSavedView() && !state.retry) byId("game-title").focus();
  });
}

function launch(game) {
  if (!game || state.busy) return;
  const data = { game_id: game.game_id, event_id: crypto.randomUUID() };
  perform(async () => {
    const result = await request(profileApi() + "/launch", "POST", data);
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
    await loadNext();
    if (wasStarted) byId("notice").textContent = "Жанры сохранены.";
  });
});

byId("dislike").addEventListener("click", () => feedback("dislike"));
byId("like").addEventListener("click", () => feedback("like"));
byId("launch").addEventListener("click", () => launch(state.game));
gameImage.addEventListener("error", () => { gameImage.hidden = true; });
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
    renderGenreOptions();
    renderSaved();
    byId("notice").textContent = "Профиль сброшен.";
  });
});

window.addEventListener("hashchange", () => {
  render();
  if (!isSavedView() && state.started && state.game === undefined) perform(loadNext);
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted) perform(hydrate);
});
perform(hydrate);
