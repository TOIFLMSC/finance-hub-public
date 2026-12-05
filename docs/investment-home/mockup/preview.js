"use strict";

const demo = {
  capital: {title:"Мой капитал", value:2184600, capital:1970000, gain:214600, day:8240, return:"8,4%", payout:92640,
    kind:[["Фонды", 8, 1021400], ["Облигации", 11, 756200], ["Акции", 6, 357000], ["Деньги", 1, 50000]],
    sector:[]},
  broker: {title:"Брокерский счёт", value:1438200, capital:1290000, gain:148200, day:6420, return:"9,2%", payout:51200,
    kind:[["Фонды", 7, 880200], ["Акции", 6, 357000], ["Облигации", 2, 165000], ["Деньги", 1, 36000]],
    sector:[["Денежный рынок", 4, 880200], ["Промышленность", 4, 302000], ["Прочее", 8, 256000]]},
  iis: {title:"ИИС", value:746400, capital:680000, gain:66400, day:1820, return:"7,1%", payout:41440,
    kind:[["Облигации", 9, 591200], ["Фонды", 1, 141200], ["Деньги", 1, 14000]],
    sector:[["Государство", 7, 575000], ["Денежный рынок", 1, 141200], ["Прочее", 3, 30200]]},
};
demo.capital.sector = Object.values([demo.broker,demo.iis].flatMap(scope=>scope.sector).reduce((totals,[name,count,value])=>{
  const total = totals[name] || [name,0,0];
  total[1] += count;
  total[2] += value;
  totals[name] = total;
  return totals;
},{})).sort((a,b)=>b[2]-a[2]);
const rub = new Intl.NumberFormat("ru-RU", {style:"currency", currency:"RUB", maximumFractionDigits:0});
const percent = new Intl.NumberFormat("ru-RU", {style:"percent", maximumFractionDigits:1});
const root = document.getElementById("app");
const months = ["янв.","февр.","март","апр.","май","июнь","июль","авг.","сент.","окт.","нояб.","дек."];
const brokerForecast = [7000,2000,8800,0,4000,6300,3500,0,5600,0,3000,11000];
const iisForecast = [5200,1400,6000,3200,3300,2400,4800,2200,3880,1250,2210,5600];
const forecast = {capital:brokerForecast.map((value, index) => value + iisForecast[index]), broker:brokerForecast, iis:iisForecast};
const market = {
  broker:{up:[["Фонд денежного рынка",4680],["Энергетическая компания",2200]], down:[["Металлургическая компания",-1240]]},
  iis:{up:[["Государственные облигации",1820]], down:[]},
};
const events = {
  broker:[["2026-12-08","Отсечка по дивидендам","Энергетическая компания",15,110],
    ["2026-12-22","Купон","Корпоративная облигация",18,80]],
  iis:[["2026-12-19","Купон","Государственная облигация",30,120]],
};
const goalTargets = {capital:5000000, broker:2500000, iis:1500000};
let privateValues = false;
let changeFocus = false;

function node(tag, text, className) {
  const item = document.createElement(tag);
  if (text !== undefined) item.textContent = text;
  if (className) item.className = className;
  return item;
}

function valueNode(tag, value) {
  const result = node(tag, rub.format(value));
  result.dataset.money = "";
  return result;
}

function applyMask() {
  for (const item of root.querySelectorAll("[data-money]")) {
    if (item.dataset.saved === undefined) item.dataset.saved = item.textContent;
    item.textContent = privateValues ? "•••" : item.dataset.saved;
  }
  const trigger = root.querySelector("[data-hide]");
  if (trigger) {
    trigger.textContent = privateValues ? "Показать суммы" : "Скрыть суммы";
    trigger.setAttribute("aria-pressed", String(privateValues));
  }
}

function renderAllocation(current, mode) {
  const map = root.querySelector("[data-allocation-map]");
  const rows = root.querySelector("[data-allocation-table]");
  map.replaceChildren();
  rows.replaceChildren();
  for (const [label, count, amount] of current[mode]) {
    const ratio = amount / current.value;
    const key = node("div", undefined, "share-row");
    const meter = node("meter", percent.format(ratio));
    meter.max = 1;
    meter.value = ratio;
    meter.setAttribute("aria-label", label);
    key.append(node("span", label), meter);
    map.append(key);
    const tr = node("tr");
    const th = node("th", label);
    th.scope = "row";
    tr.append(th, node("td", count), valueNode("td", amount), node("td", percent.format(ratio)));
    rows.append(tr);
  }
  applyMask();
}

function plotLine(values, limit) {
  const canvas = node("canvas");
  canvas.width = 810;
  canvas.height = 130;
  canvas.setAttribute("aria-hidden", "true");
  const draw = () => {
    const context = canvas.getContext("2d");
    if (!context) return;
    const colors = getComputedStyle(canvas);
    const height = Math.max(limit, ...values);
    const y = value => 124 - 112 * value / height;
    context.clearRect(0, 0, 810, 130);
    context.strokeStyle = colors.getPropertyValue("--old").trim();
    context.setLineDash([6,6]);
    context.beginPath();
    context.moveTo(0, y(limit));
    context.lineTo(810, y(limit));
    context.stroke();
    context.setLineDash([]);
    context.lineWidth = 3;
    context.strokeStyle = colors.getPropertyValue("--green").trim();
    context.beginPath();
    values.forEach((value, index) => context.lineTo(6 + index * 798 / (values.length - 1), y(value)));
    context.stroke();
  };
  window.requestAnimationFrame(draw);
  return canvas;
}

