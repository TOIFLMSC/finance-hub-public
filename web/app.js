"use strict";
const dashboard = globalThis.financeDashboard;
let historyCache = null, historyPending = null, historyDays = 91;
let payoutPanel = "future";
const view = document.querySelector("#view");
globalThis.financeInvestChartDetails?.bind(view);
const dialog = document.querySelector("dialog");
const notice = document.querySelector("#notice");
const investments = globalThis.financeInvestments;
const journalUI = globalThis.financeJournal;
const analyticsUI = globalThis.financeAnalytics;
const analysisUI = globalThis.financeInvestAnalysis;
const homeTools = globalThis.financeInvestHomeTools;
const spendingUI = globalThis.financeSpending;
const reviewUI = globalThis.financeSubscriptionReview;
const statusNames = {candidate:"На проверку", confirmed:"Подтверждена", review:"К пересмотру", rejected:"Исключена"};
const money = new Intl.NumberFormat("ru-RU", {style:"currency", currency:"RUB", maximumFractionDigits:2, signDisplay:"negative"});
const countFormat = new Intl.NumberFormat("ru-RU");
const rub = cents => money.format(cents / 100);
const day = iso => iso.slice(0,10).split("-").reverse().join(".");
const escapeHtml = value => String(value).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const amountHtml = (cents, currency) => currency === "RUB" ? rub(cents) : countFormat.format(cents / 100) + " " + escapeHtml(currency);
const sum = rows => rows.reduce((total, row) => total + row.cents, 0);
const byId = id => document.getElementById(id);
let operations = [], series = [];
let queue = "candidate", confidence = "";
let spendState = null, spendFilters = {}, spendRequest = 0, spendingPending = null, openedOperation = null;
let spendOperationRequest = 0, subscriptionDetailRequest = 0;
const editing = () => dialog.open && !byId("menu-links");
let openedSeries = null;
let reviewModel = null, reviewQueue = "candidate", reviewMonth = "", openedReview = null, reviewRequest = 0;
let investState = {overview:null, routeKey:null};
let investRequest = 0, investPendingRoute = null, investManual = false, investManualError = false;
let journalFilters = journalUI?.defaultFilters(), journalError = "";
let analyticsFilters = analyticsUI?.defaultFilters(), analyticsError = "", analyticsPane = "value";
let analyticsStructure = "instrument";
let payoutKind = "";
let payoutPeriod = "";
let analyticsCache = null, analyticsNextRead = 0;
let renderedAnalyticsKey = null, selectedAnalyticsDate = null;
const analysisOptions = {};
let workspaceNavFocus="";
let homeCache = null, homePending = null, renderedHomeKey = null;
let homeRefreshError = "";
let homeRefreshing = false;
const homeFilters = {};
const homeSettingsKey = "finance-hub.investment-home";
let homeSettings = {};
try { homeSettings = JSON.parse(localStorage.getItem(homeSettingsKey)) || {}; } catch {
  homeSettings = {};
}
const currentHomeKey = route => route.account ? "account-" + route.account : "capital";
function updateHomeSettings(update) {
  homeSettings = {...homeSettings,...update};
  try { localStorage.setItem(homeSettingsKey, JSON.stringify(homeSettings)); } catch {
    /* Settings remain available in this tab. */
  }
}
function updateHomeScope(update) {
  const key = currentHomeKey(investments.readRoute(location.hash));
  updateHomeSettings({scopes:{...homeSettings.scopes,[key]:{...homeSettings.scopes?.[key],...update}}});
}
let marketInstrument = null, marketPending = false;
let liveInstrument = null, investEvents = null, streamTimer = null;
let liveQuoteRequest = 0;
function select(id, label, entries, current) {
  const options = entries.map(([value,text]) => `<option value="${escapeHtml(value)}" ${value===current?"selected":""}>${escapeHtml(text)}</option>`).join("");
  return `<label>${label}<select id="${id}">${options}</select></label>`;
}
function section(title, subtitle) {
  return `<div class="section-head"><div><h1>${title}</h1><p class="sub">${subtitle}</p></div></div>`;
}
function operationTable(rows) {
  if (!rows.length) return '<p class="empty">За выбранный период операций нет.</p>';
  return `<table><thead><tr><th>Дата</th><th>Получатель / описание</th><th class="hide-small">Категория</th><th>Сумма</th></tr></thead><tbody>` +
    rows.map(op => `<tr><td>${day(op.occurred)}</td><td>${escapeHtml(op.merchant)}<small class="stack">${escapeHtml(op.account)}${op.status==="Ок"?"":" · "+escapeHtml(op.status)}</small></td>
      <td class="hide-small">${escapeHtml(op.category)}</td><td class="money">${amountHtml(op.cents,op.currency)}</td></tr>`).join("") + "</tbody></table>";
}
function subscriptions() {
  const confirmed = series.filter(s=>["confirmed","review"].includes(s.status));
  const monthly = confirmed.filter(s=>s.cadence==="месяц" && s.paid.length);
  const totals = new Map();
  for (const s of monthly) {
    const {currency, cents} = s.paid[0];
    totals.set(currency, (totals.get(currency) || 0) - cents);
  }
  const monthlyPrices = [...totals].map(([currency, cents]) => amountHtml(cents, currency)).join(" + ") || rub(0);
  const tabs = Object.entries(statusNames).map(([key,label])=>`<button class="light" data-queue="${key}" aria-pressed="${queue===key}">${label} · ${series.filter(s=>s.status===key).length}</button>`).join("");
  const rows = series.filter(s=>s.status===queue && (!confidence||s.confidence===confidence));
  return section("Подписки","Проверяйте повторные платежи по их датам, суммам и получателям.")+
    `<div class="cols"><article class="panel hero"><strong class="eyebrow">Подтверждённые месячные серии</strong><strong class="big">${monthlyPrices}</strong><span class="note">В месяц по последней цене · ${monthly.length} серий, включая помеченные к пересмотру</span></article>
    <article class="panel callout"><h2>Очередь проверки</h2><strong>${series.filter(s=>s.status==="candidate").length} серий</strong><span class="note">У одной площадки могут быть несколько подписок. У каждой серии своя история списаний.</span></article></div>
    <article class="panel"><h2>Регулярные платежи</h2><div class="actions">${tabs}</div>`+
    select("confidence","Основание",[["","Все основания"],["Выраженный повтор","Выраженный повтор"],["На проверку","Возможный повтор"]],confidence)+
    `<div class="list space">${rows.map(s=>{
      const latest=s.paid[0];
      return `<button class="series" data-series="${s.id}"><span><strong>${escapeHtml(s.label)}</strong>
      <small>${escapeHtml((latest || s.history[0])?.account || "Вручную")} · ${s.paid.length} списаний · ${escapeHtml(s.cadence)}</small></span>
      <span class="end">${latest ? `<b>${amountHtml(-latest.cents,latest.currency)}</b><small>последнее ${day(latest.occurred)}</small>`
        : "<small>Нет успешных списаний</small>"}</span></button>`;
    }).join("")||'<p class="empty">Серий с таким статусом и основанием пока нет.</p>'}</div></article>`;
}
function renderNavigation(section) {
  const isInvest = section === "invest";
  const settings = section === "settings";
  byId("settings").hidden = !settings;
  byId("invest-controls").hidden = !isInvest;
  byId("spend-controls").hidden = isInvest || settings;
  byId("invest-refresh").hidden = !isInvest;
  byId("refresh").hidden = isInvest || settings;
  const privacy = byId("privacy");
  const action = homeSettings.masked ? "Показать суммы" : "Скрыть суммы";
  privacy.title = action;
  privacy.setAttribute?.("aria-label", action);
  privacy.setAttribute?.("aria-pressed", Boolean(homeSettings.masked));
  const inactive=byId("invest-show-inactive");
  if(inactive)inactive.checked=Boolean(homeSettings.showInactive);
  byId("invest-exclude-unpriced-returns").checked=Boolean(homeSettings.excludeUnpricedReturns);
  const route = investments.readRoute(location.hash);
  const subpage = route.analytic || (route.journal ? "operations" : route.capital ? "capital" : "");
  const spendingTab = {"spend-analytics":"#spend/analytics", "spend-operations":"#spend/operations"}[section];
  const current = subpage ? "#invest/" + subpage : spendingTab || "#" + section;
  for(const a of document.querySelectorAll("nav a")) {
    const target = a.closest(".bottom") && section.startsWith("spend") ? "#spend" :
      a.closest(".bottom") && route.capital ? "#invest" : current;
    if (a.hash === target) a.setAttribute("aria-current","page");
    else a.removeAttribute("aria-current");
  }
  if (document.getElementById("more")?.setAttribute) {
    byId("more").setAttribute("aria-expanded",String(dialog.open && Boolean(byId("menu-links"))));
    byId("more").classList.toggle("current", settings || section==="subscriptions" || route.journal || route.analytic==="payouts");
  }
}
let searchRoute = "";
function render() {
  const search = searchRoute === location.hash && view.querySelector?.("#journal-search,#home-position-search,#spend-search");
  const searchFocused = search && document.activeElement===search;
  searchRoute = location.hash;
  const selected=document.activeElement?.id==="home-history"?document.activeElement.value:null;
  const route=investments.readRoute(location.hash);
  renderNavigation(route.section);
  if (route.section==="settings") {
    view.innerHTML="";
    const coverage=investState.overview?.coverage;
    byId("settings-status").textContent=coverage?.known
      ? `Оценено счетов · ${coverage.assessed} из ${coverage.known}. При неполной оценке учитывается подтверждённый подытог.`
      : "Если часть счетов недоступна, сводка показывает охват и время последней оценки.";
  } else if(homeSettings.masked) {
    view.innerHTML='<h1>Суммы скрыты</h1><article class="panel"><p>Графики, остатки и операции скрыты на всех экранах.</p><button id="home-hide-money" class="space">Показать суммы</button></article>';
  } else renderContent();
  if (view.querySelector) {
    dashboard.decorate(view,route,historyCache,historyDays,selected);
    if(search && byId(search.id)){
      const next=byId(search.id);
      next.value=search.value;
      dashboard.filterRows(next);
      if(searchFocused)next.focus({preventScroll:true});
    }
    const stamp=investState.overview?.asOf;
    byId("invest-stamp").textContent=stamp&&Number.isFinite(Date.parse(stamp))?checkTime.format(new Date(stamp))+" МСК":"";
  }
}

