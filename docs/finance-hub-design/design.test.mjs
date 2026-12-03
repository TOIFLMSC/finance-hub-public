import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { URL } from "node:url";
import vm from "node:vm";

function mockup() {
  const element = { addEventListener() {}, setAttribute() {}, querySelector() {} };
  const document = { getElementById: () => element, querySelector: () => element, addEventListener() {} };
  const context = vm.createContext({
    document, location: { hash: "#invest" }, window: { addEventListener() {} },
    ResizeObserver: class { observe() {} },
  });
  for (const name of ["demo.js", "design.js"]) {
    vm.runInContext(readFileSync(new URL(name, import.meta.url), "utf8"), context, { filename: name });
  }
  return (source) => vm.runInContext(source, context);
}

test("mockup charts match the daily headline and November closing snapshot", () => {
  const run = mockup();
  run('chartTasks = []; state.investRange = "week"; growthChart("all", true)');
  assert.equal(run('chartTasks[0].lines[0].values.at(-1) - chartTasks[0].lines[0].values.at(-2)'), 9420);
  assert.equal(run('chartTasks[0].lines[0].values[4]'), 2820500);
  assert.equal(run('detailedReport("all").includes(currency(chartTasks[0].lines[0].values[4]))'), true);
  assert.equal(run('detailedReport("all").includes(currency(valuationAt("all", demoDate)))'), false);
});

test("partial portfolio history and external flows follow dated coverage", () => {
  const run = mockup();
  for (const range of ["year", "quarter"]) {
    for (const scope of ["all", "reserve"]) {
      run(`chartTasks = []; state.investRange = "${range}"; growthChart("${scope}", true)`);
      assert.equal(run(`chartTasks[0].lines[0].values.find(Number.isFinite)`), run(`valuationAt("${scope}", "2026-10-04")`));
      assert.equal(run('chartTasks[0].labels[chartTasks[0].lines[0].values.findIndex(Number.isFinite)]'), "4 окт");
      assert.equal(run('chartTasks[1].lines[0].values.at(-1)'), scope === "all" ? 42000 : 0);
    }
  }
});

test("a spending account filter leaves subscription evidence intact", () => {
  const run = mockup();
  const history = run('subscriptionDetail("music")');
  assert.match(history, /История списаний/);
  assert.match(history, /9 ноя/);
  run('state.expenseAccount = "joint"');
  assert.equal(run('subscriptionDetail("music")'), history);
});
