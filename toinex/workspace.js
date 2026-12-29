"use strict";
// The parent authenticates the window. The key lives only in this frame's closure.
(() => {
  const origin = location.origin;
  if (parent === window) return;
  const settings = parent.financeSettings;
  Object.defineProperty(window, "localStorage", {value: {
    getItem: key => settings[key] ?? null,
    setItem: (key, value) => {
      settings[key] = String(value);
      parent.postMessage({settings: settings[key]}, origin);
    }
  }});
  const send = action => parent.postMessage(action, origin);
  let unlock;
  const ready = new Promise(resolve => { unlock = resolve; });
  window.addEventListener("message", event => {
    if (parent !== window && event.source === parent && event.origin === origin && event.data?.windowToken) {
      unlock(event.data.windowToken);
    }
  });
  const request = window.fetch.bind(window);
  window.fetch = async (path, options = {}) => {
    const url = new URL(path, origin);
    if (url.origin !== origin || !url.pathname.startsWith("/api/")) throw Error("Forbidden route");
    const headers = new Headers(options.headers);
    headers.set("X-Finance", "1");
    headers.set("X-Window", await ready);
    if (options.method === "POST" && !options.body) {
      options.body = "{}";
      headers.set("Content-Type", "application/json");
    }
    if (url.pathname === "/api/invest/replenishment" && options.method === "POST" &&
        JSON.parse(options.body).action === "apply" && !window.confirm("Сохранить стратегию для будущих планов докупки?")) {
      throw Error("Сохранение отменено.");
    }
    const response = await request(url, {...options, headers, cache: "no-store", mode: "same-origin", redirect: "error"});
    if (response.status === 401) send("lock");

    return response;
  };
  // The native EventSource API cannot attach the per-window header.
  window.EventSource = class extends EventTarget {
    constructor(path) {
      super();
      if (path !== "/api/invest/updates") throw Error("Forbidden stream");
      const poll = async () => {
        try {
          const response = await fetch("/api/invest/status");
          if (!response.ok) throw Error();
          const data = await response.text();
          if (this.timer) this.dispatchEvent(new MessageEvent("message", {data}));
        } catch {
          if (this.timer) this.dispatchEvent(new Event("error"));
        }
      };
      this.timer = setInterval(poll, 5000);
      poll();
    }
    close() {
      clearInterval(this.timer);
      this.timer = null;
    }
  };
  document.addEventListener("DOMContentLoaded", () => {
    const panel = document.createElement("article");
    panel.className = "panel preferences";
    const title = document.createElement("h2");
    title.textContent = "Доступ";
    panel.append(title);
    for (const [action, label] of [["devices", "Устройства"], ["lock", "Заблокировать"], ["logout", "Выйти"]]) {
      const control = document.createElement("button");
      control.type = "button";
      control.textContent = label;
      control.onclick = () => send(action);
      panel.append(control);
    }
    document.querySelector("#settings").append(panel);
  });
  document.addEventListener("click", async event => {
    const link = event.target.closest("a");
    if (link?.target === "_blank" && link.closest("dialog") &&
        !window.confirm("При переходе в другую вкладку несохранённые изменения могут пропасть. Открыть ссылку?")) {
      event.preventDefault();
      return;
    }
    if (!link?.matches('a[href^="/api/invest/operations.csv?"]')) return;
    event.preventDefault();
    try {
      const response = await fetch(link.href);
      if (!response.ok) throw Error();
      const download = document.createElement("a");
      download.download = "finance-hub-operations.csv";
      download.href = URL.createObjectURL(await response.blob());
      download.click();
      setTimeout(() => URL.revokeObjectURL(download.href), 1000);
    } catch {
      document.querySelector("#notice").textContent = "Не удалось скачать журнал.";
    }
  });
})();