function renderContent() {
  const route = investments.readRoute(location.hash);
  if (route.section === "invest") {
    const workspace = isWorkspace(route);
    const analysisFilters = workspace ? analysisUI.routeSettings(location.hash,analyticsFilters) : null;
    const reusable = workspace && analyticsCache?.key === workspaceKey(route,analysisFilters) ? analyticsCache.data : null;
    const saved = investState.routeKey === location.hash ? investState : {overview:investState.overview,analytics:reusable};
    const renderKey = route.analytic ? location.hash + "|" + analyticsUI.query(analyticsFilters) : null;
    const focused = document.activeElement;
    const homeRoute = !route.analytic && !route.journal;
    const sameDetail = homeRoute && renderedHomeKey === location.hash;
    renderedHomeKey = homeRoute ? location.hash : null;
    const home = homeCache?.key === location.hash && homeCache.version === saved.overview?.version ? homeCache : null;
    const homeFocus = sameDetail && view.contains(focused) && (focused.dataset.homeFilter || focused.id.startsWith("home-")) ? focused.id : "";
    const watchFocus = sameDetail && view.contains(focused) ? focused.dataset.watchQuote : null;
    const openHomeDetails = sameDetail ? new Set([...view.querySelectorAll("[data-home-details][open]")]
      .map(item=>item.dataset.homeDetails)) : new Set();
    const currentGoal = sameDetail && openHomeDetails.has("goal") ? byId("home-goal-form") : null;
    const goalFocus = currentGoal?.contains(focused) ? focused.name : "";
    const goalDraft = currentGoal ? [...currentGoal.elements].filter(field=>field.name).map(field=>[field.name,field.value]) : [];
    const restoreFocus = renderKey && renderKey === renderedAnalyticsKey && view.contains(focused)
      && (["analytics-day","analytics-structure","analytics-payout-kind"].includes(focused.id) || focused.dataset.analyticsPane);
    const returnDetailsOpen = workspace && renderKey === renderedAnalyticsKey && byId("lab-return-details")?.open;
    if (renderKey !== renderedAnalyticsKey) selectedAnalyticsDate = null;
    renderedAnalyticsKey = renderKey;
    const workspaceFocus = workspace && view.contains(focused) && focused.id.startsWith("lab-") ? focused.id : "";
    const workspaceSelection = workspaceFocus && /^lab-point-/.test(workspaceFocus) ? focused.value : null;
    investments.renderInvestments(view, {...saved, route, history:historyCache, days:historyDays, payoutPanel, filters:journalFilters, journalError, analyticsFilters,analysisOptions,analysisFilters,
      analyticsError, analyticsPane, analyticsStructure, payoutKind,payoutPeriod, homeFilters, homeRefreshError, homeRefreshing,
      homeActivity:home?.data, homeError:saved.error ? "Связь с локальным сервисом недоступна." : home?.error,
      homePrefs:homeSettings, homeScope:homeSettings.scopes?.[currentHomeKey(route)]});
    if (homeRoute) {
      const visuals = {bar:"--bar", baseline:"--baseline", average:"--average", ring:"--composition",
        swatch:"--swatch", target:"--target", clip:"clip-path"};
      for(const [key,property] of Object.entries(visuals)) {
        for(const item of view.querySelectorAll(`[data-home-${key}]`)) item.style.setProperty(property,item.getAttribute(`data-home-${key}`));
      }
      for(const item of view.querySelectorAll("[data-home-details]")) item.open = openHomeDetails.has(item.dataset.homeDetails);
      const nextGoal = goalDraft.length ? byId("home-goal-form") : null;
      if (nextGoal) {
        for(const [name,value] of goalDraft) nextGoal.elements.namedItem(name).value = value;
        applyHomeGoalType();
        if (goalFocus) nextGoal.elements.namedItem(goalFocus)?.focus({preventScroll:true});
      }
      if (homeFocus) byId(homeFocus)?.focus({preventScroll:true});
      if (watchFocus) [...view.querySelectorAll("[data-watch-quote]")].find(item=>item.dataset.watchQuote===watchFocus)?.focus({preventScroll:true});
    }
    if (workspace && saved.analytics?.holdings) {
      if(returnDetailsOpen && byId("lab-return-details")) byId("lab-return-details").open=true;
      if(workspaceSelection!=null && byId(workspaceFocus)) byId(workspaceFocus).value=workspaceSelection;
      analysisUI.draw(view,saved.analytics,analysisOptions,analysisFilters);
      if(workspaceFocus) byId(workspaceFocus)?.focus({preventScroll:true});
    } else if (route.analytic && saved.analytics) analyticsUI.draw(view, saved.analytics, selectedAnalyticsDate,
      day => { selectedAnalyticsDate = day; });
    if (restoreFocus) {
      const target = focused.id ? byId(focused.id) : view.querySelector(`[data-analytics-pane="${focused.dataset.analyticsPane}"]`);
      target?.focus({preventScroll:true});
    }
    return;
  }
  renderedHomeKey = null;
  if (route.section === "subscriptions") view.innerHTML = reviewUI && reviewModel
    ? reviewUI.render(reviewModel, reviewQueue, reviewMonth) : subscriptions();
  else if (spendingUI) {
    const selection = spendingUI.filters(location.hash, spendFilters);
    const state = spendState?.hash === location.hash ? spendState : {selection};
    view.innerHTML = spendingUI.render(route, state, series.filter(item => item.status === "candidate").length);
  }
}

