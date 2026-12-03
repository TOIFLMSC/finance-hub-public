"use strict";

const main = document.querySelector("main");
const nav = document.getElementById("topnav");
const sidebar = document.getElementById("sidebar");
const privacy = document.getElementById("privacy");
const modal = document.getElementById("modal");
const notice = document.getElementById("notice");
const rubles = new Intl.NumberFormat("ru-RU", { style: "currency", currency: "RUB", maximumFractionDigits: 0 });
const decimal = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
const colors = ["#6d53c2", "#299782", "#a989dc", "#d8a363", "#6e8cbd", "#9e9dae"];
const state = {
  hide: false, sort: "value", layout: "tiles", investRange: "month", expenseRange: "nov",
  expenseAccount: "all", expensesView: "categories", spendKind: "expenses", payoutMode: "received",
  structureMode: "kind", assetClass: "all", investKind: "all", showBenchmark: false, sourceArea: "invest",
  decisions: {}, expenseOverrides: {}, reconsider: {},
};
const investmentTabs = [
  ["summary", "Обзор"], ["assets", "Активы"], ["structure", "Структура"], ["growth", "Рост"],
  ["income", "Выплаты"], ["journal", "Операции"], ["report", "Отчёт"], ["bonds", "Облигации"], ["metrics", "Метрики"],
];
const expensePages = [
  ["spend", "Обзор трат", "▦"], ["spend/analytics", "Аналитика", "▥"],
  ["spend/journal", "Операции", "≡"], ["spend/subscriptions", "Подписки", "↻"],
];
const expensePeriods = [["nov", "Ноябрь 2026"], ["oct", "Октябрь 2026"], ["year", "С начала года"]];
const investPeriods = [["week", "7 дней"], ["month", "1 месяц"], ["quarter", "3 месяца"], ["year", "С начала года"]];
const payoutLabels = { received: "Получено", announced: "Объявлено", estimate: "Прогноз" };
const decisionLabels = {
  auto: ["Определено ИИ", "info"], manual: ["Подтверждено", "ok"], review: ["На согласование", "warn"],
  regular: ["Другой регулярный платёж", "info"], oneoff: ["Разовая покупка", "info"], cancelled: ["Отменена владельцем", "warn"],
};
let chartTasks = [];
let chartObserver;
let noticeTimer;

const sum = (data, key = "value") => data.reduce((total, row) => total + (row[key] || 0), 0);
const currency = (value, signed = false) => state.hide ? "••••" : `${signed && value > 0 ? "+" : ""}${rubles.format(value)}`;
const percentage = (v, signed = false) => state.hide ? "••" : `${signed && v > 0 ? "+" : ""}${decimal.format(v)}%`;
const tone = (value) => value === 0 ? "" : value > 0 ? "positive" : "negative";
const portfolioName = (id) => portfolioExamples.find((item) => item.id === id)?.name || "Все портфели";
const categoryName = (id) => expenseCategories.find(([value]) => value === id)?.[1] || "Вне расходов";
const cardName = (id) => expenseCards.find(([value]) => value === id)?.[1] || "Все счета";
const dayLabel = (value) => new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short", timeZone: "UTC" }).format(new Date(value)).replace(".", "");
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const pill = (text, flavor = "") => `<span class="chip ${flavor}">${esc(text)}</span>`;
const money = (amount, signed = false, colored = false) => `<span class="amount ${colored ? tone(amount) : ""}">${currency(amount, signed)}</span>`;
const current = (on) => on ? ' aria-current="page"' : "";
const stateButton = (key, value, label, css = "quiet-button") => `<button type="button" class="${css}" data-state="${key}" data-value="${value}">${label}</button>`;
const setDecision = (id, status) => { state.decisions[id] = status; };
const portfolioValue = (id) => sum(scoped(positions, id));
const scoped = (records, id) => id === "all" ? records : records.filter((row) => row.account === id);
const demoDate = "2026-12-02";
const forPortfolio = (id) => id === "all" ? portfolioExamples : portfolioExamples.filter((item) => item.id === id);
const historyStart = (id) => forPortfolio(id).map((item) => item.historyStart).sort().at(-1);
const investmentPath = (id, tab = "summary") => `#invest${id === "all" && tab === "summary" ? "" : `/${id}`}${tab === "summary" ? "" : `/${tab}`}`;
const journalPath = (key, value) => `#spend/journal/${key}/${encodeURIComponent(value)}`;

function valuationAt(id, date, factor) {
  if (date < historyStart(id)) return null;
  if (date === demoDate) return portfolioValue(id);
  if (date === "2026-12-01") return portfolioValue(id) - sum(forPortfolio(id), "day");
  if (datedValuations[date]) return forPortfolio(id).reduce((total, item) => total + datedValuations[date][item.id], 0);
  return Math.round(portfolioValue(id) * factor);
}

function portfolioFlows(id, start, end) {
  const events = scoped(investmentEvents, id).filter((event) => event.date > start && event.date <= end);
  return {
    external: sum(events.filter((event) => ["Пополнение", "Вывод"].includes(event.kind))),
    transfers: sum(events.filter((event) => event.kind === "Перевод")),
  };
}

function select(key, label, options) {
  return `<label class="control">${esc(label)} <select data-select="${key}" aria-label="${esc(label)}">${options.map(([value, title]) => `<option value="${esc(value)}"${value === state[key] ? " selected" : ""}>${esc(title)}</option>`).join("")}</select></label>`;
}

function segments(key, label, options) {
  return `<div class="seg" role="group" aria-label="${esc(label)}">${options.map(([value, title]) => `<button type="button" data-state="${key}" data-value="${value}" aria-pressed="${state[key] === value}">${esc(title)}</button>`).join("")}</div>`;
}

function pageHeading(title, description, controls = "") {
  return `<div class="heading"><div><h1>${esc(title)}</h1>${description ? `<p>${esc(description)}</p>` : ""}</div>${controls}</div>`;
}

function cardHeading(title, caption = "", right = "") {
  return `<div class="card-header"><div><h2>${esc(title)}</h2>${caption ? `<p>${esc(caption)}</p>` : ""}</div>${right}</div>`;
}

function metrics(items) {
  return `<div class="summary-grid">${items.map(([label, value, note]) => `<article class="card metric"><span class="metric-label">${esc(label)}</span><strong class="metric-value${value === "—" ? " wrap" : ""}">${value}</strong><span class="secondary small">${esc(note)}</span></article>`).join("")}</div>`;
}

function empty(title, reason, action = "") {
  return `<div class="card empty"><h2>${esc(title)}</h2><p>${esc(reason)}</p>${action}</div>`;
}

function table(cols, body, foot = "") {
  const headers = cols.map(([label, css]) => `<th scope="col" class="${css || ""}">${esc(label)}</th>`).join("");
  const content = body.map((row) => `<tr>${row.map((v, index) => `<td class="${cols[index][1] || ""}">${v}</td>`).join("")}</tr>`).join("");
  return `<div class="table-clip"><table><thead><tr>${headers}</tr></thead><tbody>${content}</tbody></table></div>${foot ? `<div class="table-foot">${esc(foot)}</div>` : ""}`;
}

