import {prepareCsv, clickCsv, periodSearches} from "./bank-page.js";

const bridge = "http://127.0.0.1:8765/api/bridge/";
const desktopUpload = "http://127.0.0.1:8766/upload";
const operations = "https://www.tbank.ru/mybank/operations/";
const alarm = "finance-hub-bridge";
const safeId = /^[A-Za-z0-9_-]{1,80}$/;
const maxDownloadAge = 10 * 60 * 1000;
const sleep = ms => new Promise(resolve => setTimeout(resolve,ms));
let busy = false;
let naming = Promise.resolve();

async function post(action, data) {
  const response = await fetch(bridge + action, {
    method: "POST", headers: {"Content-Type":"application/json"},
    body: JSON.stringify(data), credentials:"omit", cache:"no-store",
    redirect:"error", signal:AbortSignal.timeout(8000)
  });
  if (!response.ok) throw new Error("Bridge unavailable");
  return response;
}

function fileMarker(id) { return "financehub-job-" + id + ".csv"; }
function expectedName(id) { return "FinanceHub/" + id + ".csv"; }
function bankDownload(url) {
  return typeof url === "string" && (url.startsWith("blob:https://www.tbank.ru/") ||
    url.startsWith("https://www.tbank.ru/") ||
    /^data:(?:text\/csv|application\/csv|application\/octet-stream)[;,]/i.test(url));
}

chrome.downloads.onDeterminingFilename.addListener((item, suggest) => {
  const leaf = item.filename.split(/[\\/]/).at(-1);
  const match = /^financehub-job-([A-Za-z0-9_-]{1,80})\.csv$/.exec(leaf);
  if (!match || !bankDownload(item.url)) return;
  naming = naming.then(async () => {
    const [{job},{transfer,outbox}] = await Promise.all([
      chrome.storage.session.get("job"), chrome.storage.local.get(["transfer","outbox"])
    ]);
    if (!job || job.id !== match[1] || Date.now() - job.created > 120000) {
      suggest(); return;
    }
    if (transfer || outbox) { suggest(); return; }
    // Download IDs persist across browser sessions. Tab IDs do not.
    const transferRecord={id:job.id,created:Date.now(),downloadId:item.id};
    if(job.upload===true)transferRecord.upload=true;
    await chrome.storage.local.set({transfer:transferRecord});
    suggest({filename:expectedName(job.id),conflictAction:"uniquify"});
  }).catch(() => suggest());
  return true;
});

chrome.tabs.onActivated.addListener(async ({tabId}) => {
  const {job} = await chrome.storage.session.get("job");
  if (job?.tabId === tabId) await chrome.storage.session.set({taken:job.id});
});

async function unattended(job) {
  const [tab,state] = await Promise.all([chrome.tabs.get(job.tabId),chrome.storage.session.get("taken")]);
  return !tab.active && state.taken !== job.id;
}

async function closeJobTab(job) {
  if (job.tabId == null) return;
  try {
    // A bank redirect can leave the permitted origin. Only this job's own
    // unattended tab should be closed, including after a sign-in redirect.
    if (await unattended(job)) await chrome.tabs.remove(job.tabId);
  } catch { /* Tab already closed. */ }
}

async function finish(job, status) {
  const result = {id:job.id,status};
  if (status === "unavailable" || status === "error") result.stage = job.stage;
  if (status === "downloaded") {
    result.filename = job.id + ".csv";
    if (job.upload===true) result.upload = true;
  }
  await chrome.storage.local.set({outbox:result});
  await deliver(result,job);
}

async function deliver(result, job) {
  if (job?.id === result.id) {
    await closeJobTab(job);
    await chrome.storage.session.remove(["job","taken"]);
  }
  const response = await fetch(result.upload===true ? desktopUpload : bridge+"result", {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(result),
    credentials:"omit", cache:"no-store", redirect:"error", signal:AbortSignal.timeout(15000)
  });
  // A lease may have expired while the local application was closed.
  if (response.ok || [400,404,409].includes(response.status))
    await chrome.storage.local.remove(["outbox","transfer"]);
}