async function updateSubscriptionReview(force = false, polling = false) {
  if (!reviewUI || investments.readRoute(location.hash).section !== "subscriptions" || (editing() && !force)) return;
  const request = ++reviewRequest;
  try {
    const response = await fetch("/api/spend/subscriptions");
    if (!response.ok) throw Error("Не удалось загрузить прогноз подписок.");
    const model = await response.json();
    if (request !== reviewRequest || investments.readRoute(location.hash).section !== "subscriptions") return;
    if (polling && (editing() || JSON.stringify(reviewModel) === JSON.stringify(model))) return;
    const focused = polling && view.contains(document.activeElement) ? document.activeElement : null;
    reviewModel = model;
    render();
    if (focused?.dataset.reviewSeries) {
      const button = Array.from(view.querySelectorAll("[data-review-series]")).find(row =>
        row.dataset.reviewSeries === focused.dataset.reviewSeries && row.dataset.reviewDate === focused.dataset.reviewDate);
      (button || view.querySelector(`[data-review-queue="${reviewQueue}"]`))?.focus({preventScroll:true});
    } else if (focused?.dataset.reviewQueue) {
      view.querySelector(`[data-review-queue="${focused.dataset.reviewQueue}"]`)?.focus({preventScroll:true});
    } else if (focused?.id) byId(focused.id)?.focus({preventScroll:true});
  } catch {
    if (request === reviewRequest && investments.readRoute(location.hash).section === "subscriptions") {
      notice.textContent = "Календарь и редактирование подписок временно недоступны.";
    }
  }
}

async function readSubscription(id, search = "") {
  const result = await fetch("/api/spend/subscription?id=" + encodeURIComponent(id) + "&q=" + encodeURIComponent(search));
  if (!result.ok) throw Error("Не удалось открыть подписку.");
  return result.json();
}

async function openSubscription(id) {
  const hash = location.hash;
  const request = ++subscriptionDetailRequest;
  try {
    const item = id ? await readSubscription(id) : null;
    if (request !== subscriptionDetailRequest || homeSettings.masked || location.hash !== hash || dialog.open) return;
    openedReview = item;
    byId("details").innerHTML = reviewUI.editor(item);
    dialog.showModal();
  } catch (error) {
    if(request===subscriptionDetailRequest) notice.textContent = error.message;
  }
}

async function writeSubscription(payload, keepDraft = false) {
  const target = byId("review-edit-status");
  try {
    const response = await fetch("/api/spend/subscription", {method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify(payload)});
    const item = await response.json();
    if (response.status === 409 && keepDraft && payload.action === "update" && target?.isConnected) {
      const current = await readSubscription(payload.id);
      if (dialog.open && byId("review-edit-status") === target) {
        openedReview = current;
        byId("details").innerHTML = reviewUI.editor(current);
        const form = byId("review-edit");
        reviewUI.restoreDraft(form, payload);
        byId("review-edit-status").textContent = "Серия обновилась. Ваши правки восстановлены. Проверьте карточку и сохраните снова.";
        form.querySelector('[type="submit"]')?.focus();
      }
      return;
    }
    if (!response.ok) throw Error(item.error || "Не удалось сохранить подписку.");
    if (dialog.open && byId("review-edit-status") === target) {
      openedReview = item;
      byId("details").innerHTML = reviewUI.editor(item);
      byId("review-edit-status").textContent = "Изменения сохранены.";
    }
    await updateSubscriptionReview(true);
  } catch (error) {
    if (target?.isConnected) target.textContent = error.message || "Не удалось сохранить подписку.";
  }
}

async function subscriptionAction(action, payment) {
  const item = openedReview;
  if (!item) return;
  const draft = {id:item.id, version:item.version, action};
  const status = byId("review-edit-status");
  if (action === "search") {
    try {
      const found = await readSubscription(item.id, byId("review-link-query").value);
      if (openedReview === item && dialog.open) {
        byId("review-link-choice").innerHTML = reviewUI.candidates(found.linkCandidates);
        status.textContent = found.linkCandidates.length ? "" : "Подходящих списаний нет.";
      }
    } catch (error) {
      if (status?.isConnected) status.textContent = error.message;
    }
    return;
  }
  if (action === "link" || action === "unlink") draft.operation = Number(payment || byId("review-link-choice").value);
  if (action === "cancel") draft.date = byId("review-cancel-date").value;
  if (action === "restore") Object.assign(draft, {action:"update", cancelDate:null});
  await writeSubscription(draft);
}

async function updateSpending() {
  let hash = location.hash;
  const route = investments.readRoute(hash);
  if (!spendingUI || !route.section.startsWith("spend") || editing() || spendingPending === hash) return;
  const selection = spendingUI.filters(hash, spendFilters);
  if (!hash.includes("?") && window.history) {
    hash = spendingUI.link(route.section, selection);
    window.history.replaceState(null, "", hash);
  }
  const request = ++spendRequest;
  spendingPending = hash;
  const params = spendingUI.query(selection);
  try {
    const response = path => fetch(`/api/spend/${path}?${params}`).then(result => {
      if (!result.ok) throw Error("Проверьте период и фильтры трат.");
      return result.json();
    });
    const [summary, journal] = await Promise.all([response("overview"), route.section === "spend-operations" ? response("operations") : null]);
    if (request !== spendRequest || location.hash !== hash || editing()) return;
    spendState = {hash, selection, summary, operations:journal};
    spendFilters = {start:selection.start, end:selection.end, currency:selection.currency, account:selection.account, mode:selection.mode};
    render();
  } catch (error) {
    if (request === spendRequest && location.hash === hash) {
      spendState = {hash, selection, error:error.message || "История трат недоступна."};
      render();
    }
  } finally {
    if (request === spendRequest) spendingPending = null;
  }
}

async function showOperation(id, insideDialog = false) {
  const hash = location.hash;
  const request = ++spendOperationRequest;
  try {
    const response = await fetch("/api/spend/operation?id=" + encodeURIComponent(id));
    if (!response.ok) throw Error("Не удалось открыть операцию.");
    const current = await response.json();
    if (homeSettings.masked || location.hash !== hash || request !== spendOperationRequest || (dialog.open && !insideDialog)) return;
    openedOperation = current;
    byId("details").innerHTML = spendingUI.operationDetails(current);
    if (!dialog.open) dialog.showModal();
  } catch {
    if(request===spendOperationRequest) notice.textContent = "Не удалось открыть операцию.";
  }
}

