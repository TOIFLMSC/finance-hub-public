import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {URL} from "node:url";
import vm from "node:vm";

const context = vm.createContext({});
vm.runInContext(readFileSync(new URL("./subscription-review.js", import.meta.url), "utf8"), context);
const {render, editor, formPayload, restoreDraft} = context.financeSubscriptionReview;

test("annual charge and monthly equivalent are labeled separately", () => {
  const model = {items:[], start:"2027-01-01", end:"2027-12-31", factFrom:"2027-01-01", factTo:"2027-01-01",
    totals:{RUB:{actual:0, monthly:30000, forecast:360000, savings:0}}, coverage:{state:"partial"},
    calendar:[{id:"demo", label:"<annual>", date:"2027-01-10", cents:360000, currency:"RUB"}]};
  const html = render(model, "confirmed", "2027-01");
  assert.match(html, /Месячный эквивалент[\s\S]*?<strong>300\s+₽/);
  assert.match(html, /10\.01\.2027[\s\S]*?&lt;annual&gt;[\s\S]*?3\s*600\s+₽/);
  assert.match(html, /data-review-series="demo" data-review-date="2027-01-10"/);
  assert.match(html, /Охват фактических списаний за период неполный/);
});

test("manual form serializes a free plan and the exact optimistic edit version", () => {
  const form = new Map(Object.entries({label:"Free", status:"confirmed", kind:"subscription", currency:"rub",
    amount:"0,00", cadence:"год", nextDate:"2027-01-10"}));
  assert.equal(formPayload(form).amount, 0);
  assert.equal(formPayload(form).currency, "RUB");
  const payload = formPayload(form, {...formPayload(form), id:"exact", version:9, label:"Before"});
  assert.equal(payload.version, 9);
  assert.equal(payload.label, "Free");
  assert.equal(Object.hasOwn(payload,"amount"), false);
});

test("late charges remain visible beside a saved cancellation date", () => {
  const markup = editor({label:"Annual", kind:"subscription", status:"confirmed", cancelDate:"2026-10-31",
    warning:"charge_after_cancel", payments:[{id:1,cents:-100,currency:"RUB",label:"Annual",date:"2026-11-01",status:"Ок"}]});
  assert.match(markup,/После даты отмены обнаружено новое списание/);
  assert.match(markup,/Отменена с 31\.10\.2026/);
  assert.match(markup,/data-review-payment="1"/);
});

test("AI result displays its origin and escaped search evidence, while manual decisions stay distinct", () => {
  const item = {label:"Public merchant", kind:"subscription", status:"confirmed", payments:[], decisionSource:"ai",
    ai:{state:"determined", checkedAt:"2026-12-03", service:"Premium", explanation:"<main>",
      sources:["https://www.spotify.com/premium/?a=1&b=2", "javascript:alert(1)"]}};
  const html = editor(item);
  assert.match(html,/Определено ИИ.*Premium[\s\S]*03\.12\.2026/);
  assert.match(html,/&lt;main&gt;/);
  assert.match(html,/href="https:\/\/www.spotify.com\/premium\/\?a=1&amp;b=2"[^>]+rel="noopener noreferrer"/);
  assert.doesNotMatch(html,/javascript:/);
  assert.match(editor({...item, decisionSource:"manual", ai:undefined}),/Вручную/);
  assert.match(editor({...item, decisionSource:null, ai:{state:"needs_review", reason:"public_name_unverified"}}),/На согласование/);
});

test("restoring an outdated draft keeps its changed fields and leaves fresh evidence visible", () => {
  const fields = {label:{value:"Fresh"}, amount:{value:"20"}, category:{value:"New provider category"}};
  restoreDraft({elements:{namedItem:name => fields[name]}}, {label:"My label", amount:12345, version:2});
  assert.equal(fields.label.value, "My label");
  assert.equal(fields.amount.value, "123,45");
  assert.equal(fields.category.value, "New provider category");
});

test("an uncertain earlier verdict stays on review while it is recalculated", () => {
  const html = editor({label:"Public merchant", kind:"unknown", status:"candidate", payments:[],
    ai:{state:"needs_review", refreshState:"queued", reason:"model_uncertain"}});
  assert.match(html,/На согласование/);
  assert.doesNotMatch(html,/Определено ИИ/);
});
