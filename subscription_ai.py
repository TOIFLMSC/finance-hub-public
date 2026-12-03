"""Queue candidate research and apply the model's verdict to the current series."""

import hashlib
import json
import logging
import sqlite3
import threading
import time
from datetime import UTC, date, datetime
from itertools import pairwise
from uuid import uuid4

from openai_subscription_research import (
    KINDS,
    ResearchError,
    clean_merchant,
    is_payment_platform,
    public_merchant,
    safe_bank_category,
    safe_mcc,
    source_url,
)
from subscription_payment_details import PaymentDetailContext

LOG = logging.getLogger(__name__)
LEASE_SECONDS = 120
ATTEMPT_LIMIT = 3


def initialize_subscription_ai(db):
    db.execute("""CREATE TABLE IF NOT EXISTS subscription_ai_job (
        series TEXT NOT NULL REFERENCES series(id) ON DELETE CASCADE, feature TEXT NOT NULL,
        merchant TEXT, state TEXT NOT NULL, updated INTEGER NOT NULL, next_attempt INTEGER NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0, lease TEXT, result TEXT,
        PRIMARY KEY (series, feature))""")
    db.execute("""CREATE INDEX IF NOT EXISTS subscription_ai_ready ON subscription_ai_job(state,next_attempt)""")
    db.execute("""CREATE TABLE IF NOT EXISTS subscription_ai_pause (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), until INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS subscription_ai_preferences (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), allow_clean_labels INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS subscription_ai_detail_preference (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), enabled INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS subscription_ai_detail_active (
        series TEXT PRIMARY KEY REFERENCES series(id) ON DELETE CASCADE, feature TEXT NOT NULL)""")


def merchant_labels_enabled(db):
    row = db.execute("SELECT allow_clean_labels FROM subscription_ai_preferences WHERE singleton=1").fetchone()
    return bool(row and row[0])


def payment_details_enabled(db):
    row = db.execute("SELECT enabled FROM subscription_ai_detail_preference WHERE singleton=1").fetchone()
    return bool(row and row[0])


def candidate_inputs(db, key=None):
    from subscription_forecast import linked_payments

    detailed = payment_details_enabled(db)
    payments = linked_payments(db, None if detailed else key)
    related = {}
    if detailed:
        excluded = {row[0] for row in db.execute("SELECT id FROM decision UNION SELECT series FROM subscription_review WHERE manual=1")}
        related = {key:items for key,items in payments.items() if key not in excluded}
    accounts = (row[0] for row in db.execute("SELECT DISTINCT account FROM operation WHERE account<>''"))
    text_filter = PaymentDetailContext(accounts, related)
    return payments, {"allow_clean_labels":merchant_labels_enabled(db), "text_filter":text_filter,
                      "detail_context":text_filter if detailed else None}


def series_context(paid):
    latest = paid[-1]
    days = sorted({date.fromisoformat(payment["date"]) for payment in paid})
    amounts = {-payment["cents"] for payment in paid}
    same_currency = all(payment["currency"] == latest["currency"] for payment in paid)
    codes = {code for payment in paid if (code := safe_mcc(payment.get("mcc"))) is not None}
    return {"category":safe_bank_category(latest.get("bankCategory")),
            "mcc":next(iter(codes)) if len(codes) == 1 else None,
            "debit_count":len(paid), "distinct_days":len(days),
            "interval_days":[(current - previous).days for previous, current in pairwise(days[-13:])],
            "amount_change":{"pattern":("fixed" if len(amounts) == 1 else "varied") if same_currency else "mixed_currency",
                             "min_minor":min(amounts) if same_currency else None, "max_minor":max(amounts) if same_currency else None}}