async function searchRefundPurchase() {
  const row = openedOperation;
  const input = byId("spending-refund-search");
  const select = dialog.querySelector("select[name=refundOf]");
  if (!row || !input || !select) return;
  const term = input.value;
  const request = ++spendOperationRequest;
  try {
    const response = await fetch(`/api/spend/operation?id=${encodeURIComponent(row.id)}&q=${encodeURIComponent(term)}`);
    if (!response.ok) throw Error("Не удалось найти покупки.");
    const result = await response.json();
    if (!dialog.open || openedOperation !== row || request !== spendOperationRequest) return;
    select.innerHTML = spendingUI.refundOptions(result, select.value, select.selectedOptions[0]?.textContent);
    byId("spending-edit-status").textContent = result.refundCandidates.length ? "" : "Подходящих покупок не найдено.";
  } catch {
    if (dialog.open && openedOperation === row && request === spendOperationRequest) {
      byId("spending-edit-status").textContent = "Не удалось найти покупки.";
    }
  }
}

async function saveOperation(form) {
  const row = openedOperation;
  if (!row) return;
  const data = new FormData(form);
  const category = String(data.get("category") || "").trim() || null;
  const draft = {id:row.id};
  if (category !== row.localCategory) draft.category = category;
  if (data.has("refundOf")) {
    const value = data.get("refundOf") ? Number(data.get("refundOf")) : null;
    if (value !== row.refundOf) draft.refundOf = value;
  }
  try {
    if (Object.keys(draft).length > 1) {
      const response = await fetch("/api/spend/operation", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(draft)});
      if (!response.ok) throw Error((await response.json()).error || "Не удалось сохранить операцию.");
    }
    if (openedOperation === row && dialog.open) dialog.close();
    await updateSpending();
  } catch (error) {
    const status = byId("spending-edit-status");
    if (status && openedOperation === row) status.textContent = error.message || "Не удалось сохранить операцию.";
  }
}

async function readInvestOverview() {
  const response = await fetch("/api/invest/overview");
  if (!response.ok) throw Error("Unable to load investment overview");
  return response.json();
}

function watchInvestments() {
  const active = investments.readRoute(location.hash).section === "invest";
  if (!active && investEvents) {
    investEvents.close();
    investEvents = null;
    return;
  }
  if (!active || investEvents || typeof EventSource !== "function") return;
  investEvents = new EventSource("/api/invest/updates");
  investEvents.addEventListener("message", event => {
    let status;
    try { status = JSON.parse(event.data); } catch { return; }
    if (!status || typeof status !== "object") return;
    const states = {
      fresh:status.mode === "stream" ? "Актуально · поток банка" : "Актуально · периодическая сверка",
      reconciling:"Сверяем оценку и журнал", stale:"Оценка требует сверки", market_closed:"Торговая сессия закрыта",
      disconnected:"Источник не подключён", paused:"Пауза по лимиту банка",
    };
    const element = byId("invest-update-status");
    const stamp = status.lastSuccessAt && Number.isFinite(Date.parse(status.lastSuccessAt));
    const label = states[status.state] || "";
    const detail = stamp ? " · " + checkTime.format(new Date(status.lastSuccessAt)) + " МСК" : "";
    if (element.textContent !== label + detail) element.textContent = label + detail;
    if (streamTimer !== null) return;
    streamTimer = setTimeout(() => {
      streamTimer = null;
      updateInvestments();
      updateLiveQuote();
    }, 180);
  });
  investEvents.addEventListener("error", () => {
    byId("invest-update-status").textContent = "Восстанавливаем связь с локальным сервисом";
  });
}

async function updateLiveQuote() {
  const instrument = liveInstrument;
  const target = byId("invest-live-quote");
  if (!instrument || !target || !dialog.open) return;
  const request = ++liveQuoteRequest;
  try {
    const response = await fetch("/api/invest/quote?instrument=" + encodeURIComponent(instrument));
    const quote = (response.ok ? await response.json() : {}).quote;
    if (!dialog.open || instrument !== liveInstrument || request !== liveQuoteRequest) return;
    target.hidden = !quote;
    if (quote) target.textContent = "Котировка из потока · " + new Intl.NumberFormat("ru-RU", {maximumFractionDigits:9})
      .format(Number(quote.value)) + " · " + checkTime.format(new Date(quote.at)) + " МСК";
  } catch {
    if (request === liveQuoteRequest) target.hidden = true;
  }
}

async function readInvestPortfolio(account) {
  const response = await fetch("/api/invest/portfolio?account=" + encodeURIComponent(account));
  if (response.status === 404) return null;
  if (!response.ok) throw Error("Unable to load portfolio");
  return response.json();
}

async function readJournal(filters) {
  const response = await fetch("/api/invest/operations?" + journalUI.query(filters));
  if (!response.ok) throw Error("Unable to load investment journal");
  return response.json();
}

async function readJournalReport(filters) {
  if (!filters.account) return null;
  const query = journalUI.query(filters, ["account","from","to"]);
  const response = await fetch("/api/invest/report?" + query);
  return response.ok ? response.json() : null;
}

const isWorkspace = route=>Boolean(analysisUI && route.analytic==="analytics");
function workspaceQuery(route, filters) {
  return new URLSearchParams({account:route.account||"",from:filters.from,to:filters.to,rate:filters.rate||""}).toString();
}
const workspaceKey = (route,filters)=>"workspace|"+workspaceQuery(route,filters);

async function readAnalytics(route, filters, cacheKey) {
  if (analyticsCache?.key === cacheKey && Date.now() < analyticsNextRead) return analyticsCache.data;
  const workspace = isWorkspace(route);
  const response = await fetch("/api/invest/" + (workspace ? "analysis?"+workspaceQuery(route,filters) : route.analytic + "?" + analyticsUI.query(filters)));
  if (!response.ok) {
    if (response.status === 400) throw Error(workspace ? "Проверьте счёт, даты и диапазон до пяти лет." : "Проверьте счёт и период до 366 дней.");
    throw Error("История временно недоступна.");
  }
  return response.json();
}

async function updateHistory(key) {
  const range=dashboard.historyRange(new Date());
  if (historyPending || (historyCache?.to===range.to && Date.now()<historyCache.expires)) return;
  historyPending=true;
  let points,error=false;
  try {
    const response=await fetch(`/api/invest/analytics?from=${range.from}&to=${range.to}`);
    if(!response.ok)throw Error();
    points=(await response.json()).series.points;
    if(!Array.isArray(points))throw Error();
  } catch {
    points=[];
    error=true;
  } finally {
    historyPending=false;
  }
  if(location.hash!==key||dialog.open)return;
  const changed=historyCache?.to!==range.to || historyCache.error!==error ||
    JSON.stringify(points)!==JSON.stringify(historyCache.points);
  historyCache={to:range.to,points,error,expires:Date.now()+(error?15000:120000)};
  if(changed)render();
}

