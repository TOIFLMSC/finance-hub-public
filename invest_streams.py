"""Read the three documented T-Invest WebSocket streams with bounded retries."""

import json
import sqlite3
import ssl
import threading
import time
from datetime import UTC, datetime
from logging import getLogger

from invest_client import (
    InvestError,
    decimal_text,
    quotation,
    retry_after_seconds,
    utc_text,
    verified_context,
)

ROOT = "wss://invest-public-api.tbank.ru/ws/tinkoff.public.invest.api.contract.v1."
METHODS = {"portfolio":"OperationsStreamService/PortfolioStream", "positions":"OperationsStreamService/PositionsStream",
           "market":"MarketDataStreamService/MarketDataStream"}
HEARTBEAT = {"pingSettings":{"pingDelayMs":15000}}
CLOSED_SESSIONS = {"SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING", "SECURITY_TRADING_STATUS_BREAK_IN_TRADING",
                   "SECURITY_TRADING_STATUS_DEALER_NOT_AVAILABLE_FOR_TRADING"}
NO_RETRY = {"wrong_token", "no_read_access", "stream_dependency_missing", "tls_verification_failed", "invalid_ca_file"}
SUBSCRIBE = "SUBSCRIPTION_ACTION_SUBSCRIBE"
WIRE_LOG = getLogger("finance-hub.invest-stream-wire")
WIRE_LOG.disabled = True


def requests(kind, instruments):
    if kind == "portfolio":
        return [HEARTBEAT | {"accounts":instruments}]
    if kind == "positions":
        return [HEARTBEAT | {"accounts":instruments, "withInitialPositions":True}]
    targets = [{"instrumentId":value} for value in instruments]
    info = {"subscriptionAction":SUBSCRIBE, "instruments":targets}
    return [HEARTBEAT, {"subscribeLastPriceRequest":info}, {"subscribeInfoRequest":info}]


def subscribe_reply(kind, name, payload):
    if kind == "market":
        fields = {"subscribeLastPriceResponse":"lastPriceSubscriptions", "subscribeInfoResponse":"infoSubscriptions"}
        field = fields.get(name)
        if field:
            return {item.get("instrumentUid") for item in payload.get(field, [])
                    if item.get("subscriptionStatus") == "SUBSCRIPTION_STATUS_SUCCESS"}
    elif name == "subscriptions":
        expected = ("PORTFOLIO" if kind == "portfolio" else "POSITIONS") + "_SUBSCRIPTION_STATUS_SUCCESS"
        return {item.get("accountId") for item in payload.get("accounts", []) if item.get("subscriptionStatus") == expected}
    return None


def error_reason(status):
    return {4008:"rate_limit", 429:"rate_limit", 4016:"wrong_token", 401:"wrong_token", 403:"no_read_access",
            4004:"stream_timeout", 4003:"stream_subscription_denied"}.get(status, "stream_disconnected")