def feature_hash(fields):
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def current_candidate(row, payments, *, allow_clean_labels=False, text_filter=None, detail_context=None):
    from subscription_forecast import paid_rows

    if row["status"] is not None or row["manual"]:
        return None
    paid = paid_rows(payments)
    if not paid:
        return None
    merchant = public_merchant(row["label"])
    if merchant is None and allow_clean_labels:
        merchant = clean_merchant(row["label"])
    if merchant is not None and text_filter is not None and text_filter.redact(merchant) != merchant:
        merchant = None
    latest = paid[-1]
    observed = {"cadence":row["detected"], "currency":latest["currency"], "amount":-latest["cents"],
                "series":series_context(paid)}
    version = 4 if is_payment_platform(merchant) else 3
    feature = feature_hash([version, merchant, observed])
    if detail_context is not None:
        strict_feature = feature
        observed["payment_details"] = detail_context.details(row["id"], paid)
        feature = feature_hash([5, merchant, observed])
        return {"merchant":merchant, "feature":feature, "observed":observed, "strict_feature":strict_feature}
    return {"merchant":merchant, "feature":feature, "observed":observed}


def load_candidate(db, key):
    from subscription_forecast import _series_rows

    row = _series_rows(db, key).fetchone()
    if row is None:
        return None
    payments, options = candidate_inputs(db, key)
    return current_candidate(row, payments[key], **options)


def enqueue_pending(db, now=None):
    from subscription_forecast import _series_rows

    now = int(time.time()) if now is None else now
    payments, options = candidate_inputs(db)
    inserted = 0
    for row in _series_rows(db):
        key = row["id"]
        candidate = current_candidate(row, payments[key], **options)
        if candidate is None:
            continue
        merchant = candidate["merchant"]
        cursor = db.execute("""INSERT INTO subscription_ai_job
            (series,feature,merchant,state,updated,next_attempt) VALUES (?,?,?,'queued',?,?)
            ON CONFLICT(series,feature) DO UPDATE SET state=excluded.state, updated=excluded.updated,
                next_attempt=excluded.next_attempt, attempts=0, lease=NULL, result=excluded.result
                WHERE subscription_ai_job.state='obsolete'""",
            (key,candidate["feature"],merchant,now,now))
        inserted += cursor.rowcount
        if options["detail_context"] is not None:
            active = db.execute("""INSERT INTO subscription_ai_detail_active VALUES (?,?)
                ON CONFLICT(series) DO UPDATE SET feature=excluded.feature
                WHERE subscription_ai_detail_active.feature<>excluded.feature""", (key,candidate["feature"]))
            if active.rowcount:
                db.execute("UPDATE subscription_review SET version=version+1 WHERE series=?", (key,))
    return inserted


def claim_candidate(db, now=None, *, allow_clean_labels=None, allow_payment_details=False):
    now = int(time.time()) if now is None else now
    with db:
        db.execute("BEGIN IMMEDIATE")
        if allow_clean_labels is not None and merchant_labels_enabled(db) != allow_clean_labels:
            return None
        if payment_details_enabled(db) != allow_payment_details:
            return None
        db.execute("""UPDATE subscription_ai_job SET state='unavailable', lease=NULL, updated=?,result=?
            WHERE state='running' AND next_attempt<=? AND attempts>=?""",
            (now, json.dumps({"reason":"provider_unavailable"}), now, ATTEMPT_LIMIT))
        paused = db.execute("SELECT 1 FROM subscription_ai_pause WHERE singleton=1 AND until>?", (now,)).fetchone()
        if paused:
            return None
        pending = db.execute("""SELECT series,feature,attempts FROM subscription_ai_job
            WHERE state IN ('queued','running') AND next_attempt<=? ORDER BY next_attempt,series LIMIT 30""", (now,)).fetchall()
        for row in pending:
            key, feature, attempts = row
            current = load_candidate(db, key)
            if current is None or current["feature"] != feature:
                db.execute("""UPDATE subscription_ai_job SET state='obsolete',updated=?,lease=NULL
                    WHERE series=? AND feature=?""", (now,key,feature))
                continue
            lease = uuid4().hex
            db.execute("""UPDATE subscription_ai_job SET state='running', updated=?, next_attempt=?, attempts=?,lease=?
                WHERE series=? AND feature=?""", (now,now + LEASE_SECONDS,attempts + 1,lease,key,feature))
            return current | {"series":key, "lease":lease, "attempts":attempts + 1}
    return None


