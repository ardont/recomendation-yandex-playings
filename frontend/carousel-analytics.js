import { byId as $, element as el, number, request } from "./shelf-shared.js";

const endpoint = "/api/research/carousel-analytics";
const percent = (rate) => rate === null ? "—" : `${number(rate * 100)} %`;

function table(headers, rows, label) {
  const box = el("div", "", "table-scroll");
  box.tabIndex = 0;
  box.setAttribute("aria-label", label);
  const output = el("table");
  const heading = el("thead");
  const titles = el("tr");
  for (const header of headers) titles.append(el("th", header));
  heading.append(titles);
  const body = el("tbody");
  for (const cells of rows) {
    const row = el("tr");
    for (const cell of cells) row.append(el("td", `${cell ?? "—"}`));
    body.append(row);
  }
  output.append(heading, body);
  box.append(output);
  return box;
}

const at = (outcome, budget, total) => {
  const value = outcome.success_at[budget];
  return `${value.count}/${total} · ${percent(value.rate)}`;
};

function render(data) {
  const counted = Object.values(data.counts).reduce((a, b) => a + b, 0);
  $("analytics-status").textContent = counted
    ? `Событий: ${counted}. Из них на синтетических записях: ${data.synthetic_catalog_events}.`
    : "В выбранном источнике пока нет событий.";
  const journey = data.discovery;
  $("journeys").replaceChildren(table(
    ["Этап", "С выбором", "Без события", "Медиана времени, с", "Медиана показов", "Успех ≤ 5", "Успех ≤ 10"],
    [["Переход", journey.launch], ["Ответ «Да»", journey.confirmed]].map(([label, row]) =>
      [label, row.count, row.without_outcome, number(row.median_seconds), number(row.median_visible_games),
        at(row, 5, journey.eligible_sessions), at(row, 10, journey.eligible_sessions)]), "Путь до выбора",
  ));
  const positions = (items) => Object.entries(items).map(([position, count]) => `№${position} · ${count}`).join(", ");
  $("feed-metrics").replaceChildren();
  if (!data.feeds.length) $("feed-metrics").append(el("p", "Данных о показах лент пока нет."));
  for (const row of data.feeds) {
    const group = el("details");
    group.append(el("summary", `${row.feed_id} · ${row.feed_version} · ${row.algorithm_version}`),
      el("p", `Профилей: ${row.profiles}. Сессий: ${row.sessions}. Позиции ленты: ${positions(row.carousel_positions) || "—"}. Позиции игр: ${positions(row.item_positions) || "—"}.`));
    group.append(table(["Действие", "Привязано к показу", "Без привязки", "Доля"], Object.entries(row.rates).map(
      ([kind, item]) => [
        { click: "Карточка", launch: "Переход", save: "Сохранение", like: "Лайк", dislike: "Дизлайк" }[kind],
        `${item.attributed_impressions}/${item.game_impressions}`, item.unattributed_actions, percent(item.rate),
      ]), `Действия в ленте ${row.feed_id}`));
    $("feed-metrics").append(group);
  }
  $("variants").replaceChildren(data.variants.length ? table(
    ["Эксперимент", "Группа", "Сессии", "Переходы ≤ 5", "Ответы «Да» ≤ 5"],
    data.variants.map((row) => [row.experiment_id, row.variant, row.eligible_sessions,
      at(row.launch, 5, row.eligible_sessions), at(row.confirmed, 5, row.eligible_sessions)]), "Опыт по группам",
  ) : el("p", "Наблюдений в экспериментальных группах пока нет."));
}

const sourceSelect = $("metric-source");
const catalogSelect = $("metric-catalog");
const initialCatalog = new URLSearchParams(location.search).get("catalog");
if (["real", "synthetic"].includes(initialCatalog)) catalogSelect.value = initialCatalog;

async function refresh() {
  const source = sourceSelect.value;
  const catalog = catalogSelect.value;
  const query = new URLSearchParams({ source, catalog });
  $("export-csv").href = `${endpoint}/export?${query}&format=csv`;
  $("export-json").href = `${endpoint}/export?${query}&format=json`;
  try {
    const data = await request(`${endpoint}?${query}`);
    if (sourceSelect.value === source && catalogSelect.value === catalog) render(data);
  } catch (error) {
    if (sourceSelect.value === source && catalogSelect.value === catalog) {
      $("analytics-status").textContent = error.message;
    }
  }
}

sourceSelect.addEventListener("change", refresh);
catalogSelect.addEventListener("change", refresh);
refresh();
