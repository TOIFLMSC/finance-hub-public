"""Versioned strategy definitions. Identity and trading data always come from the broker."""

from datetime import timedelta
from decimal import Decimal as D
from urllib.parse import quote

from invest_client import InvestError, rows
from invest_plan import ROLES, SCALE, check, money, rub, validate

KINDS = {"bond": "bonds", "share": "stocks", "etf": "etfs"}
TYPES = {"ACCOUNT_TYPE_TINKOFF", "ACCOUNT_TYPE_TINKOFF_IIS"}


def usable(d):
    return d.get("status") == "ACCOUNT_STATUS_OPEN" and d["state"] == "ready" and d["type"] in TYPES


def link(kind, ticker):
    if kind not in KINDS or not ticker or ticker in {".", ".."}:
        return None
    return "https://www.tbank.ru/invest/" + KINDS[kind] + "/" + quote(ticker, safe="") + "/"


def short(item):
    kind = (item.get("instrumentType") or item.get("instrumentKind", "").removeprefix("INSTRUMENT_TYPE_")).lower()
    uid, ticker, board = item.get("uid"), item.get("ticker"), item.get("classCode")
    check(kind in KINDS and all(isinstance(x, str) and x for x in (uid, ticker, board)), "unsupported")
    return {
        "uid": uid,
        "kind": kind,
        "ticker": ticker,
        "board": board,
        "name": item.get("name") or ticker,
        "isin": item.get("isin"),
        "url": link(kind, ticker),
    }


class Catalog:
    def __init__(self, factory, clock):
        self.factory = factory
        self.clock = clock
        self.cache = {}

    def search(self, query):
        check(isinstance(query, str) and 1 <= len(query.strip()) <= 100, "query")
        query = query.strip()
        client = self.factory()
        check(client, "disconnected")
        result = client._post("InstrumentsService/FindInstrument", {"query": query})
        found = {}
        for item in rows(result, "instruments"):
            try:
                asset = short(item)
            except InvestError:
                continue
            found[asset["uid"]] = asset
        exact = query.casefold()
        return sorted(
            found.values(),
            key=lambda a: (
                exact not in {str(a[k]).casefold() for k in ("ticker", "isin", "uid")},
                a["ticker"],
                a["board"],
            ),
        )[:30]

    def resolve(self, uid):
        check(isinstance(uid, str) and 0 < len(uid) <= 100, "identity")
        now = self.clock()
        if uid in self.cache and now - self.cache[uid][0] < timedelta(minutes=5):
            return self.cache[uid][1]
        client = self.factory()
        check(client, "disconnected")
        item = client._post("InstrumentsService/GetInstrumentBy", {"idType": "INSTRUMENT_ID_TYPE_UID", "id": uid})[
            "instrument"
        ]
        asset = short(item)
        check(uid == asset["uid"], "identity")
        check(
            item["currency"].upper() == "RUB"
            and type(item["lot"]) is int
            and item["lot"] > 0
            and item.get("isin"),
            "unsupported",
        )
        asset.update(
            lot=item["lot"],
            tradable=item.get("apiTradeAvailableFlag") is True and item.get("buyAvailableFlag") is True,
        )
        if len(self.cache) >= 512:
            self.cache.pop(next(iter(self.cache)))
        self.cache[uid] = (now, asset)
        return asset


def extras(seed):
    return [v for k, v in seed["accounts"].items() if k not in ROLES]


def definition(seed):
    return {
        "extra": extras(seed),
        "ignored": seed.get("ignored", []),
        "groups": [
            {
                "name": g["name"],
                "route": g.get("route", ""),
                "assets": [a | {"url": link(a["kind"], a["ticker"])} for a in g["assets"]],
            }
            for g in seed["groups"]
        ],
    }


def editable(seed):
    data = definition(seed)
    for group in data["groups"]:
        group["assets"] = [{"uid": a["uid"], "buy": a["buy"]} for a in group["assets"]]
    return data


def instruments(details):
    entries = {}
    for key, d in details.items():
        for r in d["positions"]:
            uid = r.get("instrumentUid")
            if not uid or r["instrumentType"] not in KINDS or D(r["quantity"]) <= 0:
                continue
            ticker = r.get("ticker")
            a = entries.setdefault(
                uid,
                {
                    "uid": uid,
                    "ticker": ticker,
                    "kind": r["instrumentType"],
                    "board": r.get("classCode"),
                    "url": link(r["instrumentType"], ticker),
                    "holdings": [],
                },
            )
            price = money(r.get("currentPrice"))
            if r["instrumentType"] == "bond":
                price += money(r.get("currentNkd"))
            a["holdings"].append({"account": key, "value": rub(price * D(r["quantity"]))})
    return entries


def candidates(seed, details):
    known = {a["uid"] for g in seed["groups"] for a in g["assets"]}
    return [
        a for uid, a in instruments(details).items() if uid not in known and uid not in seed.get("ignored", [])
    ]


def build_definition(original, current, draft, weights, latest, catalog):
    check(isinstance(draft, dict) and set(draft) == {"groups", "extra", "ignored"}, "invalid")
    groups, extra, ignored = draft["groups"], draft["extra"], draft["ignored"]
    check(
        isinstance(groups, list) and 1 <= len(groups) <= 250 and isinstance(extra, list) and len(extra) <= 50,
        "invalid",
    )
    check(
        isinstance(weights, list)
        and len(groups) == len(weights)
        and all(type(w) is int and 0 <= w <= SCALE for w in weights)
        and sum(weights) == SCALE,
        "weights",
    )
    accounts = dict(original["accounts"])
    for key in extra:
        d = latest.get(key)
        check(d and usable(d) and key not in accounts.values(), "account")
        role = ("iis+" if d["type"].endswith("_IIS") else "extra:") + key
        accounts[role] = key
    details = {key: latest[key] for key in accounts.values()}
    check(all(usable(d) for d in details.values()), "account")
    old = {a["uid"]: a for g in current["groups"] for a in g["assets"]}
    held = instruments(details)
    check(
        isinstance(ignored, list)
        and len(set(ignored)) == len(ignored)
        and all(uid in held or uid in current.get("ignored", []) for uid in ignored),
        "invalid",
    )
    seen = set(ignored)
    result = []
    for g, w in zip(groups, weights, strict=True):
        check(
            set(g) == {"name", "route", "assets"}
            and isinstance(g["name"], str)
            and 0 < len(g["name"].strip()) <= 100
            and g["route"] in ("", *accounts.values())
            and isinstance(g["assets"], list)
            and g["assets"],
            "invalid",
        )
        assets = []
        for entry in g["assets"]:
            check(set(entry) == {"uid", "buy"} and type(entry["buy"]) is bool, "invalid")
            uid = entry["uid"]
            check(uid not in seen, "duplicate")
            seen.add(uid)
            a = old.get(uid)
            if a is None or (entry["buy"] and not a["buy"]):
                a = catalog.resolve(uid)
                check(not entry["buy"] or a["tradable"], "unavailable_asset")
            assets.append(a | {"buy": entry["buy"]})
        result.append({"name": g["name"].strip(), "route": g["route"], "assets": assets, "weight": w})
    seed = original | {"accounts": accounts, "groups": result, "ignored": ignored}
    validate(seed)
    return seed