function donut(rows, totalLabel, subLabel) {
  const amount = sum(rows) || 1;
  let start = 0;
  const stops = rows.map((row, index) => {
    const end = start + row.value / amount * 100;
    const stop = `${row.color || colors[index % colors.length]} ${start}% ${end}%`;
    start = end;
    return stop;
  });
  return `<div class="donut-wrap"><div class="donut" aria-hidden="true" style="background:conic-gradient(${stops.length ? stops.join(",") : "#eeedf5 0 100%"})"><div class="donut-core"><strong>${esc(totalLabel)}</strong><span class="small muted">${esc(subLabel)}</span></div></div>
    <ul class="share-list">${rows.map((row, index) => `<li><i class="swatch" style="--swatch:${row.color || colors[index % colors.length]}"></i><span>${esc(row.name)}</span><strong>${percentage(row.value / amount * 100)}</strong></li>`).join("")}</ul></div>`;
}

function barList(rows, pathFor = null, visibleCount = rows.length) {
  const max = Math.max(1, ...rows.map((item) => item.value));
  return `<ul class="barlist">${rows.slice(0, visibleCount).map((item, i) => {
    const inner = `<span class="bar-row"><strong>${esc(item.name)}</strong><span class="bar-value">${money(item.value)}</span></span><span class="bar-rail" aria-hidden="true"><i class="bar-fill" style="--width:${Math.max(0, item.value / max * 100)}%;--swatch:${item.color || colors[i % colors.length]}"></i></span>`;
    return `<li>${pathFor ? `<a href="${esc(pathFor(item))}">${inner}</a>` : `<span class="bar-static">${inner}</span>`}</li>`;
  }).join("")}</ul>`;
}

function chart(dataset) {
  const id = `chart-${chartTasks.length}`;
  chartTasks.push({ ...dataset, id });
  const legend = dataset.lines.map((line, index) => `<span><i style="--swatch:${line.color || colors[index]}" class="${line.dashed ? "dashed" : ""}"></i>${esc(line.name)}</span>`).join("");
  return `<figure class="linechart" id="${id}" aria-label="${esc(dataset.title)}"><div class="chart-body"><canvas aria-hidden="true"></canvas><span class="chart-label" aria-hidden="true" hidden></span><div class="chart-points"></div></div><figcaption class="chart-legend">${legend}</figcaption></figure>`;
}

function drawChart(figure, config) {
  const canvas = figure.querySelector("canvas");
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  const margin = { left: 52, right: 17, top: 14, bottom: 27 };
  const plotW = width - margin.left - margin.right;
  const plotH = height - margin.top - margin.bottom;
  const values = config.lines.flatMap((line) => line.values).filter(Number.isFinite);
  const low = config.expenses ? Math.min(0, Math.min(...values) * 1.08) : Math.max(0, Math.min(...values) * .93);
  const high = Math.max(low + 1, Math.max(...values) * 1.08);
  const span = high - low;
  const left = (index) => margin.left + (plotW * index) / Math.max(config.labels.length - 1, 1);
  const top = (value) => margin.top + plotH * (1 - (value - low) / span);
  const tick = (value) => state.hide ? "••" : value >= 1000000 ? `${decimal.format(Math.round(value / 10000) / 100)} млн` : `${Math.round(value / 1000)} тыс.`;
  ctx.font = "11px Segoe UI, sans-serif";
  ctx.textAlign = "right";
  ctx.fillStyle = "#64697f";
  ctx.strokeStyle = "#e8e9f0";
  for (let n = 0; n <= 4; n += 1) {
    const y = margin.top + (plotH * n) / 4;
    ctx.beginPath();
    ctx.moveTo(margin.left, y);
    ctx.lineTo(width - margin.right, y);
    ctx.stroke();
    ctx.fillText(tick(high - (span * n) / 4), margin.left - 7, y + 4);
  }
  ctx.textAlign = "center";
  config.labels.forEach((label, index) => {
    if (width > 460 || index % 2 === 0 || index === config.labels.length - 1) {
      const halfLabel = ctx.measureText(label).width / 2 + 2;
      ctx.fillText(label, Math.min(width - halfLabel, Math.max(halfLabel, left(index))), height - 7);
    }
  });
  config.lines.forEach((line, index) => {
    const color = line.color || colors[index];
    if (index === 0 && !state.hide) {
      const gradient = ctx.createLinearGradient(0, margin.top, 0, height - margin.bottom);
      gradient.addColorStop(0, `${color}30`);
      gradient.addColorStop(1, `${color}03`);
      ctx.fillStyle = gradient;
      ctx.beginPath();
      ctx.moveTo(left(0), height - margin.bottom);
      line.values.forEach((value, i) => ctx.lineTo(left(i), top(value ?? low)));
      ctx.lineTo(left(line.values.length - 1), height - margin.bottom);
      ctx.closePath();
      if (line.values.every(Number.isFinite)) ctx.fill();
    }
    ctx.strokeStyle = color;
    ctx.lineWidth = index === 0 ? 2.3 : 1.5;
    ctx.setLineDash(line.dashed ? [5, 5] : []);
    ctx.beginPath();
    let drawing = false;
    line.values.forEach((value, offset) => {
      if (!Number.isFinite(value)) drawing = false;
      else if (!drawing) {
        ctx.moveTo(left(offset), top(value));
        drawing = true;
      } else ctx.lineTo(left(offset), top(value));
    });
    ctx.stroke();
    ctx.setLineDash([]);
    line.values.forEach((value, offset) => {
      if (!Number.isFinite(value)) return;
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(left(offset), top(value), index === 0 ? 2.3 : 1.5, 0, Math.PI * 2);
      ctx.fill();
    });
  });
  const points = figure.querySelector(".chart-points");
  const tooltip = figure.querySelector(".chart-label");
  points.innerHTML = "";
  config.lines[0].values.forEach((value, index) => {
    if (!Number.isFinite(value)) return;
    const point = document.createElement("button");
    point.type = "button";
    point.className = "chart-point";
    point.style.left = `${left(index)}px`;
    point.style.top = `${top(value)}px`;
    const label = [config.labels[index], currency(value), ...(config.pointDetails?.(index) ?? [])].join(" · ");
    point.setAttribute("aria-label", `${label}${config.onPoint ? ", открыть операции" : ""}`);
    const showPoint = () => {
      tooltip.textContent = label;
      tooltip.style.top = `${top(value)}px`;
      tooltip.hidden = false;
      const halfTooltip = tooltip.offsetWidth / 2 + 3;
      tooltip.style.left = `${Math.min(width - halfTooltip, Math.max(halfTooltip, left(index)))}px`;
    };
    point.addEventListener("mouseenter", showPoint);
    point.addEventListener("focus", showPoint);
    point.addEventListener("mouseleave", () => { tooltip.hidden = true; });
    point.addEventListener("blur", () => { tooltip.hidden = true; });
    point.addEventListener("click", () => config.onPoint ? config.onPoint(index) : showPoint());
    points.append(point);
  });
}

function fundGroups(id, groupBy = "kind") {
  const grouped = new Map();
  for (const position of scoped(positions, id)) {
    const key = position[groupBy];
    grouped.set(key, (grouped.get(key) || 0) + position.value);
  }
  return [...grouped].map(([name, value]) => ({ name, value })).sort((left, right) => right.value - left.value);
}