class InvestStreams:
    def __init__(self, client_factory, sync, updater):
        self.client_factory = client_factory
        self.sync = sync
        self.updater = updater
        self._stop = threading.Event()
        self._group_stop = threading.Event()
        self._ready = set()
        self._threads = []
        self._guard = threading.Lock()
        self._runner = None
        self._quotes = {}
        self._market_status = {}

    def start(self):
        self._runner = threading.Thread(target=self._run, name="finance-hub-streams", daemon=True)
        self._runner.start()

    def close(self):
        self._stop.set()
        if self._runner:
            self._runner.join()

    def quote(self, instrument):
        with self._guard:
            return self._quotes.get(instrument)

    def _shutdown_group(self):
        self._group_stop.set()
        for thread in self._threads:
            thread.join()
        self._threads.clear()
        self._ready.clear()
        with self._guard:
            self._quotes.clear()
            self._market_status.clear()

    def _run(self):
        previous = None
        try:
            while not self._stop.is_set():
                try:
                    accounts, assets = self.sync.stream_targets()
                except sqlite3.Error:
                    self.updater.stream_failure("storage_unavailable")
                    self._stop.wait(1)
                    continue
                if (accounts, assets) != previous:
                    self._shutdown_group()
                    previous = accounts, assets
                    if accounts:
                        self.updater.stream_failure("stream_connecting")
                        self._start_group(accounts, assets)
                    else:
                        self.updater.stream_failure("stream_waiting_for_accounts")
                self._stop.wait(1)
        finally:
            self._shutdown_group()

    def _start_group(self, accounts, assets):
        self._group_stop = threading.Event()
        subjects = {"portfolio":accounts, "positions":accounts}
        if assets:
            subjects["market"] = assets
        expected = frozenset(subjects)
        for kind, ids in subjects.items():
            worker = threading.Thread(target=self._subscribe, args=(kind, ids, expected), name=f"finance-hub-{kind}", daemon=True)
            self._threads.append(worker)
            worker.start()

    def _subscribe(self, kind, ids, expected):
        delay = 2
        while not self._group_stop.is_set():
            if self.updater.broker_paused():
                self._group_stop.wait(1)
                continue
            try:
                self._read(kind, ids, expected)
                return
            except (InvestError, sqlite3.Error) as error:
                reason = error.code if isinstance(error, InvestError) else "storage_unavailable"
                with self._guard:
                    was_ready = kind in self._ready
                    self._ready.discard(kind)
                    if kind == "market":
                        self._market_status.clear()
                    self.updater.stream_failure(reason)
                if reason in NO_RETRY:
                    return
                delay = 2 if was_ready else min(120, delay * 2)
                self._group_stop.wait(delay)

    def _read(self, kind, ids, expected):
        try:
            from websockets.exceptions import (
                ConnectionClosed,
                InvalidHandshake,
                InvalidStatus,
            )
            from websockets.sync.client import connect
        except ImportError:
            raise InvestError("stream_dependency_missing") from None
        client = self.client_factory()
        if client is None:
            raise InvestError("wrong_token")
        context = verified_context(client.ca_file)
        try:
            with connect(ROOT + METHODS[kind], ssl=context, subprotocols=["json"], proxy=None, compression=None,
                         additional_headers={"Authorization":"Bearer " + client._token}, max_size=2 * 1024 * 1024,
                         open_timeout=8, close_timeout=1, logger=WIRE_LOG) as ws:
                if ws.subprotocol != "json":
                    raise InvestError("stream_protocol_invalid")
                for payload in requests(kind, ids):
                    ws.send(json.dumps(payload))
                self._receive(ws, kind, ids, expected)
        except InvalidStatus as error:
            if error.response.status_code == 429:
                self.updater.rate_limited(retry_after_seconds(error.response.headers.get("Retry-After", "")))
            raise InvestError(error_reason(error.response.status_code)) from None
        except ConnectionClosed as error:
            raise InvestError(error_reason(error.rcvd.code if error.rcvd else None)) from None
        except ssl.SSLCertVerificationError:
            raise InvestError("tls_verification_failed") from None
        except TimeoutError:
            raise InvestError("stream_timeout") from None
        except (OSError, InvalidHandshake):
            raise InvestError("stream_disconnected") from None

    def _receive(self, socket, kind, ids, expected):
        deadline = time.monotonic() + 40
        subscribe_by = time.monotonic() + 15
        following = {"subscribeLastPriceResponse", "subscribeInfoResponse"} if kind == "market" else {"subscriptions"}
        allowed = set(ids)
        while not self._group_stop.is_set():
            instant = time.monotonic()
            if instant >= deadline or (following and instant >= subscribe_by):
                raise InvestError("stream_timeout")
            try:
                raw = socket.recv(timeout=1)
            except TimeoutError:
                continue
            try:
                document = json.loads(raw)
                if not isinstance(document, dict):
                    raise ValueError("Expected object")  # noqa: TRY004 - the bad protocol frame is discarded
                event = document.get("result", document)
                if not isinstance(event, dict):
                    raise ValueError("Expected object")  # noqa: TRY004
                for name, payload in event.items():
                    if isinstance(payload, dict) and self._message(kind, name, payload, allowed, following, expected):
                        deadline = time.monotonic() + 40
            except (ValueError, TypeError, AttributeError, RecursionError, OverflowError):
                raise InvestError("stream_protocol_invalid") from None

    def _message(self, kind, name, payload, allowed, following, expected):
        confirmed = subscribe_reply(kind, name, payload)
        if confirmed is not None:
            if not allowed <= confirmed:
                raise InvestError("stream_subscription_denied")
            following.discard(name)
            if not following:
                with self._guard:
                    self._ready.add(kind)
                    if self._ready == expected:
                        self.updater.stream_ready()
            return True
        if name == "ping":
            return True
        if following:
            return False
        is_portfolio = kind == "portfolio" and name == "portfolio" and isinstance(payload.get("totalAmountPortfolio"), dict)
        is_position = kind == "positions" and name == "position"
        if (is_portfolio or is_position) and payload.get("accountId") in allowed:
            if not self.updater.broker_paused():
                if is_position and self.updater.after_cycle:
                    self.updater.request_reconcile()
                else:
                    self.sync.request_refresh(again=True)
            return True
        instrument = payload.get("instrumentUid")
        if kind == "market" and instrument in allowed:
            return self._market_message(name, payload, instrument, allowed)
        return name == "initialPositions"

    def _market_message(self, name, payload, instrument, allowed):
        if name == "lastPrice":
            stamp = utc_text(payload.get("time"))
            price = {"value":decimal_text(quotation(payload.get("price"))), "at":stamp, "source":"t-invest-stream"}
            if datetime.fromisoformat(stamp) > datetime.now(UTC):
                return True
            with self._guard:
                current = self._quotes.get(instrument)
                if not current or current["at"] < stamp:
                    self._quotes[instrument] = price
                    self.updater.data_published()
            return True
        if name == "tradingStatus":
            with self._guard:
                self._market_status[instrument] = payload.get("tradingStatus")
                if allowed <= self._market_status.keys():
                    closed = all(self._market_status[asset] in CLOSED_SESSIONS for asset in allowed)
                    self.updater.market_state("closed" if closed else "active")
            return True
        return False