async function downloadStatus(job) {
  if (job.downloadId == null) return null;
  const [item] = await chrome.downloads.search({id:job.downloadId});
  if (!item || item.state === "interrupted") return "error";
  if (item.state !== "complete") return null;
  const actual = item.filename.replaceAll("\\","/");
  return item.exists !== false && actual.endsWith("/" + expectedName(job.id)) ? "downloaded" : "error";
}

async function run(job) {
  job.stage = "open";
  const allowedSearches = periodSearches(job.start, job.end);
  const requestedUrl = operations + allowedSearches[1];
  const tab = await chrome.tabs.create({active:false,url:requestedUrl});
  job.tabId = tab.id;
  await chrome.storage.session.set({job});
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    const tabState = await chrome.tabs.get(tab.id);
    if (!await unattended(job)) return "unavailable";
    if (tabState.status === "complete") break;
    await sleep(300);
  }
  const target = {tabId:tab.id};
  const current = await chrome.tabs.get(tab.id);
  if (current.status !== "complete" || !await unattended(job)) return "unavailable";
  if (!allowedSearches.some(search => current.url === operations + search)) {
    job.stage = "redirect";
    // Single sign-on can redirect to an origin outside our host permissions.
    return current.url && /^https:\/\/www\.tbank\.ru\/(?:login|auth)(?:\/|\?|$)/.test(current.url)
      ? "login" : "unavailable";
  }
  const [stage] = await chrome.scripting.executeScript({target,func:prepareCsv,args:[job.start,job.end,allowedSearches]});
  if (stage?.result !== "ready") {
    job.stage = stage?.result;
    return stage?.result === "login" ? "login" : "unavailable";
  }
  job.stage = "download";
  if (!await unattended(job)) return "unavailable";
  const [download] = await chrome.scripting.executeScript({
    target,world:"MAIN",func:clickCsv,args:[fileMarker(job.id),allowedSearches]
  });
  if (!download?.result) return "unavailable";
  const until = Date.now()+45000;
  while (Date.now()<until) {
    const {transfer} = await chrome.storage.local.get("transfer");
    if (transfer?.id === job.id) {
      const status = await downloadStatus(transfer);
      if (status) return status;
    }
    await sleep(500);
  }
  // A slow download or Save As dialog can outlive this service worker.
  const {transfer} = await chrome.storage.local.get("transfer");
  return transfer?.id === job.id ? downloadStatus(transfer) : "error";
}

async function poll() {
  if (busy) return;
  busy = true;
  try {
    const [{job:sessionJob},{outbox,transfer}] = await Promise.all([
      chrome.storage.session.get("job"),chrome.storage.local.get(["outbox","transfer"])
    ]);
    if (outbox) { await deliver(outbox,sessionJob); return; }
    const pending = transfer || sessionJob;
    if (pending) {
      const result = await downloadStatus(pending);
      if (result || Date.now()-pending.created > (transfer ? maxDownloadAge : 120000)) {
        const owner = sessionJob?.id === pending.id ? sessionJob : pending;
        if (transfer) owner.stage = "download";
        await finish(owner,result || "error");
      }
      return;
    }
    const response = await post("job",{});
    const job = await response.json();
    if (!job || !safeId.test(job.id || "") || !/^\d{4}-\d{2}-\d{2}$/.test(job.start) ||
        !/^\d{4}-\d{2}-\d{2}$/.test(job.end) || job.start > job.end) return;
    job.created = Date.now();
    await chrome.storage.session.set({job});
    let result;
    try { result = await run(job); } catch { result = "error"; }
    if (result) await finish(job,result);
  } catch {
    // Finance Hub can be stopped. Retry delivery or polling on the next alarm.
  } finally { busy = false; }
}

async function enable() {
  if (!await chrome.alarms.get(alarm)) await chrome.alarms.create(alarm,{periodInMinutes:1});
  await poll();
}
chrome.alarms.onAlarm.addListener(a => { if (a.name === alarm) void poll(); });
chrome.runtime.onInstalled.addListener(() => void enable());
chrome.runtime.onStartup.addListener(() => void enable());
void enable();