function hero() {
  const value = portfolioValue("all");
  const latest = sum(portfolioExamples, "day");
  const sharedStart = historyStart("all");
  const gainForSharedPeriod = value - valuationAt("all", sharedStart) - portfolioFlows("all", sharedStart, demoDate).external;
  return `<section class="hero" aria-label="Общая сводка всех портфелей"><div><div class="hero-heading"><strong>Все портфели</strong><span class="hero-caption"><i class="dot" style="--swatch:#8be2bd"></i>3 счёта · оценка в ₽</span></div><strong class="hero-number primary amount">${currency(value)}</strong><span class="hero-caption">Снимок 2 дек, 15:05 МСК</span></div>
  <div><span class="hero-metric">Изменение за день</span><strong class="hero-number amount positive">${currency(latest, true)}</strong><span class="hero-caption">${percentage(latest / (value - latest) * 100, true)} к последней оценке</span></div>
  <div><span class="hero-metric">Прибыль за доступный период</span><strong class="hero-number amount ${tone(gainForSharedPeriod)}">${currency(gainForSharedPeriod, true)}</strong><span class="hero-caption">${dayLabel(sharedStart)} — ${dayLabel(demoDate)} · общий охват</span></div>
  <div><span class="hero-metric">Получено выплат</span><strong class="hero-number amount neutral">${currency(sum(portfolioExamples, "income"))}</strong><span class="hero-caption">С начала 2026 года</span></div></section>`;
}

function scopeControls(id) {
  return `<div class="filters"><label class="control">Портфель <select data-scope="${id}" aria-label="Портфель аналитики">${[["all", "Все портфели"], ...portfolioExamples.map((item) => [item.id, item.name])].map(([key, name]) => `<option value="${key}"${id === key ? " selected" : ""}>${esc(name)}</option>`).join("")}</select></label></div>`;
}

function portfolioCards() {
  const portfolios = [...portfolioExamples].sort((left, right) => {
    if (state.sort === "name") return left.name.localeCompare(right.name, "ru");
    if (state.sort === "day") return right.day - left.day;
    return portfolioValue(right.id) - portfolioValue(left.id);
  });
  const tools = `<div class="filters">${select("sort", "Сортировка", [["value", "По стоимости"], ["name", "По названию"], ["day", "По изменению за день"]])}${segments("layout", "Вид портфелей", [["tiles", "Плитки"], ["table", "Таблица"]])}</div>`;
  const cards = state.layout === "tiles" ? `<div class="portfolio-grid">${portfolios.map((item) => `<a class="portfolio" href="${investmentPath(item.id)}"><div class="portfolio-meta"><span class="portfolio-mark" style="--mark-bg:${item.tint};--mark-ink:${item.color}" aria-hidden="true">${item.mark}</span><div><strong class="portfolio-name">${esc(item.name)}</strong><span class="muted small">${esc(item.account)}</span></div></div><strong class="portfolio-balance amount">${currency(portfolioValue(item.id))}</strong><div class="portfolio-bottom"><span class="muted small">За день</span><strong>${money(item.day, true, true)}</strong></div></a>`).join("")}</div>` : `<article class="card table-card">${table([["Портфель"], ["Тип счёта"], ["Стоимость", "numeric"], ["За день", "numeric"], ["Прибыль", "numeric"]], portfolios.map((item) => [`<a class="text-link" href="${investmentPath(item.id)}">${esc(item.name)} ↗</a>`, esc(item.account), money(portfolioValue(item.id)), money(item.day, true, true), money(item.profit, true, true)]))}</article>`;
  return `<section><div class="section-heading"><div><h2>Портфели</h2><p>Выбери портфель для детализации</p></div>${tools}</div>${cards}<div class="archive-link"><a class="text-link" href="#invest/archive">Архивный счёт · ИИС до закрытия →</a>${pill("Закрыт")}</div></section>`;
}

function growthChart(id, detailed = false) {
  const catalog = {
    week: [["2026-11-26", "2026-11-27", "2026-11-28", "2026-11-29", "2026-11-30", "2026-12-01", demoDate], [.968, .976, .978, .986]],
    month: [["2026-11-02", "2026-11-07", "2026-11-12", "2026-11-17", "2026-11-22", "2026-11-27", demoDate], [.945, .953, .951, .963, .958, .976]],
    quarter: [["2026-09-01", "2026-09-15", "2026-10-01", "2026-10-04", "2026-10-31", "2026-11-15", demoDate], [.765, .804, .79, null, null, .948]],
    year: [["2026-01-01", "2026-03-01", "2026-05-01", "2026-07-01", "2026-09-01", "2026-10-04", "2026-10-31", demoDate], [.542, .62, .69, .738, .765]],
  };
  const [dates, factors] = catalog[state.investRange];
  const labels = dates.map(dayLabel);
  const series = dates.map((date, index) => valuationAt(id, date, factors[index]));
  const first = series.findIndex(Number.isFinite);
  const incomplete = first > 0;
  const flows = dates.map((date, index) => {
    if (index < first) return null;
    const { external, transfers } = portfolioFlows(id, dates[first], date);
    return external + transfers;
  });
  const lines = [{ name: id === "all" ? "Все портфели" : portfolioName(id), values: series }];
  const benchmark = state.showBenchmark && detailed
    ? series.map((value, index) => Number.isFinite(value) ? Math.round(series[first] * (1 + (index - first) * .008) + flows[index]) : null)
    : null;
  if (benchmark) lines.push({ name: "MCFTR · демонстрационное сравнение", dashed: true, values: benchmark });
  const periods = segments("investRange", "Период истории", investPeriods);
  const comparison = detailed ? stateButton("showBenchmark", !state.showBenchmark, state.showBenchmark ? "Убрать бенчмарк" : "Показать бенчмарк") : "";
  const pointDetails = detailed ? (index) => ["В охвате", ...(benchmark ? [`MCFTR ${currency(benchmark[index])}`] : [])] : undefined;
  const valuationChart = chart({ title: "Динамика стоимости портфеля", labels, lines, pointDetails });
  const flowChart = detailed ? `<section class="section">${cardHeading("Чистый внешний поток", "Накопительно с первой точки в охвате, ₽")}${chart({ title: "Чистый внешний поток портфеля", labels, lines: [{ name: "Вводы минус выводы", values: flows, color: "#299782" }], expenses: true })}</section>` : "";
  return `<article class="card">${cardHeading("Динамика стоимости", "Оценка на конец дня, ₽", periods)}${incomplete ? '<p class="banner neutral">Первые даты недоступны. На графике оставлен пробел.</p>' : ""}${valuationChart}${detailed ? `<div class="linkrow"><span class="small muted">Обозначения и охват доступны на точках графика</span>${comparison}</div>${flowChart}` : `<div class="linkrow"><span class="small muted">По выбранным снимкам Т‑Инвестиций</span><a class="text-link" href="${investmentPath(id, "growth")}">Открыть динамику →</a></div>`}</article>`;
}

function structureCard(id) {
  const groups = fundGroups(id);
  return `<article class="card">${cardHeading("Состав", "Доли в текущей стоимости")}${donut(groups, `${groups.length}`, "класса")}
  <div class="linkrow"><span class="small muted">Включая остаток денег</span><a class="text-link" href="${investmentPath(id, "structure")}">Вся структура →</a></div></article>`;
}

