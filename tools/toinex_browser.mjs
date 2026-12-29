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
  const orders = process.env.FINANCE_TEST_ORDERS === "1";
  async function run(width) {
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
    page.setDefaultTimeout(10000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("console", event => { if (event.text().includes("Content Security Policy")) errors.push(event.text()); });
    const click = name => page.getByRole("button", {name, exact: true}).click();
    const frame = page.frameLocator("iframe");
    const dashboard = () => frame.locator("#view .ranking").first().waitFor();
    const navigate = async (root, hash) => {
      if (await root.locator("#more").isVisible()) {
        await root.locator("#more").click();
        await root.locator('#menu-links a[href="' + hash + '"]').click();
      } else {
        await root.locator('.rail a[href="' + hash + '"]').last().click();
      }
    };
    const compare = async () => {
      const local = await ctx.newPage();
      const origin = process.env.FINANCE_LOCAL;
      await local.route("**/*", route => route.request().url().startsWith(origin + "/") ? route.continue() : route.abort());
      local.on("pageerror", error => errors.push(error.message));
      local.setDefaultTimeout(8000);
      await local.goto(origin);
      await local.locator("#view .ranking").first().waitFor();
      if (orders) {
        for (const [root, tab] of [[local, local], [frame, page]]) {
          await navigate(root, "#invest");
          await root.locator('#view a[href="#invest/A"]').first().click();
          const buy = root.locator('[data-plan-action="buy"]');
          const cancel = tab.waitForResponse(response => response.url().endsWith("/api/invest/replenishment") &&
            response.request().method() === "POST" && response.request().postDataJSON().action === "cancel");
          await buy.click();
          await root.locator("#rp-no").click();
          assert.equal((await cancel).status(), 200);
          await buy.click();
          await root.locator("#rp-yes").click();
          await root.getByText("Результат отправки").waitFor();
          await root.locator("#close").click();
          await navigate(root, "#spend");
        }
        await local.close();
        return;
      }
      for (const [hash, name, selector] of [
        ["#spend", "spending", ".ranking"],
        ["#spend/analytics", "spending-analysis", ".ranking"],
        ["#spend/operations", "operations", "[data-spend-operation]"],
        ["#subscriptions", "subscriptions", "#review-add"],
        ["#invest", "investments", 'a[href="#invest/demo"]'],
        ["#invest/capital", "capital", ".invest-headline"],
        ["#invest/analytics", "analysis", "#invest-analytics-refresh"],
        ["#invest/payouts", "payouts", "#payout-account"],
        ["#invest/operations", "journal", 'a[href^="/api/invest/operations.csv"]'],
        ["#settings", "settings", "#invest-show-inactive"],
      ]) {
        for (const root of [local, frame]) {
          await navigate(root, hash);
          await root.locator(selector).first().waitFor();
          await root.locator("body").evaluate(() => document.fonts.ready);
          assert.ok(await root.locator("body").evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        }
        if (hash.startsWith("#invest")) {
          for (const root of [local, frame]) await root.getByText("Сверяем оценку и журнал", {exact: true}).waitFor();
        }
        await page.waitForTimeout(600);
        if (hash !== "#settings") {
          assert.equal(await frame.locator("#view").innerText(), await local.locator("#view").innerText());
        }
        const file = width > 390 && process.env.FINANCE_SCREENSHOTS;
        const capture = (tab, kind) => tab.screenshot({animations: "disabled",
          path: file ? file + "/" + width + "-" + name + "-" + kind + ".png" : undefined});
        const original = await capture(local, "local");
        const candidate = await capture(page, "portal");
        console.log(width, name, original.equals(candidate) ? "equal" : "different");
        if (hash === "#invest") {
          for (const root of [local, frame]) {
            await root.locator('#view a[href="#invest/A"]').first().click();
            await root.locator('[data-plan-action="buy"]').waitFor();
            assert.equal(await root.locator('[data-plan-action="buy"]').isDisabled(), root === frame);
            await root.locator('[data-plan-action="edit"]').click();
            await root.locator('[data-weight="0"]').fill("20");
            await root.locator('[data-weight="1"]').fill("30");
            await root.locator('[data-sm="save"]:enabled').waitFor();
            if (root === frame) page.once("dialog", dialog => width === 1366 ? dialog.accept() : dialog.dismiss());
            if (root === local && width !== 1366) await root.locator("#close").click();
            else {
              await root.locator('[data-sm="save"]').click();
              if (width === 1366) await root.getByText("Стратегия сохранена").waitFor();
              await root.locator("#close").click();
            }
            await navigate(root, "#invest");
            await root.locator('#view a[href="#invest/demo"]').first().click();
            await root.locator(".invest-portfolio-heading").waitFor();
            await root.locator("[data-invest-asset]").first().click();
            const quote = root.locator("#invest-live-quote");
            await quote.waitFor();
            const first = await quote.innerText();
            await quote.filter({hasNotText: first}).waitFor();
            await root.locator("#close").click();
            await root.locator("#privacy").click();
            assert.equal(await root.locator("#privacy").getAttribute("aria-pressed"), "true");
            await root.locator("#privacy").click();
          }
        }
        if (hash === "#invest/operations") {
          const exports = [];
          for (const [root, tab] of [[local, local], [frame, page]]) {
            const downloaded = tab.waitForEvent("download", {timeout: 5000});
            await root.getByText("Экспорт CSV", {exact:true}).click();
            const csv = await downloaded;
            assert.equal(csv.suggestedFilename(), "finance-hub-operations.csv");
            exports.push(readFileSync(await csv.path(), "utf8"));
          }
          assert.deepEqual(exports[0], exports[1]);
          assert.match(exports[0], /demo/);
        }
      }
      for (const [root, tab] of [[local, local], [frame, page]]) {
        await navigate(root, "#spend/operations");
        const operation = root.locator("[data-spend-operation]").first();
        await operation.click();
        await root.locator('#spending-edit [name="category"]').fill("Демо-категория");
        await root.locator('#spending-edit [type="submit"]').click();
        await operation.getByText(/Демо-категория/).waitFor();
        await navigate(root, "#subscriptions");
        await root.locator('[data-review-queue="confirmed"]').click();
        await root.locator(".series").filter({hasText: "Кинотеатр"}).click();
        await root.locator('#review-edit [name="amount"]').fill("420");
        await root.locator('#review-edit [type="submit"]').click();
        await root.getByText("Изменения сохранены.").waitFor();
        await root.locator("#close").click();
        await root.locator("#review-add").click();
        await root.locator('#review-edit [name="label"]').fill("Демо-подписка " + width);
        await root.locator('#review-edit [name="amount"]').fill("500");
        await root.locator('#review-edit [name="cadence"]').selectOption("месяц");
        await root.locator('#review-edit [name="nextDate"]').fill("2027-01-10");
        await root.locator('#review-edit [type="submit"]').click();
        await root.getByText("Изменения сохранены.").waitFor();
        await root.locator("#close").click();
        await navigate(root, "#spend");
        const refresh = tab.waitForResponse(r => r.url().endsWith("/api/sync") && r.request().method() === "POST");
        await root.locator("#refresh").click();
        assert.equal((await refresh).status(), 200);
      }
      await local.close();
    };
    const settings = async () => {
      if (await frame.locator("#more").isVisible()) {
        await frame.locator("#more").click();
        await frame.locator('#menu-links a[href="#settings"]').click();
      } else {
        await frame.locator('.rail a[href="#settings"]').click();
      }
    };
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
    await page.goto(base + "/workspace#invest/operations");
    await title("Вход");
    assert.equal(new URL(page.url()).pathname, "/");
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
    await frame.locator('a[href^="/api/invest/operations.csv"]').first().waitFor();
    await page.evaluate(() => { location.hash = "#spend"; });
    await dashboard();
    await compare();
    await frame.locator("#privacy").click();
    await frame.getByText("Суммы скрыты", {exact:true}).waitFor();
    assert.equal(await page.evaluate(() => document.cookie), "");
    await page.waitForFunction(() => localStorage.getItem("finance-hub.device"));
    assert.ok(await page.evaluate(() => {
      const data = localStorage.getItem("finance-hub.device");
      return sessionStorage.length === 0 && localStorage.length === 1 && !data.includes("masked");
    }));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.evaluate(() => window.dispatchEvent(new Event("pagehide")));
    assert.equal(await page.locator("iframe").count(), 0);
    await page.evaluate(() => window.dispatchEvent(new Event("pageshow")));
    await frame.getByText("Суммы скрыты", {exact:true}).waitFor();
    const unmasked = page.waitForResponse(response => response.url().endsWith("/access/preferences") &&
      response.request().postDataJSON().save?.includes('"masked":false'));
    await frame.locator("#privacy").click();
    await unmasked;
    await dashboard();
    const other = await ctx.newPage();
    await other.goto(base);
    await other.getByRole("heading", {name: "Разблокировать"}).waitFor();
    assert.equal(await other.locator("iframe").count(), 0);
    await other.close();
    await page.bringToFront();
    // Force the first mask update to arrive after the server has put the window to sleep.
    await page.route("**/access/preferences", async route => {
      const sleeping = page.waitForResponse(base + "/access/sleep");
      await page.evaluate(() => window.dispatchEvent(new Event("pagehide")));
      await sleeping;
      await route.continue();
    }, {times: 1});
    const rejected = page.waitForResponse(base + "/access/preferences");
    await frame.locator("#privacy").click();
    assert.equal((await rejected).status(), 401);
    const saved = page.waitForResponse(base + "/access/preferences");
    await page.evaluate(() => window.dispatchEvent(new Event("pageshow")));
    assert.equal((await saved).status(), 200);
    await frame.getByText("Суммы скрыты", {exact:true}).waitFor();
    const route = new URL(page.url()).hash;
    assert.ok(route);
    await page.reload();
    await title("Разблокировать");
    await pin.fill("123456");
    await pin.press("Enter");
    await frame.getByText("Суммы скрыты", {exact:true}).waitFor();
    assert.equal(await frame.locator("body").evaluate(() => location.hash), route);
    await frame.locator("#privacy").click();
    await dashboard();
    if (orders) {
      // Block storage and delay the frame until the failed save has settled.
      await page.evaluate(() => {
        Object.defineProperty(window, "localStorage", {configurable: true, get() { throw new DOMException("Blocked"); }});
      });
      await frame.locator("#privacy").click();
      await frame.getByText("Суммы скрыты", {exact:true}).waitFor();
      for (let i = 0; i < 2; i++) {
        const retried = page.waitForResponse(base + "/access/preferences");
        await page.route("**/workspace", async route => {
          await retried;
          await route.continue();
        }, {times: 1});
        await page.evaluate(() => window.dispatchEvent(new Event("pagehide")));
        await page.evaluate(() => window.dispatchEvent(new Event("pageshow")));
        await frame.getByText("Суммы скрыты", {exact:true}).waitFor();
      }
      await page.evaluate(() => { delete window.localStorage; });
      await frame.locator("#privacy").click();
      await dashboard();
    }
    await settings();
    await frame.getByText("Устройства", {exact:true}).click();
    await page.getByText("Это устройство").waitFor();
    await click("Заблокировать");
    await title("Разблокировать");
    await pin.fill("123456");
    await pin.press("Enter");
    await dashboard();
    await settings();
    await page.route("**/access/logout", async route => {
      await page.evaluate(() => {
        Object.defineProperty(document, "hidden", {configurable: true, value: true});
        document.dispatchEvent(new Event("visibilitychange"));
      });
      await route.continue();
    });
    const previous = await page.evaluate(() => window.processedStates);
    await frame.getByText("Выйти", {exact:true}).click();
    await returnToForeground(page, previous);
    assert.equal((await ctx.cookies()).length, 0);
    assert.deepEqual(errors, []);
    console.log(width + "px OK");
    await ctx.close();
  }
  await run(Number(process.env.FINANCE_TEST_WIDTH));
} finally {
  await browser.close();
}