async function updateInvestments() {
  const routeKey = location.hash;
  const route = investments.readRoute(routeKey);
  const workspace=isWorkspace(route);
  const filters = workspace ? analysisUI.routeSettings(routeKey,analyticsFilters)
    : route.journal ? {...journalFilters} : route.analytic ? {...analyticsFilters, account:route.account || ""} : null;
  const requestKey = workspace ? workspaceKey(route,filters) : filters ? routeKey + "|" + (route.analytic ? analyticsUI : journalUI).query(filters) : routeKey;
  if (route.section !== "invest" || investPendingRoute === requestKey || dialog.open) return;
  const request = ++investRequest;
  investPendingRoute = requestKey;
  try {
    const overview = await readInvestOverview();
    let portfolio = null, portfolioError = false, plan = null;
    let journal = null, report = null;
    let analytics = null, readError = "";
    if (route.journal) {
      try {
        [journal, report] = await Promise.all([readJournal(filters), readJournalReport(filters)]);
      } catch {
        journalError = "Данные журнала временно недоступны";
      }
    } else if (route.analytic) {
      try {
        analytics = await readAnalytics(route, filters, requestKey);
      } catch (error) {
        readError = error.message || "История временно недоступна.";
        if (analyticsCache?.key === requestKey && !readError.startsWith("Проверьте")) analytics = analyticsCache.data;
      }
    } else if (route.account) {
      try {
        portfolio = await readInvestPortfolio(route.account);
        if (!homeSettings.masked && overview.accounts?.some(a=>a.id===route.account && a.replenishment)) {
          plan = await globalThis.financePlan?.read(route.account);
        }
      } catch {
        portfolioError = true;
      }
    }
    if (request !== investRequest || routeKey !== location.hash || dialog.open) return;
    if (portfolio?.version !== undefined && portfolio.version !== overview.version) return;
    const known = overview.accounts?.some(account => account.id === route.account);
    const waiting = ["loading", "disconnected"].includes(overview.state);
    if (route.account && !route.journal && !route.analytic && !waiting && (known || overview.error) && !portfolio) portfolioError = true;
    const missing = Boolean(route.account && !route.journal && !route.analytic && !portfolio && !portfolioError && !waiting);
    if (analytics && analytics !== analyticsCache?.data) {
      analyticsCache = {key:requestKey, data:analytics};
      analyticsNextRead = Date.now() + (analytics.refresh?.state === "loading"||analytics.historicalRefresh?.state==="loading"?5000:60000);
    }
    const updated = {overview, routeKey, portfolio, plan, missing, portfolioError, journal, report, filters, analytics, readError};
    if (route.analytic && readError !== investState.readError) analyticsError = readError;
    const changed = JSON.stringify(updated) !== JSON.stringify(investState);
    investState = updated;
    byId("invest-refresh").disabled = investManual || ["loading", "disconnected"].includes(overview.state);
    byId("invest-job-status").textContent = investManualError ? "Не удалось запросить обновление"
      : overview.state === "loading" ? "Обновляем оценку…" : "";
    if (changed) render();
    if (!route.analytic && !route.journal && !route.invalid && (!route.account ? overview.total : portfolio?.state === "ready")) {
      if (!route.account && !route.capital && !homeSettings.masked) updateHistory(routeKey);
      updateHomeActivity(routeKey,route.account,overview.version);
    }
  } catch {
    if (request === investRequest && routeKey === location.hash && !dialog.open) {
      const summary = investState.overview;
      const previousState = summary?.state === "loading" ? summary.snapshotState : summary?.state;
      const overview = summary?.total ? {...summary, state:previousState === "ready" ? "stale" : previousState} : null;
      const portfolio = investState.routeKey === routeKey ? investState.portfolio : null;
      const analytics = route.analytic && analyticsCache?.key === requestKey ? analyticsCache.data : null;
      const updated = {overview, routeKey, portfolio, analytics, missing:false, error:true};
      if (route.analytic) analyticsError = "Связь с локальным сервисом недоступна. Показаны сохранённые данные, если они есть.";
      byId("invest-job-status").textContent = "Связь с локальным сервисом недоступна";
      byId("invest-refresh").disabled = false;
      if (JSON.stringify(updated) !== JSON.stringify(investState)) {
        investState = updated;
        render();
      }
    }
  } finally {
    if (request === investRequest) investPendingRoute = null;
  }
}

async function updateHomeActivity(key, account, version) {
  if (!Number.isInteger(version) || homePending?.key === key && homePending.version === version) return;
  const previous = homeCache?.key === key && homeCache.version === version ? homeCache : null;
  if (previous?.expires > Date.now()) return;
  const ticket = {key,version};
  homePending = ticket;
  let data = previous?.data, error = "";
  try {
    const params = account ? "?account=" + encodeURIComponent(account) : "";
    const response = await fetch("/api/invest/home/activity" + params);
    if (!response.ok) throw Error("payouts");
    const incoming = await response.json();
    if (incoming.snapshotVersion !== version) return;
    data = incoming;
  } catch {
    error = "Выплаты временно недоступны.";
  } finally {
    if (homePending === ticket) homePending = null;
  }
  if (location.hash !== key || investState.overview?.version !== version || dialog.open) return;
  const refreshPending = data?.refresh?.state === "loading";
  homeCache = {key,version,data,error,expires:Date.now() + (refreshPending ? 1500 : error ? 12000 : 45000)};
  if (JSON.stringify(data) !== JSON.stringify(previous?.data) || error !== previous?.error) render();
}

async function refreshHomeEvents() {
  const key = location.hash, route = investments.readRoute(key);
  if (homeRefreshing) return;
  homeRefreshing = true;
  homeRefreshError = "";
  render();
  try {
    const response = await fetch("/api/invest/home/events/refresh", {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({account:route.account || ""}),
    });
    if (!response.ok && key === location.hash) homeRefreshError = response.status === 429
      ? "Банк ограничил запросы. Повторите позже." : "Обновление календаря сейчас недоступно.";
  } catch {
    if (key === location.hash) homeRefreshError = "Не удалось запросить обновление календаря.";
  } finally {
    homeRefreshing = false;
    if (key === location.hash) {
      if (homeCache?.key === key) homeCache.expires = 0;
      render();
      updateInvestments();
    }
  }
}

async function refreshAnalytics(historicalPayouts=false) {
  const route = investments.readRoute(location.hash);
  const workspace=isWorkspace(route);
  const payout=route.analytic==="payouts";
  const selected=workspace?analysisUI.routeSettings(location.hash,analyticsFilters):analyticsFilters;
  const payload = {account:route.account||"",...(!payout||historicalPayouts?{from:selected.from,to:selected.to}:{})};
  const button = byId(historicalPayouts?"invest-payout-history-refresh":"invest-analytics-refresh");
  if (button) button.disabled = true;
  analyticsError = "";
  try {
    const path=workspace?"/api/invest/analysis/refresh":historicalPayouts?"/api/invest/payouts/refresh":
      payout?"/api/invest/home/events/refresh":"/api/invest/analytics/refresh";
    const response = await fetch(path, {method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify(payload)});
    if (response.status === 400) throw Error(workspace?"Проверьте счёт и диапазон до пяти лет.":"Проверьте счёт и период до 366 дней.");
    if (response.status === 429) throw Error("Т‑Инвестиции временно ограничили число запросов. Попробуйте после окончания паузы.");
    if (response.status === 409) throw Error("Другое обновление уже запущено. Подождите, пока оно завершится.");
    if (!response.ok) throw Error("Не удалось запустить обновление периода.");
  } catch (error) {
    analyticsError = error.message || "Не удалось запустить обновление периода.";
    render();
  }
  analyticsNextRead = 0;
  investPendingRoute = null;
  await updateInvestments();
  const refreshed=historicalPayouts?investState.analytics?.historicalRefresh:investState.analytics?.refresh;
  if(button?.isConnected&&refreshed?.state!=="loading")button.disabled=false;
}