function recentPayouts(id) {
  const upcoming = scoped(payouts, id).filter((row) => row.status === "announced").sort((a, b) => a.date.localeCompare(b.date));
  return `<article class="card">${cardHeading("Ближайшие выплаты", "Объявленные события", `<a href="${investmentPath(id, "income")}" class="text-link">К выплатам →</a>`)}<ul class="activity-list">${upcoming.map((row) => `<li><div><strong>${esc(row.title)}</strong><p class="small muted">${esc(row.kind)} · ${dayLabel(row.date)}</p></div><strong>${money(row.value)}</strong></li>`).join("")}</ul></article>`;
}

function detailedReport(id) {
  const opening = valuationAt(id, "2026-10-31");
  const final = valuationAt(id, "2026-11-30");
  const { external, transfers } = portfolioFlows(id, "2026-10-31", "2026-11-30");
  const profit = final - opening - external - transfers;
  const rows = [["Стоимость на 31 октября", opening], ["Пополнения и выводы", external], ["Переводы между своими счетами", transfers], ["Финансовый результат периода", profit], ["Стоимость на 30 ноября", final]];
  return `<article class="card table-card">${cardHeading("Отчёт за период", "Ноябрь 2026 · контроль стоимости и денежных потоков")}${table([["Показатель"], ["Значение", "numeric"]], rows.map(([name, value]) => [esc(name), money(value)]), "В совокупной сводке парный перевод между своими счетами даёт нулевой денежный поток.")}</article>`;
}

function assetTable(id) {
  const types = [...new Set(scoped(positions, id).map((row) => row.kind))];
  const records = scoped(positions, id).filter((row) => state.assetClass === "all" || state.assetClass === row.kind);
  if (!records.length) return empty("Нет позиций этого класса", "Выбери другой класс активов.", stateButton("assetClass", "all", "Сбросить фильтр"));
  const caption = select("assetClass", "Класс", [["all", "Все активы"], ...types.map((type) => [type, type])]);
  return `<article class="card table-card">${cardHeading("Позиции", "Последний снимок в рублях", caption)}${table([["Актив"], ["Класс"], ["Количество", "numeric"], ["Стоимость", "numeric"], ["За день", "numeric"]], records.map((row) => [`<button class="table-link" data-asset="${row.id}">${esc(row.name)}</button><span class="muted small">${row.ticker}${id === "all" ? ` · ${esc(portfolioName(row.account))}` : ""}</span>`, esc(row.kind), state.hide ? "••" : decimal.format(row.units), money(row.value), money(row.day, true, true)]), `${records.length} позиций в выборке`)}</article>`;
}

function investmentJournal(id) {
  const events = scoped(investmentEvents, id);
  const filtered = events.filter((event) => state.investKind === "all" || event.kind === state.investKind);
  const options = [["all", "Все типы"], ...[...new Set(events.map((event) => event.kind))].map((kind) => [kind, kind])];
  return `<article class="card table-card">${cardHeading("Журнал операций", "Сделки, выплаты, комиссии и денежные потоки", select("investKind", "Тип", options))}${table([["Дата"], ["Операция"], ["Портфель"], ["Состояние"], ["Движение", "numeric"]], filtered.map((row) => [dayLabel(row.date), `<button class="table-link" data-invest-event="${row.id}">${esc(row.kind)}</button><span class="muted small">${esc(row.title)}</span>`, esc(portfolioName(row.account)), pill(row.status), money(row.value, true, true)]), `${filtered.length} записей · ноябрь 2026`)}</article>`;
}

function investmentIncome(id) {
  const records = scoped(payouts, id).filter((row) => row.status === state.payoutMode).sort((a, b) => a.date.localeCompare(b.date));
  const modes = segments("payoutMode", "Вид выплаты", Object.entries(payoutLabels));
  const area = `<div class="section-heading"><div><h2>${esc(payoutLabels[state.payoutMode])}</h2><p>${state.payoutMode === "received" ? "Зачисления в журнале" : state.payoutMode === "announced" ? "Известные события эмитентов" : "Демонстрационная оценка будущих выплат"}</p></div>${modes}</div>`;
  if (!records.length) return area + empty("Нет выплат в выбранной выборке", "Можно переключить вид выплат или портфель.");
  return `${area}<article class="card table-card">${table([["Дата"], ["Эмитент"], ["Вид"], ["Состояние"], ["Сумма", "numeric"]], records.map((row) => [dayLabel(row.date), `<strong>${esc(row.title)}</strong>`, esc(row.kind), pill(payoutLabels[row.status], row.status === "received" ? "ok" : "info"), money(row.value)]), "Амортизация и погашение показываются отдельно от регулярного дохода.")}</article>`;
}

function investmentStructure(id) {
  const groups = fundGroups(id, state.structureMode);
  const controls = segments("structureMode", "Разрез структуры", [["kind", "Классы"], ["sector", "Секторы"], ["currency", "Валюты"]]);
  return `<div class="grid-2"><article class="card">${cardHeading("Распределение капитала", "По текущей стоимости, включая деньги", controls)}${barList(groups)}${state.structureMode === "sector" ? '<div class="linkrow"><span class="small muted">У фондов в примере нет данных о составе активов.</span></div>' : ""}</article><article class="card">${cardHeading("Доли в портфеле")}${donut(groups, `${groups.length}`, "групп")}</article></div>`;
}

function investmentBonds(id) {
  const bonds = scoped(positions, id).filter((item) => item.kind === "Облигации");
  if (!bonds.length) return empty("Облигаций в портфеле нет", "События появятся после добавления облигаций.");
  return `<div class="grid-2"><article class="card table-card">${cardHeading("Облигации", "Оценка и календарь событий")}${table([["Инструмент"], ["Количество", "numeric"], ["Оценка", "numeric"], ["Доходность к погашению", "numeric"]], bonds.map((item) => [esc(item.name), state.hide ? "••" : decimal.format(item.units), money(item.value), '<span class="muted" title="Нужны полные данные о будущих денежных потоках">—</span>']), "Расширенная доходность и дюрация запланированы на следующий этап.")}</article>${recentPayouts(id)}</div>`;
}

function investmentMetrics(id) {
  const partial = ["all", "reserve"].includes(id);
  return `${partial ? '<p class="banner">Часть исторических оценок недоступна. Для общего результата используется только подтверждённый диапазон.</p>' : ""}${metrics([["XIRR", "—", "Нужны подтверждённые внешние потоки"], ["TWR", "—", "Нужны оценки на границах подпериодов"], ["Волатильность", "—", "Следующий этап · ряд оценок"], ["Коэффициент Шарпа", "—", "Следующий этап · безрисковый ряд"]])}
  <article class="card section">${cardHeading("Данные для расчёта", "Диапазоны и источники видны отдельно по каждому счёту")}${table([["Данные"], ["Текущий статус"]], [["Последний снимок оценки", pill("Доступен", "ok")], ["Ряд дневных оценок", pill(partial ? "Частичный" : "Ограниченная выборка", "warn")], ["Денежные потоки", pill("Сверяются", "info")]])}</article>`;
}