def model_result(merchant, evidence):
    sources = sorted({url for url in evidence.get("sources", []) if source_url(merchant, url)})[:8]
    public = {name:value.strip()[:360] for name in ("service", "category", "reason")
              if isinstance(value := evidence.get(name), str)}
    kind = evidence.get("kind")
    result = {"sources":sources, "explanation":public.get("reason", ""),
              "service":public.get("service", "")[:120], "category":public.get("category", "")[:120]}
    if kind not in KINDS or kind == "unknown":
        return result | {"state":"needs_review", "reason":"model_uncertain"}
    return result | {"state":"determined", "kind":kind}


def save_candidate_result(db, job, *, result=None, failure=None, now=None):
    now = int(time.time()) if now is None else now
    key, feature = job["series"], job["feature"]
    with db:
        db.execute("BEGIN IMMEDIATE")
        lease = db.execute("SELECT lease FROM subscription_ai_job WHERE series=? AND feature=? AND state='running'",
                           (key, feature)).fetchone()
        if lease is None or lease[0] != job["lease"]:
            return False
        if failure and failure.shared:
            delay = 60 if failure.retry else 900
            db.execute("""INSERT INTO subscription_ai_pause VALUES (1,?) ON CONFLICT(singleton)
                DO UPDATE SET until=max(subscription_ai_pause.until,excluded.until)""", (now + delay,))
        current = load_candidate(db, key)
        next_attempt = now
        if current is None or current["feature"] != feature:
            state, details = "obsolete", None
        elif failure:
            if failure.retry and job["attempts"] < ATTEMPT_LIMIT:
                state = "queued"
                next_attempt = now + 60 * job["attempts"]
            else:
                # A failed platform refresh cannot replace a prior verdict.
                state = "unavailable" if failure.shared or is_payment_platform(job["merchant"]) or "strict_feature" in job else "needs_review"
            details = {"reason":failure.code}
        else:
            state, details = result["state"], result
            if state == "determined" or is_payment_platform(job["merchant"]) or "strict_feature" in job:
                db.execute("""INSERT INTO subscription_review (series,version) VALUES (?,2)
                    ON CONFLICT(series) DO UPDATE SET version=subscription_review.version+1""", (key,))
        db.execute("""UPDATE subscription_ai_job SET state=?,updated=?,next_attempt=?,lease=NULL,result=?
            WHERE series=? AND feature=?""", (state,now,next_attempt,json.dumps(details,ensure_ascii=False),key,feature))
    return state not in {"obsolete", "queued"}


def apply_candidate_result(db, job, evidence):
    result = model_result(job["merchant"], evidence)
    return save_candidate_result(db, job, result=result)


def legacy_decision(item, row, candidate, jobs, *, allow_clean_labels):
    from subscription_forecast import paid_rows

    strict = jobs.get((item["id"], candidate.get("strict_feature")))
    if strict is not None and strict["state"] in {"determined", "needs_review"}:
        return strict
    observed = {field:value for field,value in candidate["observed"].items() if field != "payment_details"}
    if is_payment_platform(public_merchant(row["label"])):
        v3 = jobs.get((item["id"], feature_hash([3, public_merchant(row["label"]), observed])))
        if v3 is not None and v3["state"] in {"determined", "needs_review"}:
            return v3
    paid = paid_rows(item["payments"])
    latest = paid[-1]
    merchant = public_merchant(row["label"], legacy=True)
    v2_merchant = merchant or (clean_merchant(row["label"]) if allow_clean_labels else None)
    observed = {"cadence":row["detected"], "currency":latest["currency"], "amount":-latest["cents"]}
    v2 = jobs.get((item["id"], feature_hash([2, v2_merchant, observed])))
    if v2 is not None and v2["state"] in {"determined", "needs_review"}:
        return v2
    v1_observed = observed | {"count":min(2, len({payment["date"] for payment in paid})),
        "uniform":all((public_merchant(payment["label"], legacy=True), payment["currency"], payment["cents"])
                      == (merchant, latest["currency"], latest["cents"]) for payment in paid)}
    v1 = jobs.get((item["id"], feature_hash([1, merchant, row["confidence"], v1_observed])))
    return v1 if v1 is not None and v1["state"] == "determined" else None


