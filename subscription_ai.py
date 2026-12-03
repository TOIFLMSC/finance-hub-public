"""Queue candidate research and match its public evidence against local payments."""

import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from openai_subscription_research import (
    CADENCES,
    MERCHANTS,
    ResearchError,
    official_url,
    public_merchant,
)

LOG = logging.getLogger(__name__)
LEASE_SECONDS = 120
ATTEMPT_LIMIT = 3
PRICE = re.compile(r"[0-9]{1,9}(\.[0-9]{1,2})?", re.ASCII)


def initialize_subscription_ai(db):
    db.execute("""CREATE TABLE IF NOT EXISTS subscription_ai_job (
        series TEXT NOT NULL REFERENCES series(id) ON DELETE CASCADE, feature TEXT NOT NULL,
        merchant TEXT, state TEXT NOT NULL, updated INTEGER NOT NULL, next_attempt INTEGER NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0, lease TEXT, result TEXT,
        PRIMARY KEY (series, feature))""")
    db.execute("""CREATE INDEX IF NOT EXISTS subscription_ai_ready ON subscription_ai_job(state,next_attempt)""")
    db.execute("""CREATE TABLE IF NOT EXISTS subscription_ai_pause (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), until INTEGER NOT NULL)""")


def current_candidate(row, payments):
    from subscription_forecast import paid_rows

    if row["status"] is not None or row["protected"] or row["manual"]:
        return None
    paid = paid_rows(payments)
    if not paid:
        return None
    merchant = public_merchant(row["label"])
    latest = paid[-1]
    observed = {"cadence":row["detected"], "currency":latest["currency"], "amount":-latest["cents"],
                "count":min(2, len({payment["date"] for payment in paid}))}
    # A matching recent price alone can't establish a series combining multiple services or currencies.
    observed["uniform"] = all((public_merchant(payment["label"]), payment["currency"], payment["cents"])
                              == (merchant, latest["currency"], latest["cents"]) for payment in paid)
    feature_fields = [1, merchant, row["confidence"], observed]
    feature = hashlib.sha256(json.dumps(feature_fields, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return {"merchant":merchant, "feature":feature, "observed":observed}


def load_candidate(db, key):
    from subscription_forecast import _series_rows, linked_payments

    row = _series_rows(db, key).fetchone()
    return current_candidate(row, linked_payments(db, key)[key]) if row is not None else None


def enqueue_pending(db, now=None):
    from subscription_forecast import _series_rows, linked_payments

    now = int(time.time()) if now is None else now
    payments = linked_payments(db)
    inserted = 0
    for row in _series_rows(db):
        key = row["id"]
        candidate = current_candidate(row, payments[key])
        if candidate is None:
            continue
        merchant = candidate["merchant"]
        reason = "public_name_unverified" if merchant is None else "intermediary" if MERCHANTS[merchant][2] else None
        state = "needs_review" if reason else "queued"
        details = json.dumps({"reason":reason}) if reason else None
        cursor = db.execute("""INSERT INTO subscription_ai_job
            (series,feature,merchant,state,updated,next_attempt,result) VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(series,feature) DO UPDATE SET state=excluded.state, updated=excluded.updated,
                next_attempt=excluded.next_attempt, attempts=0, lease=NULL, result=excluded.result
                WHERE subscription_ai_job.state='obsolete'""",
            (key,candidate["feature"],merchant,state,now,now,details))
        inserted += cursor.rowcount
    return inserted


def claim_candidate(db, now=None):
    now = int(time.time()) if now is None else now
    with db:
        db.execute("BEGIN IMMEDIATE")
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


def match_evidence(merchant, observed, evidence):
    placeholder = {"state":"needs_review", "reason":"insufficient_public_evidence"}
    if merchant not in MERCHANTS or MERCHANTS[merchant][2]:
        return placeholder | {"reason":"intermediary"}
    sources = sorted({url for url in evidence.get("sources", []) if official_url(merchant, url)})[:8]
    public = {name:value.strip()[:360] for name in ("service", "category", "reason")
              if isinstance(value := evidence.get(name), str)}
    placeholder.update({"sources":sources, "explanation":public.get("reason", "")})
    kind = evidence.get("kind")
    if kind not in {"subscription", "recurring", "oneoff"} or evidence.get("ambiguous") is not False \
            or evidence.get("identified") is not True or not sources or not observed.get("uniform", True):
        return placeholder
    once = kind == "oneoff"
    if (once and observed["count"] != 1) or (not once and (observed["count"] < 2 or observed["cadence"] not in CADENCES)):
        return placeholder
    period = "once" if once else observed["cadence"]
    matches = set()
    for plan in evidence.get("plans", []):
        if not isinstance(plan, dict):
            continue
        value, name, source = plan.get("amount"), plan.get("service"), plan.get("source")
        if (isinstance(value, str) and PRICE.fullmatch(value) and isinstance(name, str) and name.strip()
                and source in sources and plan.get("unrestricted") is True and plan.get("currency") == observed["currency"]
                and plan.get("cadence") == period and Decimal(value) * 100 == observed["amount"]):
            matches.add(name.strip()[:120])
    if len(matches) != 1 or not public.get("reason"):
        return placeholder
    return {"state":"determined", "kind":kind, "service":matches.pop(), "category":public.get("category", "")[:120],
            "explanation":public["reason"], "sources":sources}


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
                state = "unavailable" if failure.shared else "needs_review"
            details = {"reason":failure.code}
        else:
            state, details = result["state"], result
            if state == "determined":
                db.execute("""INSERT INTO subscription_review (series,version) VALUES (?,2)
                    ON CONFLICT(series) DO UPDATE SET version=subscription_review.version+1""", (key,))
        db.execute("""UPDATE subscription_ai_job SET state=?,updated=?,next_attempt=?,lease=NULL,result=?
            WHERE series=? AND feature=?""", (state,now,next_attempt,json.dumps(details,ensure_ascii=False),key,feature))
    return state not in {"obsolete", "queued"}


def apply_candidate_result(db, job, evidence):
    result = match_evidence(job["merchant"], job["observed"], evidence)
    return save_candidate_result(db, job, result=result)


def decorate_candidate(item, row, jobs):
    candidate = current_candidate(row, item["payments"])
    if candidate is None:
        return item
    job = jobs.get((item["id"], candidate["feature"]))
    if job is None or job["state"] == "obsolete":
        return item
    details = json.loads(job["result"]) if job["result"] else {}
    item["ai"] = (details or {}) | {"state":job["state"], "checkedAt":datetime.fromtimestamp(job["updated"], UTC).isoformat()}
    if job["state"] == "determined":
        item.update(kind=details["kind"], decisionSource="ai", status="confirmed",
                    category=details["category"] or item["category"])
    return item


def candidate_jobs(db, key=None):
    sql = "SELECT series,feature,state,result,updated FROM subscription_ai_job"
    if key is not None:
        rows = db.execute(sql + " WHERE series=?", (key,))
    else:
        rows = db.execute(sql)
    return {(row["series"], row["feature"]):row for row in rows}


class SubscriptionAI:
    def __init__(self, connect, provider):
        self.connect = connect
        self.provider = provider
        self.stopping = threading.Event()
        self.worker = threading.Thread(name="subscription-research", target=self._run, daemon=True)

    def seed(self):
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM subscription_ai_pause")
            db.execute("""UPDATE subscription_ai_job SET state='queued',attempts=0,next_attempt=?,result=NULL
                WHERE state='unavailable'""", (int(time.time()),))
            return enqueue_pending(db)

    def run_once(self):
        with self.connect() as db:
            job = claim_candidate(db)
        if job is None:
            return False
        try:
            evidence = self.provider(job["merchant"])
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