function investmentView(id, tab) {
  if (id === "archive") return archiveView();
  const details = id !== "all";
  if (!details && tab === "summary") {
    return pageHeading("Инвестиции", "Стоимость, состав и движение всего капитала") + hero() + portfolioCards()
      + `<section class="section grid-2" aria-label="Аналитика всех портфелей">${growthChart(id)}${structureCard(id)}</section>`
      + `<section class="section">${recentPayouts(id)}</section>`;
  }
  const portfolio = portfolioExamples.find((item) => item.id === id);
  const tabs = `<nav class="tabs" aria-label="Аналитика портфеля">${investmentTabs.map(([key, label]) => `<a href="${investmentPath(id, key)}"${current(tab === key)}>${label}</a>`).join("")}</nav>`;
  const heading = `<a class="breadcrumb" href="#invest">← Все портфели</a>${pageHeading(details ? portfolio.name : "Аналитика портфелей", details ? `${portfolio.account} · Т‑Инвестиции` : "Совокупность уникальных брокерских счетов", scopeControls(id))}`;
  const partialBanner = portfolio?.partial ? `<p class="banner"><strong>Частичная история.</strong> Доступны оценки с ${dayLabel(portfolio.historyStart)} 2026 года. Текущий снимок учтён в общей стоимости. <a class="text-link" href="#sources/invest">Источники →</a></p>` : "";
  const content = {
    summary: () => `${metrics([["Стоимость портфеля", money(portfolioValue(id)), "Текущая оценка в ₽"], ["Изменение за день", money(portfolio.day, true, true), "К последней оценке"], ["Общая прибыль", money(portfolio.profit, true, true), "За доступную историю"], ["Получено выплат", money(portfolio.income), "С начала 2026 года"]])}
      <section class="grid-2 section">${growthChart(id)}${structureCard(id)}</section><section class="section">${recentPayouts(id)}</section>`,
    assets: () => assetTable(id), structure: () => investmentStructure(id), growth: () => growthChart(id, true),
    income: () => investmentIncome(id), journal: () => investmentJournal(id), report: () => detailedReport(id),
    bonds: () => investmentBonds(id), metrics: () => investmentMetrics(id),
  };
  return `${hero()}${heading}${partialBanner}${tabs}${content[tab]()}`;
}

function archiveView() {
  const records = [["18 июля 2025", "Перенос бумаг", "На Основной портфель", "Сверенная пара"], ["18 июля 2025", "Закрытие счёта", "Брокер", "Закрыт"], ["9 июля 2025", "Купон", "Город Финанс 02", "Зачислен"]];
  return `${hero()}<a class="breadcrumb" href="#invest">← Все портфели</a>${pageHeading("ИИС до закрытия", "Архивный счёт · закрыт 18 июля 2025", pill("Архив"))}
  <p class="banner neutral">Счёт исключён из текущей оценки. Его операции доступны для сверки исторических денежных потоков.</p>
  <article class="card table-card">${cardHeading("Архив операций")}${table([["Дата"], ["Событие"], ["Описание"], ["Состояние"]], records.map(([date, name, detail, status]) => [date, `<strong>${esc(name)}</strong>`, detail, pill(status)]), "Перенос между своими счетами сверяется по обеим сторонам операции.")}</article>`;
}

function expenseControls() {
  return `<div class="filters">${select("expenseRange", "Период", expensePeriods)}${select("expenseAccount", "Счёт", [["all", "Все счета"], ...expenseCards])}</div>`;
}

function selectedExpenses(range = state.expenseRange, includeNonExpense = false) {
  const month = { nov: "11", oct: "10", sep: "09" }[range];
  return expenseEvents.filter((row) => {
    const included = (!month || row.date.slice(5, 7) === month) && (state.expenseAccount === "all" || row.account === state.expenseAccount);
    return included && (includeNonExpense || (row.kind !== "Перевод" && row.status === "Операция проведена"));
  }).map((row) => ({ ...row, category: state.expenseOverrides[row.id] ?? row.category }));
}

function expenseBanner() {
  return state.expenseRange === "year" ? '<p class="banner"><strong>Частичное покрытие.</strong> В демонстрационной истории есть операции с августа по ноябрь. Годовое сравнение скрыто. <a class="text-link" href="#sources/spend">Покрытие CSV →</a></p>' : "";
}

function expenseGroups(records, key) {
  const grouped = new Map();
  for (const row of records) grouped.set(row[key], (grouped.get(row[key]) || 0) + row.value);
  return [...grouped].map(([id, value]) => ({
    id, value, name: key === "category" ? categoryName(id) : id,
    color: key === "category" ? expenseCategories.find(([item]) => item === id)?.[2] : null,
  })).sort((left, right) => right.value - left.value);
}

function expenseMetrics(records) {
  const gross = sum(records.filter((row) => row.value > 0));
  const refunds = -sum(records.filter((row) => row.value < 0));
  const prior = sum(selectedExpenses(state.expenseRange === "oct" ? "sep" : "oct"));
  const change = prior && state.expenseRange !== "year" ? (gross - refunds - prior) / prior * 100 : null;
  return metrics([
    ["Чистые траты", money(gross - refunds), "Покупки за вычетом возвратов"], ["Списано", money(gross), "Проведённые покупки"],
    ["Возвраты", money(refunds), "По дате зачисления"], ["К предыдущему месяцу", change === null ? "—" : `<span class="${change > 0 ? "negative" : "positive"}">${percentage(change, true)}</span>`, change === null ? "Мало данных для сравнения" : "Сопоставимый период"],
  ]);
}

function expenseTrend(records) {
  const monthly = state.expenseRange === "year";
  const month = state.expenseRange === "oct" ? "окт" : "ноя";
  const labels = monthly ? ["авг", "сен", "окт", "ноя"] : ["1–5", "6–10", "11–15", "16–20", "21–25", "26–конец"];
  const groupIndex = (row) => monthly ? Number(row.date.slice(5, 7)) - 8 : Math.min(5, Math.floor((Number(row.date.slice(8)) - 1) / 5));
  const aggregate = (rows) => {
    return labels.map((_, index) => sum(rows.filter((row) => groupIndex(row) === index)));
  };
  const lines = [{ name: monthly ? "Чистые траты по месяцам" : "Выбранный месяц", values: aggregate(records) }];
  if (!monthly) lines.push({ name: "Прошлый месяц", dashed: true, values: aggregate(selectedExpenses(state.expenseRange === "oct" ? "sep" : "oct")), color: "#7a8aa7" });
  const series = chart({ title: "Динамика чистых трат", labels, lines, expenses: true,
    onPoint: (i) => { location.hash = journalPath("window", String(i)); } });
  return `<article class="card">${cardHeading("Динамика трат", monthly ? "Чистые траты по месяцам, ₽" : `Чистые траты по пятидневкам · ${month}, ₽`)}${series}
  <div class="linkrow"><span class="small muted">Выбери точку, чтобы открыть операции за этот интервал</span><a href="#spend/journal" class="text-link">К операциям →</a></div></article>`;
}