def decorate_candidate(item, row, jobs, *, allow_clean_labels=False, text_filter=None, detail_context=None):
    candidate = current_candidate(row, item["payments"], allow_clean_labels=allow_clean_labels,
                                  text_filter=text_filter, detail_context=detail_context)
    if candidate is None:
        return item
    job = jobs.get((item["id"], candidate["feature"]))
    refresh_state = job["state"] if job is not None else None
    if refresh_state in {None, "queued", "running", "unavailable", "obsolete"}:
        prior = legacy_decision(item, row, candidate, jobs, allow_clean_labels=allow_clean_labels)
        if prior is not None:
            job = prior
        else:
            refresh_state = None
    if job is None or job["state"] == "obsolete":
        return item
    details = json.loads(job["result"]) if job["result"] else {}
    item["ai"] = (details or {}) | {"state":job["state"], "checkedAt":datetime.fromtimestamp(job["updated"], UTC).isoformat()}
    if refresh_state in {"queued", "running", "unavailable"}:
        item["ai"]["refreshState"] = refresh_state
    if job["state"] == "determined":
        status = "confirmed" if details["kind"] == "subscription" else "rejected"
        item.update(kind=details["kind"], decisionSource="ai", status=status,
                    category=row["category"] or details["category"] or item["category"])
    return item


def candidate_jobs(db, key=None):
    sql = "SELECT series,feature,state,result,updated FROM subscription_ai_job"
    if key is not None:
        rows = db.execute(sql + " WHERE series=?", (key,))
    else:
        rows = db.execute(sql)
    return {(row["series"], row["feature"]):row for row in rows}


class SubscriptionAI:
    def __init__(self, connect, provider, *, allow_clean_labels=False, allow_payment_details=False):
        self.connect = connect
        self.provider = provider
        self.allow_clean_labels = allow_clean_labels
        self.allow_payment_details = allow_payment_details
        self.stopping = threading.Event()
        self.worker = threading.Thread(name="subscription-research", target=self._run, daemon=True)

    def seed(self):
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not self.allow_payment_details and payment_details_enabled(db):
                db.execute("""UPDATE subscription_review SET version=version+1
                    WHERE series IN (SELECT series FROM subscription_ai_detail_active WHERE series NOT IN (SELECT id FROM decision))""")
                db.execute("DELETE FROM subscription_ai_detail_active")
            db.execute("""INSERT INTO subscription_ai_preferences VALUES (1,?)
                ON CONFLICT(singleton) DO UPDATE SET allow_clean_labels=excluded.allow_clean_labels""", (self.allow_clean_labels,))
            db.execute("""INSERT INTO subscription_ai_detail_preference VALUES (1,?)
                ON CONFLICT(singleton) DO UPDATE SET enabled=excluded.enabled""", (self.allow_payment_details,))
            db.execute("DELETE FROM subscription_ai_pause")
            db.execute("""UPDATE subscription_ai_job SET state='queued',attempts=0,next_attempt=?,result=NULL
                WHERE state='unavailable'""", (int(time.time()),))
            return enqueue_pending(db)

    def run_once(self):
        with self.connect() as db:
            job = claim_candidate(db, allow_clean_labels=self.allow_clean_labels, allow_payment_details=self.allow_payment_details)
        if job is None:
            return False
        try:
            evidence = self.provider(job["merchant"], job["observed"])
        except ResearchError as failure:
            with self.connect() as db:
                save_candidate_result(db, job, failure=failure)
        else:
            with self.connect() as db:
                apply_candidate_result(db, job, evidence)
        return True

    def _run(self):
        while not self.stopping.is_set():
            try:
                had_work = self.run_once()
            except sqlite3.Error:
                LOG.warning("Очередь ИИ-разбора временно недоступна")
                had_work = False
            self.stopping.wait(1 if had_work else 5)

    def start(self):
        self.seed()
        self.worker.start()

    def close(self):
        self.stopping.set()
        if self.worker.is_alive():
            self.worker.join(timeout=1)
