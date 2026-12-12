import { genreLabel } from "./genres.js";

const byId = (id) => document.getElementById(id);
const decimals = new Intl.NumberFormat("ru", { minimumFractionDigits: 3, maximumFractionDigits: 3 });
const signed = new Intl.NumberFormat("ru", { maximumFractionDigits: 4, minimumFractionDigits: 4, signDisplay: "exceptZero" });
const number = (value) => value == null ? "—" : decimals.format(value);
const modelNames = {
  M0: "Порядок каталога",
  M1: "Жанры",
  M2: "TF-IDF и жанры",
  M3: "MiniLM и жанры",
  M4: "M3 с исходными тегами",
  M5: "M3 с таксономией",
  M6: "M3 с тегами и таксономией",
};
const strategyNames = {
  exploitation: "Exploitation", random: "Random", diversity: "Diversity",
  uncertainty: "Uncertainty", hybrid: "Hybrid",
};
const profileNames = {
  logic: "Логика", control: "Управление", collection: "Коллекции", deduction: "Дедукция",
  logistics: "Логистика", steering: "Руление", craft: "Крафт", rhythm: "Ритм",
  exploration: "Исследование", cooperation: "Кооперация",
};
const taxonomyNames = {
  stage3: "Исходный порог 0,50", per_tag_dev: "Пороги тегов", lexical_hybrid: "Лексико-семантический гибрид",
};
const committeeNames = {
  genres: "Жанры", source_tags: "Исходные теги", mechanics: "Механики", control: "Управление",
  skills: "Навыки", goals_events: "Цели и события", spaces: "Сеттинг", pace_sessions: "Темп и сессия",
  semantics: "Семантика",
};

function node(tag, text) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  return element;
}

function table(id, values) {
  byId(id).replaceChildren(...values.map(([label, ...cells]) => {
    const row = node("tr");
    const heading = node("th", label);
    heading.scope = "row";
    row.append(heading, ...cells.map((cell) => node("td", cell)));
    return row;
  }));
}

function options(id, values, preferred) {
  const select = byId(id);
  select.replaceChildren(...values.map(([value, name]) => new Option(name, value)));
  if (values.some(([value]) => String(value) === String(preferred))) select.value = String(preferred);
}

function sourceLinks(id, sources, prefix) {
  byId(id).replaceChildren(...["JSON", "CSV"].map((kind) => {
    const source = sources[prefix + "_" + kind.toLowerCase()];
    const link = node("a", "Исходный " + kind);
    link.href = source.url;
    return link;
  }));
}

function gameName(game) {
  return "«" + game.title + "» (" + game.genres.map(genreLabel).join(", ") + ")";
}

function renderStage3(stage3, sources) {
  byId("stage3-sample").textContent = stage3.game_count + " игр · " + stage3.profile_count
    + " профиля · " + stage3.holdout_count + " кандидатов holdout · " + stage3.reactions + " реакций.";
  table("stage3-models", stage3.models.map((row) => [
    row.model + " · " + modelNames[row.model], number(row.precision_at_5),
    row.relevant_cross_genre, number(row.latency_median_ms),
  ]));
  const transition = stage3.transition;
  const reaction = transition.reaction === "like" ? "«Интересно»" : "«Неинтересно»";
  byId("transition-games").textContent = "После ответа симулятора " + reaction + " на карточку " + gameName(transition.anchor)
    + " модель " + transition.model + " подняла " + gameName(transition.recommendation) + ".";
  byId("transition-positions").textContent = "Место в holdout — " + transition.before.rank + " → "
    + transition.after.rank + " · балл " + signed.format(transition.after.score) + ".";
  byId("transition-contributions").replaceChildren(...transition.after.contributions.map((part) => {
    const feature = part.feature ? " · «" + part.feature.title + "»" : "";
    return node("li", part.label + " " + signed.format(part.value) + feature);
  }));
  sourceLinks("stage3-sources", sources, "stage3");
}

function renderTaxonomy(taxonomy, sources) {
  const rows = [];
  for (const [key, dataset] of Object.entries(taxonomy)) {
    const label = key === "legacy_test" ? "Исходный test" : "Holdout Stage 3";
    for (const [variant, metrics] of Object.entries(dataset.variants)) {
      rows.push([label + " · " + dataset.games, taxonomyNames[variant], number(metrics.precision),
        number(metrics.recall), number(metrics.f1)]);
    }
  }
  table("stage4-taxonomy", rows);
  sourceLinks("taxonomy-sources", sources, "taxonomy");
}

