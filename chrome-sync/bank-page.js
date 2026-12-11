export function periodSearches(start, end) {
  const first = "rangeStart=" + Date.parse(start + "T00:00:00.000+03:00");
  const last = "rangeEnd=" + Date.parse(end + "T23:59:59.999+03:00");
  return ["", "?" + first + "&" + last, "?" + last + "&" + first];
}

/* Executed only in the inactive operations tab created for the current job. */
export async function prepareCsv(start, end, allowedSearches) {
  if (location.origin !== "https://www.tbank.ru" ||
      location.pathname !== "/mybank/operations/" || !allowedSearches.includes(location.search)) return "unavailable";

  const visible = el => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== "hidden";
  const normalize = value => value.trim().replace(/\s+/g, " ");
  const label = el => {
    const ids = el.getAttribute("aria-labelledby")?.trim().split(/\s+/) ?? [];
    const referenced = ids.map(id => document.getElementById(id)?.textContent || "").join(" ").trim();
    return normalize(referenced || el.getAttribute("aria-label") || el.innerText || el.title || el.textContent || "");
  };
  const elements = (selector, root = document) => [...root.querySelectorAll(selector)].filter(visible);
  const controls = (root = document) => elements('button,[role="button"]', root);
  const unique = list => list.length === 1 ? list[0] : null;
  const button = (name, root = document) => unique(controls(root).filter(el => label(el) === name));
  const wait = async (probe, timeout = 3500) => {
    const until = Date.now() + timeout;
    do {
      const found = probe();
      if (found) return found;
      await new Promise(resolve => setTimeout(resolve, 100));
    } while (Date.now() < until);
    return null;
  };
  const exportNames = ["Открыть меню для экспорта операций","Экспорт операций"];
  const exportButton = () => unique(controls().filter(el => exportNames.includes(label(el))));
  const pressed = el => el && ["aria-pressed","aria-checked"].some(attr => el.getAttribute(attr) === "true");
  function scopeOk() {
    const buttons = controls();
    const products = unique(buttons.filter(el =>
      label(el) === "Счета и карты" ||
      (label(el) === "Выбор счета и карты" && normalize(el.innerText || "") === "Счета и карты")));
    if (!products || pressed(products)) return false;
    if (label(products) === "Выбор счета и карты" && products.getAttribute("aria-pressed") !== "false") return false;
    const hiddenTransfers = buttons.some(el => label(el) === "Без переводов" && pressed(el));
    return document.hidden && allowedSearches.includes(location.search) && !hiddenTransfers;
  }
  const months = ["янв", "фев", "мар", "апр", "ма", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"];
  const dateLabel = value => /^(сегодня|вчера|за неделю|за месяц|эта неделя|этот месяц|период)$/i.test(value) ||
    /^(?:(?:от |с )?\d{1,2}\s+)?(?:янв|фев|мар|апр|май|мая|июн|июл|авг|сен|окт|ноя|дек)/i.test(value) ||
    /^\d{1,2}\s*[–−—-]\s*\d{1,2}\s+/.test(value);
  const periodLabel = el => label(el).replace(/^Фильтр периода:\s*/u, "");
  const trigger = () => unique(controls().filter(el => dateLabel(periodLabel(el))));
  // The export button is already visible in the loading skeleton. The date
  // and product chips acquire their labels only after the accounts load.
  if (!await wait(() => exportButton() && scopeOk() && trigger(), 25000)) {
    if (button("Войти")) return "login";
    if (!exportButton()) return "no_export";
    return scopeOk() ? "date_control" : "products";
  }
  async function applyCalendarRange() {
    trigger().click();
    const calendar = await wait(() => unique(elements('[role="application"]').filter(el =>
      el.querySelector('[role="gridcell"][data-date]'))));
    if (!calendar) return "calendar";
    const fullMonths = ["январь","февраль","март","апрель","май","июнь",
      "июль","август","сентябрь","октябрь","ноябрь","декабрь"];
    function settledGrid() {
      const headings = elements('header,[role="banner"]', calendar);
      const headers = headings.map(h => label(h).toLowerCase().match(
        /(январь|февраль|март|апрель|май|июнь|июль|август|сентябрь|октябрь|ноябрь|декабрь)\s+(\d{4})(?!\d)/u
      )).filter(Boolean);
      if (headers.length !== 1 || elements('[role="grid"]', calendar).length > 1) return null;
      const [, name, year] = headers[0];
      const month = year + "-" + String(fullMonths.indexOf(name)+1).padStart(2,"0");
      const cells = elements('[role="gridcell"][data-date]',calendar);
      const dates = cells.map(el => el.getAttribute("data-date"));
      // The old and new grids briefly coexist during a page turn. Adjacent-month
      // padding in the old grid can also contain the exact target date.
      if (!dates.length || new Set(dates).size !== dates.length ||
          dates.filter(d => d.startsWith(month+"-")).length <= dates.length/2) return null;
      return {month,cells};
    }
    const cellFor = (state,date) => unique(state.cells.filter(el => el.getAttribute("data-date") === date));
    const disabled = el => el.disabled || el.getAttribute("aria-disabled") === "true" ||
      !!el.closest?.('[inert],[aria-hidden="true"],[aria-disabled="true"],[disabled]');
    async function pick(date, allowAdjacent = false) {
      const targetMonth = date.slice(0,7);
      let state = await wait(settledGrid);
      for (let steps = 0; state && steps < 240; steps++) {
        if (!document.hidden) return false;
        const cell = cellFor(state,date);
        // The bank shows selectable days of the next month in the last row.
        // Keep the first endpoint on screen when this grid contains both dates.
        if (state.month === targetMonth || (allowAdjacent && cell && !disabled(cell))) {
          if (!cell || disabled(cell)) return false;
          const dayButton = cell.querySelector?.('button,[role="button"]');
          if (dayButton && disabled(dayButton)) return false;
          (dayButton || cell).click();
          return !!await wait(() => {
            const current = settledGrid();
            return current && cellFor(current,date)?.getAttribute("aria-selected") === "true";
          });
        }
        const previous = state.month;
        const arrow = button(targetMonth < previous ? "Назад" : "Вперёд", calendar);
        if (!arrow || disabled(arrow)) return false;
        arrow.click();
        state = await wait(() => {
          const current = settledGrid();
          return current && current.month !== previous && current;
        });
      }
      return false;
    }

    if (!await pick(start)) return "start_date";
    if (!await pick(end, true)) return "end_date";
    const finalGrid = settledGrid();
    const selectedInFinalGrid = date => cellFor(finalGrid,date)?.getAttribute("aria-selected") === "true";
    if (!finalGrid || !selectedInFinalGrid(end) ||
        (cellFor(finalGrid,start) && !selectedInFinalGrid(start)))
      return "endpoints";
    const done = button("Готово", calendar) || button("Готово");
    if (!done || disabled(done) || !document.hidden) return "dates_apply";
    done.click();
  }

  function correctRange() {
    const current = trigger();
    if (!current) return false;
    const s = periodLabel(current).toLowerCase().replace(/[.\u00a0]/g, " ");
    const parts = s.split(/\s*[−–—-]\s*/);
    const matches = (part, day, monthOptional = false) => {
      const hit = part.trim().match(/^(\d{1,2})(?:\s+([а-яё]+))?(?:\s+(\d{4}))?$/u);
      if (!hit || +hit[1] !== Number(day.slice(8))) return false;
      const month = months[Number(day.slice(5,7))-1];
      return (hit[2] ? hit[2].startsWith(month) : monthOptional) && (!hit[3] || hit[3] === day.slice(0,4));
    };
    if (parts.length === 1 && start === end) {
      const moscowDay = offset => new Date(Date.now() + 10800000 + offset * 86400000).toISOString().slice(0,10);
      if (s === "сегодня") return start === moscowDay(0);
      if (s === "вчера") return start === moscowDay(-1);
      return matches(parts[0].replace(/^(?:сегодня|вчера),\s*/,""), start);
    }
    return parts.length === 2 && matches(parts[0], start, start.slice(0,7) === end.slice(0,7)) && matches(parts[1], end);
  }
  if (!location.search && !correctRange()) {
    const failure = await applyCalendarRange();
    if (failure) return failure;
  }
  if (!await wait(correctRange)) return "range_label";
  if (!scopeOk()) return "products";
  const share = exportButton();
  if (!share) return "no_export";
  share.click();
  const csvItem = () => unique(elements('[role="menuitem"]').filter(el => label(el) === "Скачать в CSV"));
  if (await wait(csvItem, 1200)) return "ready";
  if (!document.hidden || !scopeOk() || !correctRange()) return "range_label";
  // The bank's keyboard menu also supports Enter on the export button.
  share.dispatchEvent(new KeyboardEvent("keydown", {key:"Enter",code:"Enter",bubbles:true,cancelable:true}));
  return await wait(csvItem) ? "ready" : "csv_menu";
}

/* Tag just the requested file. Downloads from unrelated tabs cannot claim a job.
   Some export menus create a temporary blob link and click it programmatically. */
export function clickCsv(marker, allowedSearches) {
  if (!document.hidden || location.origin !== "https://www.tbank.ru" ||
      location.pathname !== "/mybank/operations/" || !allowedSearches.includes(location.search)) return false;
  // Injected separately in the main world. Use the same accessible name as prepareCsv.
  const label = el => {
    const ids = el.getAttribute("aria-labelledby")?.trim().split(/\s+/) ?? [];
    const referenced = ids.map(id => document.getElementById(id)?.textContent || "").join(" ").trim();
    return (referenced || el.getAttribute("aria-label") || el.innerText || el.title || el.textContent || "")
      .trim().replace(/\s+/g, " ");
  };
  const choice = [...document.querySelectorAll('[role="menuitem"]')].filter(el =>
    el.getClientRects().length && getComputedStyle(el).visibility !== "hidden" && label(el) === "Скачать в CSV");
  if (choice.length !== 1) return false;
  const item = choice[0];
  const proto = HTMLAnchorElement.prototype;
  const originalClick = proto.click;
  const originalDispatch = proto.dispatchEvent;
  const clickDescriptor = Object.getOwnPropertyDescriptor(proto,"click");
  const dispatchDescriptor = Object.getOwnPropertyDescriptor(proto,"dispatchEvent");
  let inMenuClick = true;
  function tag(anchor) {
    if (!document.hidden || location.pathname !== "/mybank/operations/" || !allowedSearches.includes(location.search)) {
      clear();
      return;
    }
    if (!(anchor instanceof HTMLAnchorElement)) return;
    const href = anchor.href;
    const isBlob = href.startsWith("blob:" + location.origin + "/");
    const isCsvData = /^data:(?:text|application)\/csv[;,]/i.test(href);
    const allowed = isBlob || isCsvData || /^data:application\/octet-stream[;,]/i.test(href) ||
      href.startsWith(location.origin + "/");
    const csvName = /\.csv$/i.test(anchor.download);
    if (!allowed || !(csvName || isCsvData || (inMenuClick && !anchor.download) ||
        anchor === item || item.contains(anchor) || anchor.contains(item))) return;
    const previousName = anchor.getAttribute("download");
    anchor.download = marker;
    clear();
    // Let the native click consume the name, then restore a reusable menu link.
    setTimeout(() => {
      if (anchor.download !== marker) return;
      if (previousName === null) anchor.removeAttribute("download");
      else anchor.download = previousName;
    },0);
  }
  function visibilityChanged() { if (!document.hidden) clear(); }
  function tagEvent(event) { tag(event.target.closest?.("a[href]")); }
  const click = function(...args) { tag(this); return originalClick.apply(this,args); };
  const dispatch = function(event) {
    if (event.type === "click") tag(this);
    return originalDispatch.call(this,event);
  };
  document.addEventListener("click",tagEvent,true);
  document.addEventListener("visibilitychange",visibilityChanged);
  proto.click = click;
  proto.dispatchEvent = dispatch;
  const clear = () => {
    document.removeEventListener("click",tagEvent,true);
    document.removeEventListener("visibilitychange",visibilityChanged);
    if (proto.click === click) {
      if (clickDescriptor) Object.defineProperty(proto,"click",clickDescriptor); else delete proto.click;
    }
    if (proto.dispatchEvent === dispatch) {
      if (dispatchDescriptor) Object.defineProperty(proto,"dispatchEvent",dispatchDescriptor); else delete proto.dispatchEvent;
    }
  };
  try {
    tag(item.closest("a[href]") || item.querySelector("a[href]"));
    item.click();
    inMenuClick = false;
    setTimeout(clear,15000);
    return true;
  } catch {
    clear();
    return false;
  }
}
