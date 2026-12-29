import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {createRequire} from "node:module";

const {chromium} = createRequire(import.meta.url)("playwright");
const base = process.argv[2];
const codes = readFileSync(0, "utf8").split("\n");
async function returnToForeground(page, previous) {
  // A response event alone precedes the application's JSON handler.
  await page.waitForFunction(count => window.processedStates > count, previous, {polling: 50});
  assert.equal(await page.locator("form").count(), 0);
  const next = page.waitForResponse(base + "/access/state");
  await page.evaluate(() => {
    Object.defineProperty(document, "hidden", {configurable: true, value: false});
    document.dispatchEvent(new Event("visibilitychange"));
  });
  assert.equal((await next).status(), 200);
  await page.getByRole("heading", {name: "Вход"}).waitFor();
}

const browser = await chromium.launch({
  executablePath: process.env.FINANCE_CHROME,
  args: ["--disable-background-networking", "--disable-sync", "--no-first-run"]
});
try {
  for (const width of [390, 820, 1366]) {
    const ctx = await browser.newContext({viewport: {width, height: 850}, serviceWorkers: "block"});
    await ctx.route("**/*", route => route.request().url().startsWith(base + "/") ? route.continue() : route.abort());
    await ctx.addInitScript(() => {
      window.processedStates = 0;
      const read = Response.prototype.json;
      Response.prototype.json = async function () {
        const result = await read.call(this);
        if (this.url.endsWith("/access/start")) {
          // Run after the microtasks that consume this response.
          setTimeout(() => { window.processedStates++; }, 0);
        }
        return result;
      };
    });
    const page = await ctx.newPage();
    const click = name => page.getByRole("button", {name, exact: true}).click();
    const pin = page.locator('[name="pin"]');
    const login = page.locator('[name="login"]');
    const code = page.locator('[name="code"]');
    const title = name => page.getByRole("heading", {name, exact: true}).waitFor();
    const background = await ctx.newPage();
    await background.addInitScript(() => {
      Object.defineProperty(document, "hidden", {configurable: true, value: true});
    });
    await background.goto(base);
    await returnToForeground(background, 0);
    await background.close();
    await page.goto(base);
    await title("Вход");
    assert.equal(await code.count(), 0);
    assert.equal(await pin.count(), 0);
    assert.equal(await login.evaluate(el => getComputedStyle(el).fontSize), "16px");
    assert.ok(await page.locator("button").evaluateAll(nodes => nodes.every(el => el.clientHeight >= 44)));
    await login.fill("example");
    await page.locator('[name="password"]').fill("synthetic password");
    await click("Войти");
    await title("Подтверждение");
    assert.equal(await login.count(), 0);
    assert.equal(await page.locator('[name="password"]').count(), 0);
    assert.equal(await pin.count(), 0);
    assert.equal(await code.getAttribute("inputmode"), "numeric");
    assert.equal(await code.getAttribute("autocomplete"), "one-time-code");
    await click("Использовать резервный код");
    await code.fill(codes.shift());
    await page.evaluate(() => window.dispatchEvent(new Event("pagehide")));
    assert.equal(await page.locator("form").count(), 0);
    await page.evaluate(() => window.dispatchEvent(new Event("pageshow")));
    await code.waitFor();
    assert.equal(await login.count(), 0);
    assert.equal((await code.inputValue()).length, 24);
    // Force a background round trip while the recovery code is still in flight.
    await page.route("**/access/step", async route => {
      await page.evaluate(() => {
        window.dispatchEvent(new Event("pagehide"));
        window.dispatchEvent(new Event("pageshow"));
      });
      await route.continue();
    }, {times: 1});
    await code.press("Enter");
    await title("Разблокировать");
    assert.equal(await code.count(), 0);
    assert.equal((await ctx.cookies()).length, 0);
    assert.equal(await pin.evaluate(el => getComputedStyle(el).fontSize), "16px");
    await pin.fill("123456");
    await pin.press("Enter");
    await title("Траты за месяц");
    assert.equal(await page.evaluate(() => document.cookie), "");
    assert.equal(await page.evaluate(() => localStorage.length + sessionStorage.length), 0);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.evaluate(() => window.dispatchEvent(new Event("pagehide")));
    assert.equal(await page.locator(".cards").count(), 0);
    await page.evaluate(() => window.dispatchEvent(new Event("pageshow")));
    await title("Инвестиции");
    const other = await ctx.newPage();
    await other.goto(base);
    await other.getByRole("heading", {name: "Разблокировать"}).waitFor();
    assert.equal(await other.locator(".cards").count(), 0);
    await other.close();
    await page.bringToFront();
    await page.reload();
    await title("Разблокировать");
    await pin.fill("123456");
    await pin.press("Enter");
    await title("Подписки");
    await click("Устройства");
    await page.getByText("Это устройство").waitFor();
    await click("Заблокировать");
    await title("Разблокировать");
    await pin.fill("123456");
    await pin.press("Enter");
    await title("Подписки");
    await page.route("**/access/logout", async route => {
      await page.evaluate(() => {
        Object.defineProperty(document, "hidden", {configurable: true, value: true});
        document.dispatchEvent(new Event("visibilitychange"));
      });
      await route.continue();
    });
    const previous = await page.evaluate(() => window.processedStates);
    await click("Выйти");
    await returnToForeground(page, previous);
    assert.equal((await ctx.cookies()).length, 0);
    console.log(width + "px OK");
    await ctx.close();
  }
} finally {
  await browser.close();
}