function expenseOverview() {
  const list = selectedExpenses();
  const grouped = expenseGroups(list, "category");
  const latest = [...list].sort((left, right) => right.date.localeCompare(left.date)).slice(0, 5);
  return `${pageHeading("Траты", "Личные расходы и возвраты по данным банковской выгрузки", expenseControls())}${expenseBanner()}${expenseMetrics(list)}
    <section class="grid-2 section">${expenseTrend(list)}<article class="card">${cardHeading("Крупнейшие категории", "Чистые расходы за период, ₽")}${barList(grouped, (item) => journalPath("category", item.id), 5)}<div class="linkrow"><a class="text-link" href="#spend/analytics">Вся аналитика →</a></div></article></section>
    <section class="section"><article class="card table-card">${cardHeading("Последние операции", "Покупки и возвраты", '<a href="#spend/journal" class="text-link">Все операции →</a>')}${expenseTable(latest)}</article></section>`;
}

function expenseAnalytics() {
  const records = selectedExpenses();
  const byCategory = state.expensesView === "categories";
  const key = byCategory ? "category" : "merchant";
  const groups = expenseGroups(records, key);
  const spending = records.filter((row) => row.value > 0);
  const grossByGroup = new Map(expenseGroups(spending, key).map((item) => [item.id, item.value]));
  const total = sum(spending);
  return `${pageHeading("Аналитика трат", "Распределение чистых расходов за выбранный период", expenseControls())}${expenseBanner()}
  <section class="grid-2"><article class="card table-card">${cardHeading(byCategory ? "По категориям" : "По получателям", "Нажми строку, чтобы увидеть операции", segments("expensesView", "Разрез трат", [["categories", "Категории"], ["merchants", "Получатели"]]))}${table([[byCategory ? "Категория" : "Получатель"], ["Чистые траты", "numeric"], ["Доля списаний", "numeric"]], groups.map((item) => [`<a href="${esc(journalPath(key, item.id))}" class="text-link">${esc(item.name)} →</a>`, money(item.value), total > 0 ? percentage((grossByGroup.get(item.id) || 0) / total * 100) : "—"]), "Доли рассчитаны от суммы покупок до вычета возвратов.")}</article>
  <article class="card">${cardHeading("Основные статьи", "Чистые расходы, ₽")}${barList(groups, (item) => journalPath(key, item.id), 6)}</article></section>`;
}

function expenseTable(records) {
  const cols = [["Дата"], ["Получатель"], ["Категория"], ["Счёт"], ["Состояние"], ["Сумма", "numeric"]];
  return table(cols, records.map((row) => {
    const status = row.status === "Отклонена" ? pill("Отклонена", "red") : row.kind === "Возврат" ? pill("Возврат", "ok") : pill(row.kind);
    const sumLabel = money(-row.value, true, row.kind === "Возврат");
    return [dayLabel(row.date), `<button class="table-link" data-expense-event="${row.id}">${esc(row.merchant)}</button>`, esc(categoryName(row.category)), esc(cardName(row.account)), status, sumLabel];
  }));
}

function expenseJournal(key, value) {
  const dateKey = (row) => state.expenseRange === "year" ? Number(row.date.slice(5, 7)) - 8 : Math.min(5, Math.floor((Number(row.date.slice(8)) - 1) / 5));
  const selected = selectedExpenses(state.expenseRange, state.spendKind === "all");
  const result = selected.filter((row) => key === "window" ? String(dateKey(row)) === value : key ? row[key] === value : true).sort((a, b) => b.date.localeCompare(a.date));
  const label = key === "category" ? categoryName(value) : key === "merchant" ? value : key === "window" ? "Интервал с графика" : null;
  const filterMode = segments("spendKind", "Движения в журнале", [["expenses", "Траты и возвраты"], ["all", "Все движения"]]);
  const clear = label ? `<p class="banner neutral"><strong>${esc(label)}</strong><a href="#spend/journal" class="text-link">Сбросить фильтр</a></p>` : "";
  const description = state.spendKind === "all" ? "Покупки, возвраты, переводы и отклонённые операции" : "Проведённые покупки и возвраты. Выбери запись, чтобы открыть подробности.";
  const content = result.length ? `<article class="card table-card">${cardHeading("Журнал", `${result.length} операций`, filterMode)}${expenseTable(result)}</article>` : `<div class="section-heading"><h2>Журнал</h2>${filterMode}</div>${empty("Операций не найдено", "Измени период, счёт или условие фильтра.", '<a href="#spend/journal" class="quiet-button">Все операции</a>')}`;
  return `${pageHeading("Операции по картам", description, expenseControls())}${expenseBanner()}${clear}${content}`;
}

const decisionOf = (item) => state.decisions[item.id] || item.status;
const awaitingReview = (item) => decisionOf(item) === "review";
const recurringOnly = (item) => ["manual", "auto"].includes(decisionOf(item));
const statusPill = (id) => pill(...decisionLabels[id]);

function subscriptionNav(page) {
  const tabs = [["", "Активные и кандидаты"], ["review", `На согласование · ${subscriptionExamples.filter(awaitingReview).length}`], ["calendar", "Календарь"]];
  return `<nav class="tabs" aria-label="Подписки">${tabs.map(([route, label]) => `<a${current(page === route)} href="#spend/subscriptions${route ? `/${route}` : ""}">${esc(label)}</a>`).join("")}</nav>`;
}

function subscriptionTable(items) {
  if (!items.length) return empty("Очередь согласования пуста", "Новые спорные серии появятся после следующего разбора.", '<a href="#spend/subscriptions" class="quiet-button">К подпискам</a>');
  return `<article class="card table-card">${table([["Серия"], ["Периодичность"], ["Разбор"], ["Последняя сумма", "numeric"]], items.map((item) => [`<a href="#spend/subscriptions/series/${item.id}" class="text-link">${esc(item.name)} →</a><span class="muted small">${esc(item.category)}</span>`, esc(item.cadence), `${statusPill(decisionOf(item))}${state.reconsider[item.id] && recurringOnly(item) ? ` ${pill("К пересмотру", "warn")}` : ""}`, money(item.amount)]))}</article>`;
}

function subscriptionCalendar() {
  const entries = subscriptionExamples.filter(recurringOnly);
  const dates = [...entries].sort((a, b) => a.day - b.day);
  const headers = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"].map((day) => `<div class="weekday">${day}</div>`).join("");
  const days = Array.from({ length: 35 }, (_, i) => {
    const date = i;
    if (date < 1 || date > 31) return '<div class="day blank" aria-hidden="true"></div>';
    const events = dates.filter((event) => event.day === date);
    return `<div class="day"><span>${date}</span>${events.map((event) => `<a href="#spend/subscriptions/series/${event.id}" title="${esc(event.name)}">${currency(event.amount)}</a>`).join("")}</div>`;
  }).join("");
  return `<section class="grid-2"><article class="card">${cardHeading("Декабрь 2026", "Даты ожидаемых платежей отмечены суммами")}<div class="calendar" aria-label="Календарь на декабрь 2026">${headers}${days}</div></article><article class="card">${cardHeading("Ожидается в декабре", "Подтверждённые или определённые серии")}<ul class="activity-list">${dates.map((item) => `<li><div><a href="#spend/subscriptions/series/${item.id}" class="text-link">${esc(item.name)}</a><p class="small muted">${item.day} дек · ${esc(item.cadence)}</p></div>${money(item.amount)}</li>`).join("")}</ul></article></section>`;
}