function initStage4(datasets, sources) {
  const datasetSelect = byId("benchmark-dataset");
  const checkpoint = byId("benchmark-checkpoint");
  const replay = byId("benchmark-replay");
  const profile = byId("replay-profile");
  const step = byId("replay-step");
  const policy = byId("replay-policy");
  const dataset = () => datasets.find((item) => item.id === datasetSelect.value);

  function renderReplay() {
    if (!replay.open) return;
    const data = dataset();
    const row = data.replay[profile.value][policy.value][Number(step.value) - 1];
    byId("replay-note").textContent = "Записанный прогон · симулированные ответы · seed " + data.replay_seed + ".";
    byId("replay-game").textContent = gameName(data.games[row.query_game]);
    byId("replay-feedback").textContent = row.reaction === "like"
      ? "Ответ симулятора — «Интересно»." : "Ответ симулятора — «Неинтересно».";
    byId("replay-metrics").textContent = "Holdout после реакции · P@5 " + number(row.precision_at_5)
      + " · NDCG@5 " + number(row.ndcg_at_5) + ".";
    const selection = row.selection;
    const details = [];
    if (selection) {
      const priority = policy.value === "diversity" ? "Расстояние до ближайшей показанной игры" : "Расхождение комитета";
      details.push(priority + " — " + number(selection.mode_value));
      details.push("Балл M6 — " + number(selection.score) + " · порог — " + number(selection.relevance_floor)
        + " · допустимых кандидатов — " + selection.gated_candidates);
      if (selection.committee) {
        details.push(Object.entries(selection.committee).map(([key, value]) => (
          (committeeNames[key] ?? key) + " " + signed.format(value)
        )).join(" · "));
      }
    } else {
      details.push("Первый лайк общий для всех стратегий.");
    }
    byId("replay-selection").replaceChildren(...details.map((text) => node("li", text)));
    byId("replay-top").textContent = "Top‑5 holdout · " + row.top_5.map((id) => data.games[id].title).join(", ") + ".";
  }

  function renderTables() {
    const data = dataset();
    const count = Number(checkpoint.value);
    byId("stage4-sample").textContent = data.game_count + " игр · " + data.profile_count + " профилей · "
      + data.holdout_count + " кандидатов holdout. Качество всех стратегий измерено моделью " + data.base_model + ".";
    const summaries = new Map(data.learning_speed.map((row) => [row.policy, row]));
    table("stage4-policies", data.active_summary.filter((row) => row.interactions === count).map((row) => {
      const summary = summaries.get(row.policy);
      return [strategyNames[row.policy], number(row.ndcg_at_5), number(row.precision_at_5),
        number(summary.mean_ndcg_first_10), number(summary.query_latency_ms)];
    }));
    table("stage4-models", data.fixed_summary.filter((row) => row.interactions === count).map((row) => [
      row.model + " · " + modelNames[row.model], number(row.precision_at_5), number(row.recall_at_5),
      number(row.ndcg_at_5), number(row.ranking_latency_ms),
    ]));
    sourceLinks("stage4-sources", sources, data.game_count === 32 ? "base" : "extended");
  }

  function changeDataset() {
    const data = dataset();
    options("benchmark-checkpoint", data.checkpoints.map((count) => [count, String(count)]), checkpoint.value || 10);
    options("replay-profile", Object.keys(data.replay).map((id) => [id, profileNames[id] ?? id]), profile.value);
    const steps = data.replay[profile.value][policy.value].map((row) => [row.interactions, String(row.interactions)]);
    options("replay-step", steps, step.value || 2);
    renderTables();
    renderReplay();
  }

  options("benchmark-dataset", datasets.map((item) => [item.id, "Синтетический набор · " + item.game_count + " игр"]), datasets.at(-1).id);
  datasetSelect.addEventListener("change", changeDataset);
  checkpoint.addEventListener("change", renderTables);
  replay.addEventListener("toggle", renderReplay);
  for (const control of [profile, step, policy]) control.addEventListener("change", renderReplay);
  changeDataset();
}

async function load() {
  try {
    const response = await fetch("/api/research/benchmarks");
    if (!response.ok) throw new Error("Снимок экспериментов недоступен.");
    const bundle = await response.json();
    if (bundle.schema_version !== 1 || !bundle.synthetic || !bundle.simulated_reactions) {
      throw new Error("Формат опубликованных экспериментов неизвестен.");
    }
    renderStage3(bundle.stage3, bundle.sources);
    initStage4(bundle.stage4, bundle.sources);
    renderTaxonomy(bundle.taxonomy, bundle.sources);
    byId("benchmark-content").hidden = false;
    byId("benchmark-status").hidden = true;
  } catch (error) {
    byId("benchmark-status").textContent = error.message || "Не удалось показать результаты.";
  }
}

load();
