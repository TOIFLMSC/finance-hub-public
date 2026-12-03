import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {URL} from "node:url";
import vm from "node:vm";

const context = vm.createContext({});
vm.runInContext(readFileSync(new URL("./subscription-review.js", import.meta.url), "utf8"), context);
const {render, editor, formPayload} = context.financeSubscriptionReview;

test("annual charge and monthly equivalent are labeled separately", () => {
  const model = {items:[], start:"2027-01-01", end:"2027-12-31", factFrom:"2027-01-01", factTo:"2027-01-01",
    totals:{RUB:{actual:0, monthly:30000, forecast:360000, savings:0}}, coverage:{state:"partial"},
    calendar:[{id:"demo", label:"<annual>", date:"2027-01-10", cents:360000, currency:"RUB"}]};
  const html = render(model, "confirmed", "2027-01");
  assert.match(html, /Месячный эквивалент[\s\S]*?<strong>300\s+₽/);
  assert.match(html, /10\.01\.2027[\s\S]*?&lt;annual&gt;[\s\S]*?3\s*600\s+₽/);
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
