const content = document.querySelector("#content");
const alert = document.querySelector('[role="alert"]');
let token = "";
let generation = 0;
let hiddenAt = 0;
let lastAction = 0;
let sleep;
let leaving = false;
let pendingForm;
let submission;
let pendingError = "";
let mode;
let step = "";
let frame;
window.financeSettings = {};
const preferenceKey = "finance-hub.device";
const settingsKey = "finance-hub.investment-home";
let saving = Promise.resolve();
let pendingSettings;
const flow = Array.from(crypto.getRandomValues(new Uint8Array(32)), n => n.toString(16).padStart(2, "0")).join("");

function element(tag, text = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

function button(text, handler, style = "secondary") {
  const node = element("button", text);
  node.type = "button";
  node.className = style;
  node.onclick = handler;
  return node;
}

async function call(action, data, windowToken = token) {
  const headers = {"X-Finance": "1"};
  if (windowToken) headers["X-Window"] = windowToken;
  if (["start", "step", "state"].includes(action)) {
    headers["X-Flow"] = flow;
    if (step) headers["X-Step"] = step;
  }
  const options = {headers, cache: "no-store", mode: "same-origin", redirect: "error"};
  if (data) {
    options.method = "POST";
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(data);
    options.keepalive = ["lock", "sleep", "logout"].includes(action);
  }
  const response = await fetch("/access/" + action, options);
  const result = await response.json();
  if (!response.ok) throw Object.assign(new Error(), {status: response.status, result});
  return result;
}

function clear() {
  generation++;
  if (frame) {
    frame.remove();
    frame = null;
  }
  document.querySelector("main").hidden = false;
  content.replaceChildren();
  alert.textContent = "";
}

function field(form, name, title, type, autocomplete, max = 512) {
  const label = element("label", title);
  const input = element("input");
  Object.assign(input, {type, name, autocomplete, maxLength: max, required: true, spellcheck: false,
    autocapitalize: "none"});
  if (max === 6 || name === "pin") {
    input.inputMode = "numeric";
    input.pattern = "[0-9]{6}";
  }
  label.append(input);
  form.append(label);
  return input;
}

function formFor() {
  const form = element("form");
  form.append(element("h1", {full: "Вход", code: "Подтверждение", pin: "Разблокировать"}[mode]));
  if (mode === "full") {
    field(form, "login", "Логин", "text", "username", 96);
    field(form, "password", "Пароль", "password", "current-password");
  }
  if (mode === "code") {
    const code = field(form, "code", "Код Google Authenticator", "text", "one-time-code", 6);
    const toggle = button("Использовать резервный код", () => {
      const backup = code.maxLength === 6;
      code.value = "";
      code.maxLength = backup ? 24 : 6;
      code.pattern = backup ? "[0-9a-f]{24}" : "[0-9]{6}";
      code.inputMode = backup ? "text" : "numeric";
      code.autocomplete = backup ? "off" : "one-time-code";
      code.parentElement.firstChild.textContent = backup ? "Резервный код · 24 символа" : "Код Google Authenticator";
      toggle.textContent = backup ? "Использовать Google Authenticator" : "Использовать резервный код";
      code.focus();
    }, "switch");
    form.append(toggle);
  }
  const pin = mode === "pin" && field(form, "pin", "PIN · 6 цифр", "password", "off");
  if (pin) {
    // Keep the entire paste so an overlong value cannot become a valid PIN by truncation.
    pin.oninput = pin.onchange = event => {
      if (!event.isComposing && pin.validity.valid) form.requestSubmit();
    };
  }
  const submit = element("button", {full: "Войти", code: "Продолжить", pin: "Разблокировать"}[mode]);
  form.append(submit);
  form.onsubmit = event => {
    event.preventDefault();
    if (submit.disabled || form.parentNode !== content || hiddenAt || document.hidden) return;
    if (pin && !pin.validity.valid) return;
    const data = Object.fromEntries(new FormData(form));
    if (pin) pin.value = "";
    if (form.elements.password) form.elements.password.value = "";
    for (const field of form.elements) field.disabled = true;
    alert.textContent = "";
    pendingError = "";
    submission = submitStep(form, data).finally(() => {
      for (const field of form.elements) field.disabled = false;
      submission = null;
    });
  };
  content.append(form);
  form.querySelector("input").focus({preventScroll: true});
}

async function submitStep(form, data) {
  try {
    const result = await call("step", data);
    pendingForm = null;
    if (!result.window) {
      ({mode, step} = result);
      if (!hiddenAt && !document.hidden) {
        clear();
        formFor();
      }
      return;
    }
    step = "";
    if (hiddenAt || document.hidden) {
      await call("lock", {}, result.window).catch(() => {});
      return;
    }
    token = result.window;
    lastAction = Date.now();
    await show();
  } catch (error) {
    if (error.status === 409) {
      step = "";
      pendingForm = null;
      if (!hiddenAt && !document.hidden) begin("Срок входа истёк. Начните заново.");
      return;
    }
    if (error.status === 401 && error.result?.step) step = error.result.step;
    if (form.elements.pin) form.elements.pin.value = "";
    if (form.elements.code) form.elements.code.value = "";
    const errors = {full: "Проверьте логин и пароль.", code: "Проверьте код.", pin: "Проверьте PIN."};
    pendingError = error.status === 429 ? "Слишком много попыток. Подождите и повторите." :
      error.status === 401 || error.status === 400 ? errors[mode] : "Нет связи. Повторите попытку.";
    if (!hiddenAt && !document.hidden) {
      alert.textContent = pendingError;
      for (const field of form.elements) field.disabled = false;
      (form.elements.password || form.elements.code || form.elements.pin).focus();
    }
  }
}

async function begin(message = "") {
  clear();
  step = "";
  const current = generation;
  try {
    const result = await call("start", {});
    if (current !== generation) return;
    ({mode, step} = result);
    if (document.hidden) hide();
    else {
      formFor();
      alert.textContent = message;
    }
  } catch (error) {
    if (current !== generation) return;
    if (error.status === 429) alert.textContent = "Слишком много попыток. Подождите и повторите.";
    content.append(button("Повторить подключение", () => begin()));
  }
}

async function exit(action = "lock") {
  if (leaving) return;
  leaving = true;
  clear();
  const key = token;
  token = "";
  history.replaceState(null, "", location.pathname);
  window.financeSettings = {};
  pendingSettings = undefined;
  hiddenAt = 0;
  try {
    await call(action, {}, key);
    if (action === "logout") {
      try { localStorage.removeItem(preferenceKey); } catch { /* Device already revoked. */ }
    }
  } catch {
    if (action === "logout") {
      alert.textContent = "Выход не подтверждён.";
      content.append(button("Повторить выход", () => {
        token = key;
        leaving = false;
        exit("logout");
      }));
      return;
    }
  }
  leaving = false;
  begin();
}

function saveSettings(data) {
  const key = token;
  pendingSettings = data;
  saving = saving.then(async () => {
    if (key !== token || hiddenAt || pendingSettings !== data) return;
    const result = await call("preferences", {save: data}, key);
    if (token === key && pendingSettings === data) {
      localStorage.setItem(preferenceKey, result.sealed);
      pendingSettings = undefined;
    }
  }).catch(() => {
    const notice = frame?.contentDocument?.querySelector("#notice");
    if (notice) notice.textContent = "Настройки не сохранены.";
  });
}

async function dashboard() {
  const version = generation;
  await saving;
  if (generation !== version || hiddenAt) return;
  try {
    // A queued save may have lost the race with sleep. The current window's
    // privacy setting takes priority over an older copy on disk.
    if (pendingSettings !== undefined) saveSettings(pendingSettings);
    let sealed;
    if (window.financeSettings[settingsKey] === undefined) {
      try { sealed = localStorage.getItem(preferenceKey); } catch { /* Keep settings in memory. */ }
    }
    if (sealed) {
      const result = await call("preferences", {open: sealed});
      if (generation !== version || hiddenAt) return;
      window.financeSettings[settingsKey] = result.settings;
    }
  } catch (error) {
    if (generation !== version || hiddenAt) return;
    if (error.status === 401) return exit();
    if (error.status !== 403 && error.status !== 400) {
      alert.textContent = "Не удалось загрузить настройки.";
      content.append(button("Повторить", () => show()));
      return;
    }
    try { localStorage.removeItem(preferenceKey); } catch { /* Storage unavailable. */ }
  }
  document.querySelector("main").hidden = true;
  frame = element("iframe");
  frame.title = "Finance Hub";
  frame.name = "finance-workspace";
  const current = frame;
  frame.onload = () => {
    if (current !== frame) return;
    if (!frame.contentDocument) return exit();
    const child = frame.contentWindow;
    if (child.location.href === "about:blank") return;
    if (child.location.pathname !== "/workspace") return exit();
    child.postMessage({windowToken: token}, location.origin);
    child.addEventListener("hashchange", () => {
      history.replaceState(null, "", location.pathname + child.location.hash);
    });
    listenForActivity(child.document);
  };
  document.body.append(frame);
  // A native frame navigation cannot carry custom headers. Keep the window
  // credential in the same-origin request body, outside the URL.
  const form = element("form");
  Object.assign(form, {hidden: true, method: "post", action: "/workspace" + location.hash, target: frame.name});
  const field = element("input");
  Object.assign(field, {type: "hidden", name: "window", value: token});
  form.append(field);
  document.body.append(form);
  form.submit();
  form.remove();
}

window.addEventListener("hashchange", () => {
  if (!frame?.contentDocument) return;
  const child = frame.contentWindow;
  if (child.location.pathname === "/workspace" && child.location.hash !== location.hash) {
    child.location.hash = location.hash;
  }
});

window.addEventListener("message", event => {
  if (!frame || event.source !== frame.contentWindow || event.origin !== location.origin) return;
  if (event.data?.settings) saveSettings(event.data.settings);
  if (event.data === "devices") show(true);
  if (event.data === "lock" || event.data === "logout") exit(event.data);
});

async function show(devices = false, target = "") {
  clear();
  if (!devices) return dashboard();
  const current = generation;
  const actions = element("div");
  actions.className = "actions";
  actions.append(button("Вернуться в Finance Hub", () => show()),
    button("Заблокировать", () => exit()), button("Выйти", () => exit("logout")));
  content.append(element("h1", "Устройства"), actions);
  try {
    const result = target ? await call("revoke", {target}) : await call("devices");
    if (current !== generation || document.hidden) return;
    const list = element("section");
    for (const device of result.devices) {
      const row = element("div");
      row.className = "device";
      row.append(element("span", device.name + " · " + device.id.slice(-6) + " · " + new Date(device.used * 1000).toLocaleString("ru-RU", {
        timeZone: "Europe/Moscow", dateStyle: "short", timeStyle: "short"
      }) + (device.current ? " · Это устройство" : "")));
      if (!device.current) row.append(button("Завершить", () => show(true, device.id)));
      list.append(row);
    }
    content.append(list);
    if (result.devices.length > 1) content.append(button("Завершить все остальные", () => show(true, "others")));
  } catch (error) {
    if (current !== generation) return;
    if (error.status === 401) return exit();
    alert.textContent = "Данные временно недоступны.";
    content.append(button("Повторить", () => show(devices)));
  }
}

function hide() {
  if (leaving || hiddenAt) return;
  pendingForm = content.querySelector("form");
  if (pendingForm?.elements.password) pendingForm.elements.password.value = "";
  pendingError = alert.textContent;
  clear();
  hiddenAt = Date.now();
  if (token) sleep = call("sleep", {}).catch(() => false);
}

async function resume() {
  if (!hiddenAt || document.hidden || leaving) return;
  const current = generation;
  if (!token) {
    await submission;
    if (current !== generation || document.hidden || !hiddenAt) return;
    const state = step && await call("state").catch(() => null);
    if (current !== generation || document.hidden || !hiddenAt) return;
    const form = pendingForm;
    pendingForm = null;
    const fresh = Date.now() - hiddenAt < 300000;
    hiddenAt = 0;
    if (fresh && state?.mode === mode) {
      if (form) {
        content.append(form);
        form.querySelector("input").focus({preventScroll: true});
      } else {
        formFor();
      }
      alert.textContent = pendingError;
      return;
    }
    return begin();
  }
  const saved = await sleep;
  if (current !== generation || document.hidden) return;
  if (!saved || Date.now() - hiddenAt >= 300000) return exit();
  try {
    await call("resume", {});
    if (generation === current && !document.hidden) {
      hiddenAt = 0;
      show();
    }
  } catch {
    if (generation === current) exit();
  }
}

document.addEventListener("visibilitychange", () => document.hidden ? hide() : resume());
window.addEventListener("pagehide", hide);
window.addEventListener("pageshow", resume);
function checkWindow(action) {
  const current = generation;
  call(action, {}).catch(() => {
    if (current === generation && !hiddenAt) exit();
  });
}
function listenForActivity(doc) {
  for (const type of ["pointerdown", "keydown", "wheel", "touchmove", "scroll"]) {
    doc.addEventListener(type, event => {
      if (!event.isTrusted || !token || hiddenAt || document.hidden || Date.now() - lastAction < 12000) return;
      lastAction = Date.now();
      checkWindow("active");
    }, {capture: true, passive: true});
  }
}
listenForActivity(document);
setInterval(() => {
  if (token && !hiddenAt && !document.hidden) checkWindow("check");
}, 30000);
begin();