function subscriptionHome(page) {
  const recurring = subscriptionExamples.filter(recurringOnly);
  const annual = (rows) => sum(rows.map((row) => ({ value: row.cadence === "Раз в год" ? row.amount : row.amount * 12 })));
  const forecast = annual(recurring);
  const savings = annual(recurring.filter((row) => state.reconsider[row.id]));
  const metricsBlock = page ? "" : metrics([["Нагрузка в месяц", money(forecast / 12), "Включая месячный эквивалент годовых"], ["Прогноз на 12 месяцев", money(forecast), "По подтверждённым сериям"], ["Потенциальная экономия", money(savings), "Прогноз по сериям к пересмотру"], ["На согласование", `${subscriptionExamples.filter(awaitingReview).length}`, "Требуется решение владельца"]]);
  const content = page === "calendar" ? subscriptionCalendar() : subscriptionTable(page === "review" ? subscriptionExamples.filter(awaitingReview) : subscriptionExamples);
  return `${pageHeading("Подписки", "Повторяющиеся списания, годовой прогноз и спорные серии")} ${metricsBlock}<section class="section">${subscriptionNav(page)}${content}</section>`;
}

function subscriptionDetail(id) {
  const item = subscriptionExamples.find((series) => series.id === id);
  if (!item) return empty("Серия не найдена", "Выбери запись из списка.", '<a href="#spend/subscriptions" class="quiet-button">К подпискам</a>');
  const history = expenseEvents.filter((row) => row.merchant === item.name && row.kind === "Покупка" && row.status === "Операция проведена")
    .sort((a, b) => b.date.localeCompare(a.date));
  const yearly = item.cadence === "Раз в год";
  const status = decisionOf(item);
  const blank = yearly ? [["18 дек 2025", "Ручная запись", money(-item.amount)]] : [];
  const rows = history.map((row) => [dayLabel(row.date), esc(cardName(row.account)), money(-row.value)]);
  const decisionActions = [["manual", "Это подписка"], ["regular", "Другой регулярный платёж"], ["oneoff", "Разовая покупка"], ["review", "Оставить на проверке"]];
  if (recurringOnly(item)) decisionActions.push(["cancelled", "Отмечено как отменённое"]);
  const actions = decisionActions.map(([target, label]) => `<button type="button" class="${target === "manual" ? "primary-button" : "quiet-button"}" data-series="${id}" data-decision="${target}"${status === target ? " disabled" : ""}>${esc(label)}</button>`).join("");
  const reconsider = recurringOnly(item) ? `<button type="button" class="quiet-button" data-reconsider="${id}" aria-pressed="${Boolean(state.reconsider[id])}">${state.reconsider[id] ? "Снять отметку о пересмотре" : "Пометить к пересмотру"}</button>` : "";
  return `<a class="breadcrumb" href="#spend/subscriptions">← Подписки</a>${pageHeading(item.name, `${item.bankName} · ${item.cadence}`, statusPill(status))}
    <section class="grid-2 grid-even series-panels"><div>
      <article class="card">${cardHeading("Разбор серии")}
        <dl class="detail-grid"><dt>Предложенный тип</dt><dd>${esc(item.classification)}</dd><dt>Категория</dt><dd>${esc(item.category)}</dd><dt>Последняя сумма</dt><dd>${money(item.amount)}</dd><dt>Основание</dt><dd>${esc(item.evidence)}</dd></dl>
        <p class="linkrow">${esc(item.reason)}</p><p class="small muted">Демонстрация интерфейса разбора, без передачи банковских операций.</p>
      </article><article class="card">${cardHeading("Решение владельца", "Сохраняется при обновлении операций")}
        <div class="button-row">${actions}${reconsider}</div><p class="small muted">Отмена услуги выполняется у поставщика. Отметка здесь сохраняет дату решения.</p>
      </article></div><article class="card table-card">${cardHeading("История списаний")}${table([["Дата"], ["Источник"], ["Сумма", "numeric"]], rows.length ? rows : blank, yearly ? "Годовая сумма остаётся на дате продления." : "В журнале видны исходные операции.")}</article></section>`;
}

function sourcesView(area) {
  const source = area === "spend" ? "Траты" : "Инвестиции";
  const status = area === "spend" ? ["Отчёт Т‑Банка (CSV)", "2 декабря 2026, 15:00 МСК", "1 августа — 30 ноября 2026", "2 декабря, 16:00 МСК"] : ["Официальный Т‑Инвестиции API", "2 декабря 2026, 15:05 МСК", "По каждому счёту отдельно", "После обновления портфеля"];
  const rows = (area === "spend" ? [["Основная карта", "Данные актуальны", "ok"], ["Совместная карта", "Нужна авторизация", "warn"]] : portfolioExamples.map((item) => [item.name, item.partial ? "Частичная история" : "Снимок получен", item.partial ? "warn" : "ok"])).map(([name, label, tone]) => [esc(name), pill(label, tone)]);
  const warning = area === "spend" ? "Для следующей автоматической выгрузки понадобится действующая сессия Т‑Банка в Chrome. История и решения по подпискам остаются доступны." : "У одного портфеля доступны оценки только с октября. Общая текущая оценка включает все три счёта.";
  return `${pageHeading("Источники данных", source)}<p class="banner"><strong>Демонстрация состояния.</strong> ${esc(warning)}</p><div class="grid-2 grid-even"><article class="card source-card">${cardHeading("Последнее обновление")}
  <dl><dt>Источник</dt><dd>${esc(status[0])}</dd><dt>Последний успех</dt><dd>${esc(status[1])}</dd><dt>Охват</dt><dd>${esc(status[2])}</dd><dt>Следующая проверка</dt><dd>${esc(status[3])}</dd></dl></article><article class="card table-card">${cardHeading("Подключения")}${table([["Счёт"], ["Состояние"]], rows)}</article></div>`;
}

