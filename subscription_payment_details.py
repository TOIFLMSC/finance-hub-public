"""Project detailed bank evidence without account names or complete card numbers."""

import re
import unicodedata
from collections import defaultdict
from datetime import date
from itertools import pairwise

from openai_subscription_research import safe_bank_category, safe_currency, safe_mcc
from spending import BANK_KINDS

PAN = re.compile(r"\d(?:[\W_]*\d){11,}")
ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def normalize_text(value):
    normalized = unicodedata.normalize("NFKC", value)
    return " ".join("".join(char for char in normalized if unicodedata.category(char) != "Cf").split())


def safe_date(value):
    return value if isinstance(value, str) and ISO_DATE.fullmatch(value) else None


class PaymentDetailContext:
    def __init__(self, accounts, linked_payments):
        from subscription_forecast import paid_rows

        names = {normalize_text(name).casefold() for name in accounts if name} - {""}
        alternatives = []
        for name in sorted(names, key=lambda value: (-len(value), value)):
            alternatives.append(re.escape(name))
            words = re.findall(r"[^\W_]+", name)
            if len(words) > 1:
                alternatives.append(r"(?<!\w)" + r"[\W_]+".join(re.escape(word) for word in words) + r"(?!\w)")
        self.account_pattern = re.compile("|".join(alternatives)) if alternatives else None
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
            folded = value.casefold()
            offsets = [index for index, char in enumerate(value) for _ in char.casefold()]
            for match in reversed(list(self.account_pattern.finditer(folded))):
                start, end = offsets[match.start()], offsets[match.end() - 1] + 1
                value = value[:start] + "[счёт скрыт]" + value[end:]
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
        debits = []
        for payment in paid[-64:]:
            kind = payment.get("bankKind")
            debits.append({"date":safe_date(payment["date"]), "posted":safe_date(payment.get("posted")),
                           "description":self.redact(payment["label"])[:300],
                           "amount_minor":-payment["cents"], "currency":safe_currency(payment["currency"]),
                           "bank_category":safe_bank_category(payment.get("bankCategory")), "mcc":safe_mcc(payment.get("mcc")),
                           "bank_kind":kind if kind in BANK_KINDS.values() else None})
        return {"debits":debits, "adjacent_same_amount_segments":self.adjacent(key, paid)}
