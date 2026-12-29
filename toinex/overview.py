"""Project a consistent, read-only Finance Hub snapshot onto a small public schema."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from spending import MOSCOW, movements, refund_links, selected_rows


def spending(db, today):
    start = today.replace(day=1).isoformat()
    end = today.isoformat()
    records = movements(db, "RUB")
    rows = list(selected_rows(records, refund_links(records), start, end, [], "expenses"))
    if not rows:
        return None
    return {"from": start, "through": max(row["posted"] for row in rows),
            "net": -sum(row["cents"] for row in rows)}


def subscriptions(db, today):
    # Only explicit decisions. The portal never runs candidate analysis.
    count, latest = db.execute("""
        SELECT count(*), max(r.edited_at)
        FROM series s JOIN decision d ON s.id=d.id
        LEFT JOIN subscription_review r ON r.series=s.id
        WHERE d.status='confirmed' AND coalesce(r.kind,'subscription')='subscription'
          AND (r.cancel_date IS NULL OR r.cancel_date>=?)
    """, (today.isoformat(),)).fetchone()
    if latest:
        latest = datetime.fromisoformat(latest).astimezone(MOSCOW).date().isoformat()
    return {"count": count, "edited": latest} if count else None


def investments(db):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='invest_snapshot'").fetchone():
        return None
    row = db.execute("SELECT payload FROM invest_snapshot WHERE slot='complete'").fetchone()
    if not row:
        return None
    snapshot = json.loads(row[0])
    total = snapshot.get("total")
    if not total or total.get("currency") != "RUB" or not snapshot.get("asOf"):
        return None
    value = Decimal(total["value"])
    if not value.is_finite() or abs(value) > 10**15:
        raise ValueError()
    stamp = datetime.fromisoformat(snapshot["asOf"])
    if not stamp.tzinfo:
        raise ValueError()
    return {"asOf": stamp.astimezone(MOSCOW).isoformat(timespec="seconds"), "total": format(value, ".2f")}


def overview(path, now):
    today = datetime.fromtimestamp(now, MOSCOW).date()
    with closing(sqlite3.connect(Path(path).resolve(strict=True).as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if not {"operation", "decision", "series"} <= tables:
            raise ValueError()
        receipt = last = None
        if "export_receipt" in tables:
            last = db.execute("SELECT max(received) FROM export_receipt").fetchone()[0]
            if last is not None:
                receipt = datetime.fromtimestamp(last, MOSCOW).isoformat(timespec="seconds")
        expenses = spending(db, today) if {"spending_bank_evidence", "spending_operation_edit"} <= tables else None
        plans = subscriptions(db, today) if "subscription_review" in tables else None
        return {"spending": expenses, "subscriptions": plans, "investments": investments(db),
                "received": receipt, "stale": last is None or not 0 <= now - last < 86400}
