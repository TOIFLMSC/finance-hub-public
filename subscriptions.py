"""Reconcile suggested recurring payments with the owner's saved decisions."""
import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date

from subscription_forecast import sync_evidence_versions

SERVICE = {"цифровые товары", "онлайн-кинотеатры", "экосистема яндекс", "мобильная связь", "связь", "услуги банка"}
ORDINARY = {"супермаркеты", "рестораны", "фастфуд", "заправки", "местный транспорт", "аптеки", "платные дороги", "лотереи"}
EXCLUDE = {"переводы", "пополнения", "наличные", "проценты", "бонусы", "зарплата"}
EXPLICIT = re.compile(
    r"подписк|subscription|автоплатеж|премиум|premium|membership|тариф|"
    r"yandex\s*plus|яндекс\s*плюс|patreon|boosty|icloud|spotify|netflix|"
    r"кинопоиск|ivi\b|okko|chatgpt|claude\.ai|youtube"
)
AGGREGATOR = re.compile(
    r"apple[ .*/_-]*(com|bill|itunes|services)|itunes|google[ .*/_-]*play|"
    r"cloudpayments|робокасс|robokass|юкасс|yookass|юmoney|paymaster|prodamus|"
    r"lava[ .]*top|boosty|patreon|xsolla|платежн.{0,8}(сервис|посредник)|платежный агрегатор"
)
CADENCES = {
    "месяц": (25, 36, 32, 3),
    "квартал": (84, 99, 33, 3),
    "неделя": (6, 8, 17, 4),
    "день": (1, 1, 10, 5),
    "год": (350, 380, 40, 2),
}
UNKNOWN = "не определена"


@dataclass(frozen=True)
class Payment:
    id: int
    day: date
    label: str
    category: str
    cents: int


@dataclass(frozen=True)
class Suggestion:
    payments: tuple[Payment, ...]
    cadence: str
    confidence: str
    reason: str

    @property
    def links(self):
        return {payment.id for payment in self.payments}


def normalize(value):
    return " ".join(value.casefold().replace("ё", "е").split())


def monthly_dates(first, second):
    return ((second.year - first.year) * 12 + second.month - first.month == 1
            and (abs(second.day - first.day) <= 4 or min(second.day, first.day) >= 27))


def fits_cadence(first, second, cadence):
    low, high, _, _ = CADENCES[cadence]
    return low <= (second - first).days <= high and (cadence != "месяц" or monthly_dates(first, second))


def best_chain(payments, minimums):
    best = ([], UNKNOWN)
    best_score = 0
    for cadence, (_, high, weight, threshold) in CADENCES.items():
        lengths, previous = [], []
        for i, payment in enumerate(payments):
            length, predecessor = 1, None
            for j in range(i - 1, -1, -1):
                old = payments[j].day
                delta = (payment.day - old).days
                if delta > high:
                    break
                if not fits_cadence(old, payment.day, cadence):
                    continue
                if lengths[j] + 1 >= length:
                    length, predecessor = lengths[j] + 1, j
            lengths.append(length)
            previous.append(predecessor)
            score = (length - 1) * weight
            if length >= (threshold if minimums else 2) and score > best_score:
                chain = []
                pos = i
                while pos is not None:
                    chain.append(payments[pos])
                    pos = previous[pos]
                best = (chain[::-1], cadence)
                best_score = score
    return best


def bridge_price_changes(chains, rest):
    segments = chains + [Suggestion((payment,), UNKNOWN, "На проверку", "") for payment in rest]
    while True:
        successors = defaultdict(list)
        predecessors = Counter()
        for i, previous in enumerate(segments):
            if previous.cadence not in ("месяц", "квартал"):
                continue
            for j, following in enumerate(segments):
                if following.cadence in (UNKNOWN, previous.cadence) and fits_cadence(
                        previous.payments[-1].day, following.payments[0].day, previous.cadence):
                    successors[i].append(j)
                    predecessors[j] += 1
        pairs = [(i, targets[0]) for i, targets in successors.items()
                 if len(targets) == 1 and predecessors[targets[0]] == 1]
        if not pairs:
            break
        absorbed = set()
        for i, j in pairs:
            if i in absorbed:
                continue
            previous, following = segments[i], segments[j]
            payments = previous.payments + following.payments
            reason = f"{len(payments)} отдельных дат подходят для цикла «{previous.cadence}». Сверьте суммы списаний."
            segments[i] = Suggestion(payments, previous.cadence, "На проверку", reason)
            absorbed.add(j)
        segments = [segment for i, segment in enumerate(segments) if i not in absorbed]
    return ([segment for segment in segments if segment.cadence != UNKNOWN],
            [segment.payments[0] for segment in segments if segment.cadence == UNKNOWN])