async function requestJournalWork(action) {
  const filters = {...journalFilters};
  const payload = action === "report" ? {account:filters.account, from:filters.from, to:filters.to}
    : {account:filters.account};
  const path = action === "report" ? "/api/invest/report" : "/api/invest/operations/refresh";
  journalError = "";
  try {
    const response = await fetch(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
    if (!response.ok) throw Error("Unable to start investment background work");
  } catch {
    journalError = action === "report" ? "Проверьте счёт и период до 31 дня." : "Не удалось запустить загрузку журнала.";
  }
  render();
  await updateInvestments();
}

async function updateAssetMarket() {
  const target = byId("invest-asset-market");
  if (!marketInstrument || !target || !dialog.open || marketPending) return;
  const uid = marketInstrument;
  marketPending = true;
  try {
    const filters = {...journalUI.defaultFilters(), instrument:uid};
    const response = await fetch("/api/invest/market?" + journalUI.query(filters, ["instrument","from","to"]));
    if (!response.ok) throw Error("Unable to load market data");
    const markup = journalUI.renderMarket(await response.json());
    if (dialog.open && uid === marketInstrument && target.innerHTML !== markup) target.innerHTML = markup;
  } catch {
    if (dialog.open && uid === marketInstrument) target.textContent = "Рыночные данные временно недоступны.";
  } finally {
    marketPending = false;
  }
}

async function requestAssetMarket(uid) {
  const target = byId("invest-asset-market");
  const filters = {...journalUI.defaultFilters(), instrument:uid};
  marketInstrument = uid;
  try {
    const response = await fetch("/api/invest/market",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({instrument:uid, from:filters.from, to:filters.to})});
    if (!response.ok) throw Error("Unable to request market data");
    await updateAssetMarket();
  } catch {
    marketInstrument = null;
    if (target) target.textContent = "Не удалось запросить котировки.";
  }
}

async function refreshInvestments() {
  if (investManual) return;
  investManual = true;
  investManualError = false;
  byId("invest-refresh").disabled = true;
  try {
    const response = await fetch("/api/invest/refresh", {method:"POST"});
    if (!response.ok) throw Error("Unable to request an investment refresh");
    byId("invest-job-status").textContent = "Обновляем оценку…";
  } catch {
    investManualError = true;
    byId("invest-job-status").textContent = "Не удалось запросить обновление";
  } finally {
    investManual = false;
    byId("invest-refresh").disabled = false;
  }
  await updateInvestments();
}
function showSeries(id) {
  const s=series.find(item=>item.id===id);
  openedSeries=s;
  const choices=Object.entries({confirmed:"Подтвердить подписку",review:"К пересмотру",rejected:"Исключить",candidate:"Вернуть на проверку"}).filter(([key])=>key!==s.status && (key!=="review"||s.status==="confirmed"));
  byId("details").innerHTML=`<span class="badge">${escapeHtml(s.confidence)}</span><h2 id="dialog-title">${escapeHtml(s.label)}</h2>
    <p>${escapeHtml(s.reason)}</p><p class="note space">Статус: ${statusNames[s.status]} · Списано по серии: ${s.history.length
      ? amountHtml(Math.abs(sum(s.paid)),s.history[0].currency) : "—"}</p>
    <div class="actions">${choices.map(([key,label])=>`<button class="${key==="confirmed"?"decision":"light"}" data-status="${key}">${label}</button>`).join("")}</div>
    <p id="save-error" role="alert"></p><h3 class="space">Исходные списания</h3>${operationTable(s.history)}`;
  dialog.showModal();
}
async function saveDecision(status) {
  const s=openedSeries;
  const buttons=dialog.querySelectorAll("[data-status]");
  buttons.forEach(b=>b.disabled=true);
  try {
    const res=await fetch("/api/decision",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:s.id,status})});
    if(!res.ok) throw Error();
    s.status=status;
    if(openedSeries!==s||homeSettings.masked)return;
    dialog.close();
    render();
    notice.textContent="Решение сохранено: "+s.label+" · "+statusNames[status];
    view.querySelector('[data-queue="'+queue+'"]')?.focus();
  } catch {
    if(openedSeries===s && byId("save-error"))byId("save-error").textContent="Сохранить решение не удалось. Повторите попытку.";
  } finally {buttons.forEach(b=>b.disabled=false);}
}
document.addEventListener("change",e=>{
  if(e.target.id==="rp-sort")globalThis.financePlan.sort(e.target,investState.plan);
});
document.addEventListener("input",e=>{
  if(["journal-search","home-position-search","spend-search"].includes(e.target.id))dashboard.filterRows(e.target);
});

