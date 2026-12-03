"""Project detailed bank evidence without account names or complete card numbers."""

import re
import unicodedata
from collections import defaultdict
from datetime import date
from itertools import pairwise

from openai_subscription_research import safe_bank_category, safe_mcc

PAN = re.compile(r"\d(?:[\W_]*\d){11,}")


def normalize_text(value):
    normalized = unicodedata.normalize("NFKC", value)
    return " ".join("".join(char for char in normalized if unicodedata.category(char) != "Cf").split())


class PaymentDetailContext:
    def __init__(self, accounts, linked_payments):
        from subscription_forecast import paid_rows

        names = {normalize_text(name) for name in accounts if name}
        alternatives = "|".join(re.escape(name) for name in sorted(names - {""}, key=lambda name: (-len(name), name)))
        self.account_pattern = re.compile(alternatives, re.IGNORECASE) if alternatives else None
        self.segments = defaultdict(list)
        for key, payments in linked_payments.items():
            paid = paid_rows(payments)
            group = self.group(paid)
            if group is not None:
                self.segments[group].append((key, paid))

    @staticmethod
    def group(paid):
        groups = {(payment["account"], normalize_text(payment["label"]).casefold(), payment["currency"], payment["cents"])
                  for payment in paid}
        return next(iter(groups)) if len(groups) == 1 else None

    def redact(self, value):
        value = normalize_text(value)
        if self.account_pattern is not None:
            value = self.account_pattern.sub("[счёт скрыт]", value)
        return PAN.sub("[номер карты скрыт]", value)

    def adjacent(self, key, paid):
        first, last = (date.fromisoformat(paid[index]["date"]) for index in (0, -1))
        results = []
        for other, segment in self.segments.get(self.group(paid), ()):
            if other == key or len(segment) < 2:
                continue
            start, end = (date.fromisoformat(segment[index]["date"]) for index in (0, -1))
            gap = max((first - end).days, (start - last).days)
            if not 1 <= gap <= 100:
                continue
            dates = sorted({date.fromisoformat(payment["date"]) for payment in segment})
            if len(dates) < 2:
                continue
            results.append({"gap_days":gap, "debit_count":len(segment), "distinct_days":len(dates),
                            "interval_days":[(end - start).days for start, end in pairwise(dates[-13:])]})
        return sorted(results, key=lambda item: (item["gap_days"], -item["distinct_days"], item["interval_days"]))[:2]

    def details(self, key, paid):
        debits = [{"date":payment["date"], "posted":payment.get("posted"), "description":self.redact(payment["label"])[:300],
                   "amount_minor":-payment["cents"], "currency":payment["currency"],
                   "bank_category":safe_bank_category(payment.get("bankCategory")), "mcc":safe_mcc(payment.get("mcc")),
                   "bank_kind":payment.get("bankKind")} for payment in paid[-64:]]
        return {"debits":debits, "adjacent_same_amount_segments":self.adjacent(key, paid)}