function parseRoute() {
  const [, rawArea, target, option, value] = location.hash.match(/^#([^/]+)(?:\/([^/]+))?(?:\/([^/]+))?(?:\/(.*))?$/) || [];
  if (rawArea === "spend") {
    let decoded = value;
    try { decoded = value ? decodeURIComponent(value) : undefined; } catch { decoded = undefined; }
    return { area: rawArea, target, option, value: decoded };
  }
  if (rawArea === "sources") return { area: target === "spend" ? "spend" : "invest", target: "sources" };
  const id = target === "archive" || portfolioExamples.some((item) => item.id === target) ? target : "all";
  const tab = investmentTabs.some(([key]) => key === option) ? option : "summary";
  return { area: "invest", id, tab };
}

function renderNav(route) {
  nav.innerHTML = `<a href="#invest"${current(route.area === "invest")}><span aria-hidden="true">⌁</span>Инвестиции</a><a href="#spend"${current(route.area === "spend")}><span aria-hidden="true">▤</span>Траты</a>`;
  const status = route.area === "invest" ? "Т‑Инвестиции API" : "Т‑Банк · CSV";
  const active = (path) => route.target !== "sources" && (path === route.target || (!path && !route.target));
  const investmentLinks = `<div class="side-group"><p class="side-label">Инвестиции</p><a class="side-link" href="#invest"${current(!route.target && route.id === "all" && route.tab === "summary")}><span class="glyph" aria-hidden="true">▦</span>Все портфели</a><a class="side-link" href="#invest/all/assets"${current(!route.target && route.id === "all" && route.tab !== "summary")}><span class="glyph" aria-hidden="true">▥</span>Аналитика</a><a class="side-link" href="#invest/archive"${current(route.id === "archive")}><span class="glyph" aria-hidden="true">◫</span>Архив</a></div>
  <div class="side-group"><p class="side-label">Мои портфели</p>${portfolioExamples.map((item) => `<a class="side-link" href="${investmentPath(item.id, route.id && route.id !== "all" ? route.tab : "summary")}"${current(route.id === item.id)}><span class="swatch" aria-hidden="true" style="--swatch:${item.color}"></span>${esc(item.name)}</a>`).join("")}</div>`;
  const expenseLinks = `<div class="side-group"><p class="side-label">Личные финансы</p>${expensePages.map(([path, label, icon]) => `<a class="side-link" href="#${path}"${current(active(path.split("/")[1]))}><span class="glyph" aria-hidden="true">${icon}</span>${esc(label)}</a>`).join("")}</div>`;
  const sources = `<div class="sidebar-foot"><a class="side-link" href="#sources/${route.area}"${current(route.target === "sources")}><span>Источники</span><span aria-hidden="true">↗</span></a><small><i class="dot" aria-hidden="true" style="--swatch:#51a78a"></i> ${status}</small></div>`;
  sidebar.innerHTML = (route.area === "invest" ? investmentLinks : expenseLinks) + sources;
}

function render(focus = false) {
  const route = parseRoute();
  chartObserver?.disconnect();
  chartTasks = [];
  renderNav(route);
  if (route.target === "sources") main.innerHTML = sourcesView(route.area);
  else if (route.area === "invest") main.innerHTML = investmentView(route.id, route.tab);
  else if (route.target === "subscriptions") main.innerHTML = route.option === "series" ? subscriptionDetail(route.value) : subscriptionHome(route.option || "");
  else if (route.target === "journal") main.innerHTML = expenseJournal(route.option, route.value);
  else if (route.target === "analytics") main.innerHTML = expenseAnalytics();
  else main.innerHTML = expenseOverview();
  document.title = `${main.querySelector("h1,h2")?.textContent || "Finance Hub"} · Finance Hub`;
  privacy.setAttribute("aria-pressed", String(state.hide));
  const privacyLabel = state.hide ? "Показать суммы" : "Скрыть суммы";
  privacy.setAttribute("aria-label", privacyLabel);
  privacy.title = privacyLabel;
  chartObserver = new ResizeObserver((entries) => entries.forEach(({ target }) => {
    const figure = target.closest("figure");
    const design = chartTasks.find((entry) => entry.id === figure.id);
    if (design) drawChart(figure, design);
  }));
  for (const entry of chartTasks) chartObserver.observe(document.querySelector(`#${entry.id} .chart-body`));
  if (focus) {
    window.scrollTo(0, 0);
    main.focus({ preventScroll: true });
  }
}

function notify(message) {
  clearTimeout(noticeTimer);
  notice.textContent = message;
  notice.classList.add("visible");
  noticeTimer = setTimeout(() => notice.classList.remove("visible"), 3200);
}

function detailModal(title, properties, extras = "") {
  document.getElementById("modal-title").textContent = title;
  const rows = properties.map(([label, value]) => `<dt>${esc(label)}</dt><dd>${value}</dd>`).join("");
  document.getElementById("modal-content").innerHTML = `<dl class="detail-grid">${rows}</dl>${extras}`;
  modal.showModal();
}

function openAsset(id) {
  const row = positions.find((position) => position.id === id);
  detailModal(row.name, [["Тикер", row.ticker], ["Портфель", esc(portfolioName(row.account))], ["Класс", esc(row.kind)], ["Количество", state.hide ? "••" : decimal.format(row.units)], ["Цена за инструмент", money(row.price)], ["Оценка позиции", money(row.value)], ["Изменение за день", money(row.day, true, true)]]);
}

function openInvestmentEvent(id) {
  const row = investmentEvents.find((event) => event.id === id);
  detailModal(row.kind, [["Описание", esc(row.title)], ["Дата", dayLabel(row.date)], ["Портфель", esc(portfolioName(row.account))], ["Состояние", esc(row.status)], ["Движение", money(row.value, true, true)], ["Источник", "Т‑Инвестиции API"]]);
}

function openExpenseEvent(id) {
  const row = expenseEvents.find((event) => event.id === id);
  const category = state.expenseOverrides[id] ?? row.category;
  const form = row.kind !== "Перевод" ? `<form class="linkrow" id="expense-category-form" data-record="${id}"><label for="category-select">Категория в Finance Hub</label><select class="control" id="category-select">${expenseCategories.map(([key, title]) => `<option${key === category ? " selected" : ""} value="${key}">${esc(title)}</option>`).join("")}</select><button class="primary-button">Сохранить</button></form>` : "";
  detailModal(row.merchant, [["Дата", dayLabel(row.date)], ["Тип", esc(row.kind)], ["Исходная категория", esc(categoryName(row.category))], ["Счёт", esc(cardName(row.account))], ["Состояние", esc(row.status)], ["Сумма", money(-row.value, true)], ["Источник", "Банковская выгрузка CSV"]], form);
}

document.getElementById("skip").addEventListener("click", (event) => {
  event.preventDefault();
  main.focus();
});
privacy.addEventListener("click", () => {
  state.hide = !state.hide;
  render();
});
window.addEventListener("hashchange", () => render(true));
document.addEventListener("change", (event) => {
  const { select: key, scope } = event.target.dataset;
  if (key) {
    state[key] = event.target.value;
    render();
    document.querySelector(`[data-select="${key}"]`)?.focus({ preventScroll: true });
  } else if (scope) {
    state.assetClass = "all";
    state.investKind = "all";
    location.hash = investmentPath(event.target.value, parseRoute().tab);
  }
});
document.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  const { state: key, value, series, decision, reconsider, asset, investEvent, expenseEvent } = button.dataset;
  if (key) {
    state[key] = key === "showBenchmark" ? value === "true" : value;
    render();
    const selection = key === "showBenchmark" ? `[data-state="${key}"]` : `[data-state="${key}"][data-value="${value}"]`;
    document.querySelector(selection)?.focus({ preventScroll: true });
  } else if (series && decision) {
    setDecision(series, decision);
    render();
    main.querySelector("h1")?.setAttribute("tabindex", "-1");
    main.querySelector("h1")?.focus({ preventScroll: true });
    notify("Решение сохранено в этом сеансе макета.");
  } else if (reconsider) {
    state.reconsider[reconsider] = !state.reconsider[reconsider];
    render();
    document.querySelector(`[data-reconsider="${reconsider}"]`)?.focus({ preventScroll: true });
  } else if (asset) openAsset(asset);
  else if (investEvent) openInvestmentEvent(investEvent);
  else if (expenseEvent) openExpenseEvent(expenseEvent);
});
document.addEventListener("submit", (event) => {
  if (event.target.id !== "expense-category-form") return;
  event.preventDefault();
  const id = event.target.dataset.record;
  state.expenseOverrides[id] = document.getElementById("category-select").value;
  modal.close();
  render();
  document.querySelector(`[data-expense-event="${id}"]`)?.focus({ preventScroll: true });
  notify("Категория обновлена в этом сеансе макета.");
});

render();