document.addEventListener("click",e=>{
  if (e.target.closest(".skip-link")) {
    e.preventDefault();
    byId("page-main").focus();
    return;
  }
  const b=e.target.closest("button");
  if(!b)return;
  const d=b.dataset;
  if(d.planAction && !homeSettings.masked && investState.routeKey===location.hash){
    globalThis.financePlan.open(d.planAction,investState.plan,dialog,updateInvestments);
    return;
  }
  if(b.id==="close")dialog.close();
  else if(b.id==="more"){
    const links=document.querySelector(".rail-links").cloneNode(true);
    links.id="menu-links";
    for(const nav of links.querySelectorAll("nav"))nav.removeAttribute("id");
    byId("details").innerHTML='<h2 id="dialog-title">Разделы</h2>';
    byId("details").append(links);
    links.addEventListener("click",event=>{if(event.target.closest("a"))dialog.close();});
    dialog.showModal();
    b.setAttribute("aria-expanded","true");
  }
  else if(d.journalItem!==undefined && !homeSettings.masked){
    const row=investState.journal?.rows[Number(d.journalItem)];
    if(!row || investState.routeKey!==location.hash)return;
    byId("details").innerHTML=journalUI.operationDetails(row,investState.overview?.accounts||[]);
    dialog.showModal();
  }
  else if(d.rowDetails!==undefined && !homeSettings.masked){
    byId("details").innerHTML=dashboard.rowDetails(b);
    dialog.showModal();
  }
  else if(d.days){
    historyDays=Number(d.days);
    render();
  }
  else if(d.forecast){
    const event=dashboard.forecasts(homeCache?.data)[Number(d.forecast)];
    if(!event||homeSettings.masked)return;
    const money=entry=>entry?.value!=null && Number.isFinite(Number(entry.value))?countFormat.format(Number(entry.value))+" "+escapeHtml(entry.currency):"Нет оценки";
    byId("details").innerHTML=`<h2 id="dialog-title">${escapeHtml(event.label||event.instrument||"Выплата")}</h2>
      <p>${event.kind==="coupon"?"Купон":"Дивиденды"} · ${escapeHtml(day(event.date))}</p>
      <p class="space">Прогноз по позициям · ${event.status==="default"?"Дефолт":money(event.snapshotEstimate)}</p>
      <p>На одну бумагу · ${money(event.amount)}</p>
      ${event.rightsDate?`<p>Реестр · ${escapeHtml(day(event.rightsDate))}</p>`:""}
      <a class="cta space" href="#invest/payouts">Все выплаты</a>`;
    dialog.showModal();
  }
  else if(d.growth){
    analysisOptions.growthChart=d.growth;
    render();
    byId(b.id)?.focus({preventScroll:true});
  }
  else if(d.payoutPanel){
    payoutPanel=d.payoutPanel;
    render();
    byId(b.id)?.focus({preventScroll:true});
  }
  else if(b.id==="review-add")openSubscription();
  else if(d.reviewSeries)openSubscription(d.reviewSeries);
  else if(d.reviewAction)subscriptionAction(d.reviewAction, d.reviewPayment);
  else if(d.reviewQueue) {
    reviewQueue = d.reviewQueue;
    render();
    view.querySelector(`[data-review-queue="${reviewQueue}"]`)?.focus();
  }
  else if(b.id==="spending-refund-find")searchRefundPurchase();
  else if(d.spendOperation)showOperation(d.spendOperation, Boolean(b.closest("dialog")));
  else if(d.investAsset!==undefined){
    if (homeSettings.masked) return;
    const position = investState.portfolio?.positions?.[Number(d.investAsset)];
    if (!position) return;
    byId("details").innerHTML = investments.assetDetails(position);
    marketInstrument = null;
    liveInstrument = position.instrumentUid;
    dialog.showModal();
    updateLiveQuote();
    byId("invest-market-request")?.addEventListener("click", () => requestAssetMarket(position.instrumentUid));
  }
  else if(b.id==="invest-journal-refresh")requestJournalWork("operations");
  else if(b.id==="invest-analytics-refresh")refreshAnalytics();
  else if(b.id==="invest-payout-history-refresh")refreshAnalytics(true);
  else if(b.id==="home-refresh-events")refreshHomeEvents();
  else if(b.id==="home-hide-money"||b.id==="privacy"){
    updateHomeSettings({masked:!homeSettings.masked});
    if(homeSettings.masked) {
      subscriptionDetailRequest++;
      spendOperationRequest++;
      notice.textContent="";
      byId("details").innerHTML="";
    }
    render();
    byId("privacy").focus({preventScroll:true});
    if(!homeSettings.masked) updateInvestments();
  }
  else if(b.id==="home-list-mode"){
    updateHomeSettings({table:!homeSettings.table&&!homeSettings.cards,cards:Boolean(homeSettings.table)});
    render();
  }
  else if(d.analyticsPane) {
    analyticsPane = d.analyticsPane;
    render();
    view.querySelector(`[data-analytics-pane="${analyticsPane}"]`)?.focus();
  }
  else if(d.analyticsPeriod) {
    analyticsFilters = analyticsUI.defaultFilters(new Date(), d.analyticsPeriod);
    analyticsError = "";
    analyticsNextRead = 0;
    updateInvestments();
  }
  else if(b.id==="invest-report-request")requestJournalWork("report");
  else if(d.investPage){journalFilters.page=d.investPage;updateInvestments();}
  else if(d.series)showSeries(d.series);
  else if(d.status)saveDecision(d.status);
  else if(d.queue){queue=d.queue;render();view.querySelector('[data-queue="'+queue+'"]').focus();}
});
document.addEventListener("keydown", event => {
  if (event.target.id === "spending-refund-search" && event.key === "Enter") {
    event.preventDefault();
    searchRefundPurchase();
  }
});
document.addEventListener("submit", event => {
  if (event.target.id === "lab-filters" || event.target.id === "lab-risk-form") {
    event.preventDefault();
    const route=investments.readRoute(location.hash);
    const values=Object.fromEntries(new FormData(event.target));
    const previous=analysisUI.routeSettings(location.hash,analyticsFilters);
    const scope=values.account??route.account;
    const filters={...previous,...values};
    if (scope !== (route.account||"") && event.target.id === "lab-filters") filters.asset="";
    const next=analysisUI.link(scope,filters);
    if(location.hash!==next)location.hash=next;
    return;
  }
  if (event.target.id === "home-goal-form") {
    event.preventDefault();
    const goal = homeTools.validateGoal(Object.fromEntries(new FormData(event.target)));
    if (!goal) {
      byId("home-goal-status").textContent = "Проверьте сумму и ставки.";
      return;
    }
    updateHomeScope({goal});
    render();
    byId("home-goal-status").textContent = "Условия сохранены.";
    byId("home-goal-form").querySelector("button").focus();
    return;
  }
  if (event.target.id === "review-edit") {
    event.preventDefault();
    const submit = event.target.querySelector('[type="submit"]');
    if (submit.disabled) return;
    try {
      const payload = reviewUI.formPayload(new FormData(event.target), openedReview);
      submit.disabled = true;
      writeSubscription(payload, true).finally(() => { submit.disabled = false; });
    } catch (error) {
      byId("review-edit-status").textContent = error.message;
    }
    return;
  }
  if (event.target.id === "spending-filters") {
    event.preventDefault();
    const route = investments.readRoute(location.hash);
    const selection = spendingUI.filters(location.hash, spendFilters);
    const values = Object.fromEntries(new FormData(event.target));
    const next = spendingUI.link(route.section, {...selection, ...values, page:"1"});
    if (location.hash !== next) location.hash = next;
    else updateSpending();
    return;
  }
  if (event.target.id === "spending-edit") {
    event.preventDefault();
    saveOperation(event.target);
    return;
  }
  if (event.target.id === "invest-analytics-filters") {
    event.preventDefault();
    const route = investments.readRoute(location.hash);
    const fields = Object.fromEntries(new FormData(event.target));
    analyticsFilters = {from:fields.from||analyticsFilters.from, to:fields.to||analyticsFilters.to};
    analyticsError = "";
    analyticsNextRead = 0;
    const next = "#invest/" + route.analytic + (fields.account ? "/" + encodeURIComponent(fields.account) : "");
    if (location.hash !== next) location.hash = next;
    else updateInvestments();
    return;
  }
  if (event.target.id !== "invest-journal-filters") return;
  event.preventDefault();
  const data = new FormData(event.target);
  const account = String(data.get("account") || "");
  journalFilters = {...Object.fromEntries(data), account, page:"1"};
  journalError = "";
  const next = account ? "#invest/operations/" + encodeURIComponent(account) : "#invest/operations";
  if (location.hash !== next) location.hash = next;
  else updateInvestments();
});
function applyHomeGoalType() {
  const income = byId("home-goal-type").value === "income";
  byId("home-goal-yield-field").hidden = !income;
  const field = byId("home-goal-yield");
  field.disabled = !income;
  field.required = income;
}
document.addEventListener("change", event => {
  if(event.target.id==="payout-account"){
    workspaceNavFocus="payout-account";
    location.hash="#invest/payouts"+(event.target.value?"/"+encodeURIComponent(event.target.value):"");
  }
  if(event.target.id==="payout-period"&&event.target.value!=="range"){
    payoutPeriod=event.target.value;
    if(payoutPeriod!=="custom"){
      analyticsFilters=analyticsUI.defaultFilters(new Date(Date.now()+3*3600000),payoutPeriod);
      analyticsNextRead=0;
      analyticsError="";
      updateInvestments();
    }
    render();
    byId("payout-period")?.focus({preventScroll:true});
  }
  if(event.target.id==="lab-section"){
    workspaceNavFocus="lab-section";
    location.hash=view.querySelectorAll(".lab-tabs a")[event.target.selectedIndex].hash;
  }
  if(event.target.id==="invest-show-inactive"){
    updateHomeSettings({showInactive:event.target.checked});
    render();
  }
  if(event.target.id==="invest-exclude-unpriced-returns"){
    updateHomeSettings({excludeUnpricedReturns:event.target.checked});
    render();
  }
  if(event.target.dataset.labRoute){
    const route=investments.readRoute(location.hash);
    const filters=analysisUI.routeSettings(location.hash,analyticsFilters);
    const isAccount=event.target.name==="account";
    workspaceNavFocus=event.target.id;
    location.hash=analysisUI.link(isAccount?event.target.value:route.account,
      {...filters,asset:isAccount?"":event.target.value});
  }
  if(event.target.dataset.lab){
    const key=event.target.dataset.lab;
    analysisOptions[key]=event.target.type==="checkbox"?event.target.checked:event.target.value;
    render();
  }
  if(event.target.dataset.labPreset&&event.target.value!=="range"){
    const route=investments.readRoute(location.hash);
    const preset=event.target.value;
    const accounts=(investState.overview?.accounts||[]).filter(a=>route.account?a.id===route.account:
      investments.visibleAccount(a,homeSettings.showInactive));
    const filters=analysisUI.routeSettings(location.hash,analyticsFilters);
    workspaceNavFocus=preset==="custom"?"lab-from":event.target.id;
    const next=analysisUI.link(route.account,{...filters,...(preset==="custom"?{}:analysisUI.period(preset,new Date(),accounts)),preset});
    if(location.hash!==next)location.hash=next;
  }
  if (event.target.dataset.watchQuote) {
    const route = investments.readRoute(location.hash);
    const current = new Set(homeSettings.scopes?.[currentHomeKey(route)]?.watch || []);
    if (event.target.checked) current.add(event.target.dataset.watchQuote);
    else current.delete(event.target.dataset.watchQuote);
    updateHomeScope({watch:[...current]});
    render();
  }
  if (event.target.id === "home-goal-type") applyHomeGoalType();
  if (event.target.id === "home-list-sort") {
    updateHomeSettings({sort:event.target.value});
    render();
  }
  if (event.target.dataset.homeFilter) {
    homeFilters[event.target.dataset.homeFilter] = event.target.type === "checkbox" ? event.target.checked : event.target.value;
    render();
  }
  if (event.target.id === "review-calendar-month") {
    reviewMonth = event.target.value;
    render();
    byId("review-calendar-month")?.focus();
  }
  if (event.target.id === "confidence") {
    confidence = event.target.value;
    render();
    byId("confidence")?.focus();
  }
  if (event.target.id === "analytics-structure") {
    analyticsStructure = event.target.value;
    render();
  }
  if (event.target.id === "analytics-payout-kind") {
    payoutKind = event.target.value;
    render();
  }
});
window.addEventListener("hashchange",()=>{
  homeRefreshError = "";
  if(dialog.open)dialog.close();
  marketInstrument = null;
  liveInstrument = null;
  openedOperation = null;
  openedReview = null;
  subscriptionDetailRequest++;
  spendOperationRequest += 1;
  const route = investments.readRoute(location.hash);
  if (route.journal) journalFilters = {...journalFilters, account:route.account || "", page:"1"};
  if (route.analytic) analyticsError = "";
  notice.textContent="";
  render();
  updateInvestments();
  updateSpending();
  updateSubscriptionReview();
  watchInvestments();
  if(workspaceNavFocus){
    byId(workspaceNavFocus)?.focus({preventScroll:true});
    workspaceNavFocus="";
  }else if (location.hash !== "#page-main") {
    byId("page-main").focus({preventScroll:true});
    window.scrollTo(0,0);
  }
});
async function start() {
  try {
    const response=await fetch("/api/snapshot");
    if(!response.ok)throw Error();
    const data=await response.json();
    operations=data.operations;
    const lookup=new Map(operations.map(o=>[o.id,o]));
    series=data.series.map(s=>{
      const history=s.operations.map(id=>lookup.get(id)).sort((a,b)=>b.occurred.localeCompare(a.occurred)||b.id-a.id);
      return {...s,history,paid:history.filter(op=>op.status==="Ок" && op.cents<0)};
    });
    series.sort((a,b)=>Number(b.confidence==="Выраженный повтор")-Number(a.confidence==="Выраженный повтор")
      ||b.history.length-a.history.length||(b.history[0]?.occurred || "").localeCompare(a.history[0]?.occurred || ""));
    if (investments.readRoute(location.hash).section !== "invest") render();
    updateSpending();
    updateSubscriptionReview();
    return true;
  } catch {
    if (!operations.length && !homeSettings.masked &&
        !["invest","settings"].includes(investments.readRoute(location.hash).section)) {
      view.innerHTML='<h1>История недоступна</h1><p>Проверьте запуск Finance Hub и обновите страницу.</p>';
    }
    return false;
  }
}