def suggestions(db):
    groups = defaultdict(list)
    for op, occurred, account, label, currency, category, cents in db.execute("""
        SELECT id, occurred, account, merchant, currency, category, cents FROM operation
        WHERE status='Ок' AND cents<0 AND NOT EXISTS (SELECT 1 FROM subscription_link_hold WHERE operation=operation.id)
        ORDER BY occurred, id
    """):
        merchant = normalize(label)
        if normalize(category) not in EXCLUDE or EXPLICIT.search(merchant):
            groups[account, currency, merchant].append(Payment(op, date.fromisoformat(occurred[:10]), label, category, cents))

    for (_, _, merchant), payments in groups.items():
        category = Counter(normalize(payment.category) for payment in payments).most_common(1)[0][0]
        explicit, intermediary = EXPLICIT.search(merchant), AGGREGATOR.search(merchant)
        service = category in SERVICE
        allocated = set()
        chains = []
        if category not in ORDINARY or explicit:
            prices = defaultdict(list)
            for item in payments:
                prices[item.cents].append(item)
            for same_price in prices.values():
                chain, cadence = best_chain(same_price, minimums=True)
                if not chain:
                    continue
                strong = ((explicit or service) and not intermediary and cadence in ("месяц", "квартал", "год")
                          and len(chain) * 100 >= len(same_price) * 65)
                reason = f"{len(chain)} отдельных дат соответствуют циклу «{cadence}», сумма одинакова."
                if intermediary:
                    reason += " Описание относится к платёжному посреднику. Сверьте услугу."
                proposal = Suggestion(tuple(chain), cadence, "Выраженный повтор" if strong else "На проверку", reason)
                chains.append(proposal)
                allocated.update(proposal.links)
        rest = [payment for payment in payments if payment.id not in allocated]
        if not intermediary and (service or explicit or category == "сервис"):
            chains, rest = bridge_price_changes(chains, rest)
        yield from chains
        if rest and (service or explicit or intermediary or category == "сервис"):
            chain, cadence = best_chain(rest, minimums=False)
            if chain and len(chain) * 100 >= len(rest) * 45:
                reason = f"{len(chain)} отдельных дат подходят для цикла «{cadence}». Проверьте историю списаний."
                proposal = Suggestion(tuple(chain), cadence, "На проверку", reason)
                yield proposal
                linked = proposal.links
                rest = [payment for payment in rest if payment.id not in linked]
            if rest and (service or explicit or intermediary):
                yield Suggestion(tuple(rest), UNKNOWN, "На проверку",
                                 "Описание или категория указывают на услугу. Календарный повтор пока не установлен.")


def refresh_subscriptions(db):
    proposals = [(candidate, candidate.links) for candidate in suggestions(db)]
    current_links = defaultdict(set)
    owners = {}
    for key, operation in db.execute("SELECT seq,op FROM link"):
        current_links[key].add(operation)
        owners[operation] = key
    paid = set()
    unlinked_charges = defaultdict(set)
    for op, account, merchant, currency, day, cents in db.execute("""
        SELECT id,account,merchant,currency,substr(occurred,1,10),cents FROM operation
        WHERE status='Ок' AND cents<0
    """):
        paid.add(op)
        if op not in owners:
            unlinked_charges[account, normalize(merchant), currency, day, cents].add(op)
    ambiguous = set().union(*(ids for ids in unlinked_charges.values() if len(ids) > 1))
    reviewed = {key for key, in db.execute("SELECT id FROM decision")}
    reviewed.update(key for key, in db.execute("SELECT series FROM subscription_review WHERE protected=1"))
    existing = {key: (cadence, confidence) for key, cadence, confidence in db.execute(
        "SELECT id,cadence,confidence FROM series"
    )}
    overlaps = [{owners[op] for op in links if op in owners} for _, links in proposals]
    appearances = Counter(key for keys in overlaps for key in keys)

    for (candidate, links), keys in zip(proposals, overlaps, strict=True):
        key = next(iter(keys)) if len(keys) == 1 else None
        if key is not None:
            old = current_links[key]
            cadence, confidence = existing[key]
            # The prior payments must still support the decision. Keep any
            # bank-corrected failures in the evidence for that reviewed series.
            if appearances[key] != 1 or (key in reviewed and (
                    not (old & paid) <= links or cadence not in (UNKNOWN, candidate.cadence)
                    or bool((links - old) & ambiguous))):
                key = None
            elif key in reviewed:
                links = links | (old - paid)
        if key is None:
            if keys:
                remaining = tuple(payment for payment in candidate.payments if payment.id not in owners)
                if not remaining:
                    continue
                candidate = Suggestion(remaining, UNKNOWN, "На проверку",
                                       "Есть несколько возможных связей с прежними платежами. Сверьте историю.")
                links = candidate.links
            key = "auto-" + hashlib.sha256(",".join(map(str, sorted(links))).encode()).hexdigest()
        else:
            if links == old and (cadence, confidence) == (candidate.cadence, candidate.confidence):
                continue
            db.execute("DELETE FROM link WHERE seq=?", (key,))
        db.execute("""
            INSERT INTO series VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            label=excluded.label, confidence=excluded.confidence, cadence=excluded.cadence, reason=excluded.reason
        """, (key, candidate.payments[-1].label, candidate.confidence, candidate.cadence, candidate.reason))
        db.executemany("INSERT INTO link VALUES (?,?)", ((key, operation) for operation in sorted(links)))

    for key in current_links.keys() - appearances.keys() - reviewed:
        if key.startswith("auto-") or not current_links[key] & paid:
            db.execute("DELETE FROM link WHERE seq=?", (key,))
            db.execute("DELETE FROM series WHERE id=?", (key,))
    sync_evidence_versions(db)