function chart(section, labels, columns, names, target = null) {
  const holder = root.querySelector(`[data-chart="${section}"]`);
  const height = Math.max(1, ...columns.flat());
  const visual = node("ul", undefined, "chart");
  visual.setAttribute("aria-hidden", "true");
  const description = node("details");
  description.append(node("summary", "Таблица значений"));
  const table = node("table");
  const thead = node("thead");
  const heading = node("tr");
  for (const title of ["Период", ...names]) heading.append(node("th", title));
  thead.append(heading);
  const body = node("tbody");
  labels.forEach((label, index) => {
    const group = node("li");
    const bars = node("span", undefined, "chart-group");
    const row = node("tr");
    const month = node("th", label);
    month.scope = "row";
    row.append(month);
    for (const [seriesIndex, series] of columns.entries()) {
      const val = series[index];
      const bar = node("i", undefined, seriesIndex === 1 ? "previous" : "");
      bar.style.height = `${val / height * 8}rem`;
      bars.append(bar);
      row.append(valueNode("td", val));
    }
    group.append(bars, node("span", label));
    visual.append(group);
    body.append(row);
  });
  table.append(thead, body);
  description.append(table);
  if (target !== null) {
    const figure = node("div", undefined, "goal-chart");
    const axis = node("ul", undefined, "year-axis");
    axis.setAttribute("aria-hidden", "true");
    axis.append(...labels.map(label => node("li", label)));
    figure.append(plotLine(columns[0], target), axis);
    holder.replaceChildren(figure, description);
  } else {
    holder.replaceChildren(visual, description);
    if (columns.length > 1) {
      const legend = node("div", undefined, "chart-legend");
      legend.append(...names.map(name => node("span", name)));
      holder.prepend(legend);
    }
  }
  applyMask();
}

function paintActual(current, windowSize) {
  const amounts = [8800,5400,6200,8200,9300,7000,10120,7800,16480,9330,12130,14900]
    .map(value => Math.round(value * current.value / demo.capital.value));
  chart("actual", months.slice(-windowSize), [amounts.slice(-windowSize)], ["Получено"]);
}

function renderMarket(id) {
  for (const direction of ["up", "down"]) {
    const list = root.querySelector(`[data-movers="${direction}"]`);
    const rows = id === "capital" ? [...market.broker[direction], ...market.iis[direction]] : market[id][direction];
    for (const [label, delta] of rows) {
      const item = node("li");
      const amount = valueNode("strong", delta);
      amount.className = direction;
      if (delta > 0) amount.textContent = `+${amount.textContent}`;
      item.append(node("span", label), amount);
      list.append(item);
    }
    if (!rows.length) list.append(node("li", "За сессию таких движений не было"));
  }
  const upcoming = id === "capital" ? [...events.broker, ...events.iis] : events[id];
  for (const [iso, type, label, unit, quantity] of upcoming.sort((a, b) => a[0].localeCompare(b[0]))) {
    const item = node("li");
    const date = node("time", `${Number(iso.slice(-2))} дек.`);
    date.dateTime = iso;
    const details = node("details");
    details.append(node("summary", `${type} · ${label}`), node("p", `${quantity} бумаг на дату оценки`),
      valueNode("p", unit * quantity));
    const cost = valueNode("span", unit);
    cost.textContent += " за бумагу";
    item.append(date, details, cost);
    root.querySelector("[data-events]").append(item);
  }
}

function renderDetails(id) {
  const current = demo[id];
  root.append(document.getElementById("detail").content.cloneNode(true));
  root.querySelectorAll("[data-title]").forEach(item => { item.textContent = current.title; });
  for (const item of root.querySelectorAll("[data-value]")) {
    const key = item.dataset.value;
    const amount = current[key];
    const text = typeof amount === "number" ? rub.format(amount) : amount;
    const prefix = key === "gain" || key === "day" ? "+" : "";
    const suffix = key === "capital" ? " чистых взносов" : key === "day" ? " за сессию" : "";
    item.textContent = prefix + text + suffix;
  }
  const allocation = root.querySelector("#allocation-view");
  allocation.addEventListener("change", event => renderAllocation(current, event.target.value));
  root.querySelector("#actual-period").addEventListener("change", event => paintActual(current, Number(event.target.value)));
  const goal = goalTargets[id];
  root.querySelector("[data-goal]").textContent = ` / ${rub.format(goal)}`;
  renderAllocation(current, allocation.value);
  const weight = current.value / demo.capital.value;
  renderMarket(id);
  chart("future", ["дек.", ...months.slice(0, 11)], [forecast[id]], ["Объявлено"]);
  paintActual(current, 6);
  chart("growth", [...months.slice(0,11),"дек.*"], [[8800,5400,6200,8200,9300,7000,10120,7800,16480,9330,12130,14900],
    [7200,4900,5150,7080,8810,6890,9410,6800,11100,10500,9900,13700]]
    .map(series => series.map(value => value * weight)), ["2026","2025"]);
  const years = [2026,2028,2030,2032,2034,2036];
  chart("goal", years, [years.map(year => Math.round(current.value * 1.1 ** (year - 2026)))], ["Оценка"], goal);
}

function render() {
  const id = location.hash.slice(1);
  root.replaceChildren();
  if (Object.hasOwn(demo, id)) renderDetails(id);
  else root.append(document.getElementById("list").content.cloneNode(true));
  root.querySelector("[data-hide]").addEventListener("click", () => {
    privateValues = !privateValues;
    applyMask();
  });
  for (const button of root.querySelectorAll("[data-jump]")) button.addEventListener("click", () => {
    const heading = document.getElementById(button.dataset.jump);
    heading.tabIndex = -1;
    heading.focus();
  });
  applyMask();
  if (changeFocus) {
    const heading = root.querySelector("h1");
    heading.tabIndex = -1;
    heading.focus();
  }
}

window.addEventListener("hashchange", () => { changeFocus = true; render(); });
render();
