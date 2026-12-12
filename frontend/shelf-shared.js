export const byId = (id) => document.getElementById(id);
export const profileKey = "reco.product.profile";
export const sessionKey = "reco.carousel.session";
export const uuid = () => [...crypto.getRandomValues(new Uint8Array(16))]
  .map((byte) => byte.toString(16).padStart(2, "0")).join("");

export function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

export async function request(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    headers: options.body ? { "Content-Type": "application/json" } : undefined,
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  if (!response.ok) {
    const error = new Error("Не удалось загрузить данные. Попробуйте ещё раз.");
    error.status = response.status;
    const body = await response.json().catch(() => null);
    if (typeof body?.detail === "string") error.message = body.detail;
    throw error;
  }
  return response.status === 204 ? null : response.json();
}

export const number = (value) => Number.isFinite(value)
  ? new Intl.NumberFormat("ru", { maximumFractionDigits: 3 }).format(value) : "—";

export function gameReasons(item, concise = true) {
  const details = element("details", "", "why");
  const summary = element("summary", "Почему эта игра?");
  const positive = (Array.isArray(item.contributions) ? item.contributions : [])
    .filter((part) => part.value > 0).sort((a, b) => b.value - a.value);
  const named = positive.slice(0, 3).map((part) => concise
    ? (part.feature?.title ? `${part.label} · ${part.feature.title}` : part.label)
    : `${part.label}${part.feature?.title ? " · " + part.feature.title : ""} ${number(part.value)}`);
  if (!named.length && Array.isArray(item.reasons)) named.push(...item.reasons.slice(0, 2));
  if (!named.length) named.push("Порядок определён доступными характеристиками подборки.");
  const list = element("ul");
  for (const reason of new Set(named)) list.append(element("li", reason));
  details.append(summary, list);
  return details;
}
