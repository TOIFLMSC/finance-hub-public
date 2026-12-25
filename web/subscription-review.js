"use strict";

globalThis.financeSubscriptionReview = (() => {
  const escape = value => String(value ?? "").replace(/[&<>"']/g, char => ({
    "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;",
  })[char]);
  const number = new Intl.NumberFormat("ru-RU", {maximumFractionDigits:2});
  const month = new Intl.DateTimeFormat("ru-RU", {month:"long", year:"numeric", timeZone:"UTC"});
  const day = value => value ? value.slice(0, 10).split("-").reverse().join(".") : "—";
  const status = {candidate:"На проверку", confirmed:"Подтверждённые", review:"К пересмотру", canceled:"Отменённые", rejected:"Исключённые"};
  const kind = {subscription:"Подписка", recurring:"Другой регулярный платёж", oneoff:"Разовая покупка", unknown:"Тип не определён"};
  const periods = ["день","неделя","месяц","квартал","год"];
  const amount = (cents, currency) => cents == null || !currency ? "—" :
    `${number.format(cents / 100)} ${currency === "RUB" ? "₽" : escape(currency)}`;
  const option = ([value,label], current) => `<option value="${escape(value)}"${value === current ? " selected" : ""}>${escape(label)}</option>`;
  const options = (entries, current) => entries.map(item => option(item, current)).join("");
  const researchLabels = {determined:"Определено ИИ", needs_review:"На согласование", unavailable:"ИИ-разбор недоступен",
    queued:"В очереди на ИИ-разбор", running:"ИИ разбирает платёж"};
  const researchReasons = {public_name_unverified:"Публичное название продавца не удалось безопасно определить.",
    intermediary:"Посредник принимает оплату за разные услуги. Уточните, за что было списание.",
    insufficient_public_evidence:"Открытых сведений недостаточно для однозначного совпадения с платежом.",
    research_incomplete:"ИИ не завершил разбор. Проверьте платёж вручную.",
    model_uncertain:"ИИ оставил решение за вами.",
    provider_unavailable:"OpenAI временно недоступен. Разберите платёж вручную или повторите проверку при следующем запуске."};

  function decisionLabel(item) {
    if (item.decisionSource === "manual") return "Вручную";
    if (item.ai?.state === "determined" && ["queued", "running"].includes(item.ai.refreshState)) return "Определено ИИ · на перепроверке";
    return researchLabels[item.ai?.state] || "";
  }

  function researchDetails(item) {
    const label = decisionLabel(item);
    if (!label) return "";
    const ai = item.ai || {};
    const links = (ai.sources || []).filter(source => typeof source === "string" && /^https:\/\/[^\s]+$/u.test(source));
    return `<div class="note space"><strong>${label}</strong>${ai.service ? ` · ${escape(ai.service)}` : ""}
      ${ai.checkedAt && ["determined","needs_review","unavailable"].includes(ai.state) ? ` · ${day(ai.checkedAt)}` : ""}
      ${researchReasons[ai.reason] ? `<p>${researchReasons[ai.reason]}</p>` : ""}
      ${ai.explanation ? `<p>${escape(ai.explanation)}</p>` : ""}
      ${links.length ? `<ul>${links.map((link,index) => `<li><a href="${escape(link)}" target="_blank" rel="noopener noreferrer">Источник ${index + 1}</a></li>`).join("")}</ul>` : ""}</div>`;
  }

  function inQueue(item, key) {
    if (key === "canceled") return Boolean(item.cancelDate);
    if (key === "review") return item.warning || (item.status === "review" && !item.cancelDate);
    return item.status === key && !item.cancelDate;
  }

  function summary(model) {
    const entries = Object.entries(model.totals);
    const display = key => entries.map(([currency, values]) => amount(values[key], currency)).join(" · ") || "—";
    const estimated = entries.filter(([,values]) => values.observed > 0)
      .map(([currency,values]) => amount(values.observed,currency));
    return `<article class="panel subscription-summary"><div><span>Факт · ${day(model.factFrom)} – ${day(model.factTo)}</span>
      <strong>${display("actual")}</strong></div><div><span>Месячный эквивалент</span><strong>${display("monthly")}</strong></div>
      <div><span>Прогноз · до ${day(model.end)}</span><strong>${display("forecast")}</strong></div>
      <div><span>Возможная экономия за период</span><strong>${display("savings")}</strong></div></article>
      ${model.coverage.state !== "complete" ? '<p class="note space">Охват фактических списаний за период неполный или ещё не подтверждён.</p>' : ""}
      ${estimated.length ? `<p class="note space">Списания по дате операции без подтверждённой проводки · ${estimated.join(" · ")}</p>` : ""}`;
  }

  function calendarView(model, filter) {
    const months = Array.from(new Set([model.start.slice(0, 7), ...model.calendar.map(item => item.date.slice(0, 7))]));
    const selected = months.includes(filter) ? filter : months[0];
    const payments = model.calendar.filter(item => item.date.startsWith(selected));
    return `<article class="panel space"><div class="between"><h2>Календарь ожидаемых платежей</h2>
      <label>Месяц <select id="review-calendar-month">${options(months.map(value => [value, month.format(new Date(value + "-01T00:00:00Z"))]), selected)}</select></label></div>
      ${payments.length ? `<div class="spend-table"><table><thead><tr><th>Дата</th><th>Подписка</th><th>Сумма</th></tr></thead>
        <tbody>${payments.map(row => `<tr><td>${day(row.date)}</td><td><button class="link" type="button" data-review-series="${escape(row.id)}" data-review-date="${escape(row.date)}">
        ${escape(row.label)}</button>${row.review ? '<small class="stack">К пересмотру</small>' : ""}</td><td>${amount(row.cents, row.currency)}</td></tr>`).join("")}
        </tbody></table></div>` : '<p class="empty">В этом месяце ожидаемых платежей нет.</p>'}</article>`;
  }

  function render(model, queue, calendarMonth) {
    const items = model.items.filter(item => inQueue(item, queue));
    return `<div class="section-head"><h1>Подписки</h1><button id="review-add" class="light" type="button">Добавить подписку</button></div>
      ${summary(model)}<div class="review-layout"><article class="panel space"><h2>Регулярные платежи</h2>
      <div class="actions" role="group" aria-label="Очередь подписок">${Object.entries(status).map(([key,label]) =>
        `<button class="light" type="button" data-review-queue="${key}" aria-pressed="${key === queue}">${label} · ${model.items.filter(item => inQueue(item, key)).length}</button>`).join("")}</div>
      <div class="list">${items.map(item => `<button class="series" type="button" data-review-series="${escape(item.id)}">
        <span class="movement-label"><i class="symbol" aria-hidden="true">↻</i><strong>${escape(item.label)}</strong><small>${escape(kind[item.kind])} · ${escape(item.category || "Без категории")}
        ${decisionLabel(item) ? ` · ${decisionLabel(item)}` : ""}${item.cancelDate ? ` · Отменена с ${day(item.cancelDate)}` : ""}
        ${item.warning ? " · Списание после отмены" : ""}</small></span>
        <span class="end"><b>${amount(item.amount, item.currency)}</b><small>${escape(item.cadence)}</small></span></button>`).join("")
        || '<p class="empty">В очереди пока нет записей.</p>'}</div></article>${calendarView(model, calendarMonth)}</div>`;
  }

  function candidates(items, selected = "") {
    return options([["","Выберите списание"], ...items.map(item => [String(item.id),
      [day(item.date), item.label, amount(-item.cents,item.currency), item.account].filter(Boolean).join(" · ")])], selected);
  }

  function editor(item = null) {
    const current = item || {label:"", kind:"subscription", status:"confirmed", currency:"RUB", amount:null, payments:[]};
    const fields = `<label>Название<input name="label" value="${escape(current.label)}" required maxlength="120"></label>
      <label>Тип<select name="kind">${options(Object.entries(kind), current.kind)}</select></label>
      <label>Категория<input name="category" value="${escape(current.category)}" maxlength="120"></label>
      <label>Статус<select name="status">${options(Object.entries(status).filter(([key]) => key !== "canceled"), current.status)}</select></label>
      <label>Сумма<input name="amount" inputmode="decimal" value="${current.amount == null ? "" : escape(String(current.amount / 100).replace(".", ","))}"></label>
      <label>Валюта<input name="currency" maxlength="3" value="${escape(current.currency)}"></label>
      <label>Периодичность<select name="cadence">${options([["","Не определена"], ...periods.map(value => [value,value])], current.cadence || "")}</select></label>
      <label>Дата следующего списания<input type="date" name="nextDate" value="${escape(current.nextDate)}"></label>`;
    return `<h2 id="dialog-title">${item ? escape(item.label) : "Добавить подписку"}</h2>
      ${item?.reason ? `<p class="sub">${escape(item.reason)}</p>` : ""}${item?.warning ? '<p class="note space">После даты отмены обнаружено новое списание.</p>' : ""}
      ${item ? researchDetails(item) : ""}
      <form id="review-edit"><div class="filters space">${fields}</div><button class="light" type="submit">Сохранить</button></form>
      ${item ? `<div class="actions"><button type="button" class="light" data-review-action="reconsider">Отметить к пересмотру</button>
        ${item.cancelDate ? `<span class="note">Отменена с ${day(item.cancelDate)}</span><button type="button" class="light" data-review-action="restore">Снять отметку</button>`
        : '<label>Отмена с даты<input type="date" id="review-cancel-date"></label><button type="button" class="light" data-review-action="cancel">Сохранить дату отмены</button>'}</div>
        <h3 class="space">Связанные платежи</h3>${item.payments.length ? `<ul class="analytics-list">${item.payments.map(payment =>
          `<li><span>${day(payment.date)} · ${escape(payment.label)} · ${escape(payment.account)} · ${escape(payment.status)}
          ${payment.posted && payment.posted !== payment.date ? `<small class="stack">Проведён ${day(payment.posted)}</small>` : ""}</span><b>${amount(payment.cents,payment.currency)}</b>
          <button class="light" type="button" data-review-action="unlink" data-review-payment="${payment.id}">Отвязать</button></li>`).join("")}</ul>` : '<p class="note">Связанных платежей пока нет.</p>'}
        <div class="actions"><label>Поиск платежа<input type="search" id="review-link-query" maxlength="120"></label>
          <button class="light" type="button" data-review-action="search">Найти</button>
          <label>Платёж<select id="review-link-choice">${candidates(item.linkCandidates || [])}</select></label>
          <button class="light" type="button" data-review-action="link">Привязать</button></div>` : ""}
      <p class="note" id="review-edit-status" role="status"></p>`;
  }

  function formPayload(form, item) {
    const raw = String(form.get("amount") || "").trim();
    if (raw && !/^\d{1,10}(?:[.,]\d{1,2})?$/.test(raw)) throw Error("Укажите сумму с точностью до копейки.");
    const [whole, fraction=""] = raw.replace(",", ".").split(".");
    const fields = {label:String(form.get("label") || "").trim(), kind:form.get("kind"), status:form.get("status"),
      category:String(form.get("category") || "").trim() || null, amount:raw ? Number(whole) * 100 + Number(fraction.padEnd(2,"0")) : null,
      currency:String(form.get("currency") || "").trim().toUpperCase() || null, cadence:form.get("cadence") || null,
      nextDate:form.get("nextDate") || null};
    if (!item) return {action:"create", ...fields};
    const changed = Object.fromEntries(Object.entries(fields).filter(([name,value]) =>
      value !== (name === "cadence" && !periods.includes(item.cadence) ? null : item[name])));
    return {action:"update", id:item.id, version:item.version, ...changed};
  }

  function restoreDraft(form, payload) {
    for (const name of ["label", "kind", "category", "status", "amount", "currency", "cadence", "nextDate"]) {
      if (!Object.hasOwn(payload, name)) continue;
      const field = form.elements.namedItem(name);
      const value = payload[name];
      field.value = value == null ? "" : name === "amount" ? String(value / 100).replace(".", ",") : value;
    }
  }

  return {render, editor, candidates, formPayload, restoreDraft};
})();