const checkTime = new Intl.DateTimeFormat("ru-RU", {
  day:"2-digit", month:"2-digit", hour:"2-digit", minute:"2-digit", timeZone:"Europe/Moscow"
});
const sourceStates = {
  waiting:"Ожидание помощника Chrome", working:"Загрузка CSV",
  login:"Требуется вход в Т-Банк", unavailable:"Выгрузка недоступна",
  error:"Не удалось импортировать CSV", ok:"Синхронизировано"
};
let loadedAt, checking = false;
async function updateSync(manual = false) {
  if (checking) return;
  checking = true;
  try {
    const response = await fetch("/api/sync", {method: manual ? "POST" : "GET"});
    if (!response.ok) throw Error();
    const sync = await response.json();
    const stamp = sync.last_success || null;
    const checked = sync.last_check ? " · Проверка " + checkTime.format(new Date(sync.last_check)) : "";
    const next = Date.parse(sync.next_check) > Date.now() ? " · Следующая " + checkTime.format(new Date(sync.next_check)) : "";
    const connected = sync.bridge_seen && Date.now() - Date.parse(sync.bridge_seen) < 180000;
    const stateLabel = sync.problem || sourceStates[sync.state];
    const helper = connected || sync.state === "waiting" ? "" : " · Ожидание помощника Chrome";
    byId("sync-state").textContent = stateLabel + checked + next + helper;
    byId("refresh").disabled = sync.state === "working";
    if (loadedAt !== stamp && !dialog.open && await start()) {
      loadedAt = stamp;
      byId("coverage").textContent = stamp && sync.start && sync.end
        ? `Последняя выгрузка ${day(sync.start)} – ${day(sync.end)} · Импорт ${checkTime.format(new Date(stamp))} МСК`
        : "Охват выгрузки пока не подтверждён";
    }
  } catch {
    byId("sync-state").textContent = "Сервис обновления недоступен";
    byId("refresh").disabled = false;
    if (loadedAt === undefined) await start();
  } finally {
    checking = false;
  }
}
dialog.addEventListener("close",()=>{
  if(dialog.open)return;
  byId("more").setAttribute("aria-expanded","false");
  openedReview = null;
  openedSeries = null;
  openedOperation = null;
  subscriptionDetailRequest++;
  spendOperationRequest++;
  byId("details").innerHTML="";
});
byId("refresh").addEventListener("click", () => updateSync(true));
byId("invest-refresh").addEventListener("click", refreshInvestments);
const initialSection = investments.readRoute(location.hash).section;
const initialRoute = investments.readRoute(location.hash);
if (initialRoute.journal) journalFilters.account = initialRoute.account || "";
renderNavigation(initialSection);
if (initialSection === "invest" || initialSection === "settings" || homeSettings.masked) render();
updateInvestments();
updateSpending();
updateSubscriptionReview();
updateSync();
watchInvestments();
setInterval(updateInvestments, 1800);
setInterval(updateAssetMarket, 2200);
setInterval(() => updateSync(), 10000);
setInterval(() => {
  if (reviewModel?.items.some(item => ["queued", "running"].includes(item.ai?.refreshState || item.ai?.state))) {
    updateSubscriptionReview(false, true);
  }
}, 5000);
