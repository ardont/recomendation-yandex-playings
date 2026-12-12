import { genreLabel } from "./genres.js";

const byId = (id) => document.getElementById(id);
const signed = new Intl.NumberFormat("ru", { maximumFractionDigits: 4, minimumFractionDigits: 4, signDisplay: "exceptZero" });
const quantity = new Intl.NumberFormat("ru", { maximumFractionDigits: 4, minimumFractionDigits: 4 });
const modeNames = {
  general: "Общие интересы",
  mechanics: "Игровые механики",
  skills: "Интересующие навыки",
  spaces: "Игровые пространства",
  context: "Текущая цель и настроение",
  explore: "Исследование нового жанра",
};

function node(tag, value) {
  const element = document.createElement(tag);
  if (value !== undefined) element.textContent = value;
  return element;
}

function profileView(container, title, profile) {
  const list = node("dl");
  for (const [label, items] of [
    ["Жанры", profile.genres.map(genreLabel)], ["Интересно", profile.likes], ["Неинтересно", profile.dislikes],
  ]) {
    list.append(node("dt", label), node("dd", items.join(", ") || "—"));
  }
  container.replaceChildren(node("h3", title), list);
}

function featureLine(features, block) {
  return features.map((feature) => {
    const title = block.replace(/^session\./, "") === "genres" ? genreLabel(feature.title) : feature.title;
    return title + " " + signed.format(feature.value);
  }).join(", ") || "—";
}

function interestRow(interest) {
  const row = node("tr");
  const before = interest.before_strength != null ? quantity.format(interest.before_strength) : "—";
  const nowFeatures = featureLine(interest.features, interest.block);
  const features = interest.before_strength == null ? nowFeatures
    : featureLine(interest.before_features, interest.block) + " → " + nowFeatures;
  row.append(node("th", interest.label), node("td", before),
    node("td", quantity.format(interest.strength)), node("td", features));
  row.firstChild.scope = "row";
  return row;
}

function gameDetails(game) {
  const card = node("details");
  card.append(node("summary", game.title), node("p", game.genres.map(genreLabel).join(", ")));
  const duration = game.session_minutes == null ? "Длительность неизвестна" : game.session_minutes + " мин.";
  const unknown = game.unknown_characteristics == null ? "Характеристики неизвестны"
    : "Неизвестных характеристик — " + game.unknown_characteristics;
  card.append(node("p", duration + " · " + unknown));
  const parts = node("ul");
  for (const part of game.contributions) {
    const feature = part.feature ? " · " + featureLine([part.feature], part.block) : "";
    parts.append(node("li", part.label + " " + signed.format(part.value) + feature));
  }
  if (!game.contributions.length) parts.append(node("li", "Вклады равны нулю."));
  card.append(parts);
  return card;
}

function gameRow(game) {
  const row = node("tr");
  const card = node("td");
  card.append(gameDetails(game));
  row.append(card, node("td", game.before_position ?? "—"), node("td", game.position),
    node("td", game.without_taxonomy_position ?? "—"), node("td", signed.format(game.score)));
  return row;
}

function render(report) {
  const { coverage, profile, session, selection, feedback } = report;
  byId("research-synthetic").hidden = !report.synthetic;
  byId("research-coverage").textContent =
    "Покрытие каталога · семантика " + coverage.semantic + "/" + coverage.games +
    " · исходные теги " + coverage.source_tags + "/" + coverage.games +
    " · таксономия " + coverage.taxonomy + "/" + coverage.games;
  const versions = [coverage.semantic_model, coverage.taxonomy_version].filter(Boolean);
  byId("research-version").hidden = !versions.length;
  byId("research-versions").textContent = versions.join(" · ");
  profileView(byId("research-profile"), "Долгосрочный профиль", profile);
  profileView(byId("research-session"), "Текущая сессия", session);
  const context = modeNames[selection.kind] + (selection.time_minutes ? " · до " + selection.time_minutes + " мин" : "");
  const reaction = feedback?.reaction === "like" ? "«Интересно»" : "«Неинтересно»";
  const scope = feedback?.temporary ? "в этой сессии" : "в долгосрочном профиле";
  byId("research-feedback").textContent = feedback
    ? "Режим «" + context + "». Сравнение учитывает последнюю реакцию " + reaction
      + " на «" + feedback.title + "» " + scope + "."
    : "Режим «" + context + "». Сравнение с предыдущим состоянием появится после реакции.";
  byId("research-interests").replaceChildren(...report.interests.map(interestRow));
  byId("research-ranked").replaceChildren(...report.ranked.map(gameRow));
  byId("rank-comparison").hidden = !report.ranked.length;
  byId("research-empty").hidden = Boolean(report.ranked.length);
  byId("research-cross").replaceChildren(...report.cross_genre.map((game) => {
    const item = node("li");
    item.append(gameDetails(game));
    return item;
  }));
  byId("research-no-cross").hidden = Boolean(report.cross_genre.length);
  byId("research-content").hidden = false;
  byId("research-status").textContent = "Учтено показов — " + report.excluded_count + ".";
}

async function loadResearch() {
  const profileId = localStorage.getItem("reco.product.profile");
  const status = byId("research-status");
  if (!profileId) {
    status.textContent = "Начните подбор, чтобы увидеть расчёты для вашего профиля.";
    return;
  }
  const refresh = byId("refresh-research");
  refresh.disabled = true;
  try {
    const response = await fetch("/api/profiles/" + encodeURIComponent(profileId) + "/research", { cache: "no-store" });
    if (!response.ok) throw new Error("Не удалось загрузить расчёты. Вернитесь к подбору и проверьте профиль.");
    render(await response.json());
  } catch (error) {
    status.textContent = error.message;
    byId("research-content").hidden = true;
  } finally {
    refresh.disabled = false;
  }
}

byId("refresh-research").addEventListener("click", loadResearch);
loadResearch();
