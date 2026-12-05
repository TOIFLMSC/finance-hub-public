import io
import json
import sqlite3
import ssl
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from invest_client import Account, InvestClient, InvestError, money
from invest_credentials import configure_token, dpapi, load_token


def account(account_id="alpha", access="ACCOUNT_ACCESS_LEVEL_READ_ONLY", **extra):
    return {"id": account_id, "name": account_id, "status": "ACCOUNT_STATUS_OPEN",
            "type": "ACCOUNT_TYPE_TINKOFF", "accessLevel": access} | extra


class ClientTests(unittest.TestCase):
    def test_archived_currency_uses_figi_and_keeps_the_original_journal_identity(self):
        client=InvestClient("synthetic",opener=Mock())
        client.opener.open.return_value=io.BytesIO(json.dumps({"instrument":{
            "uid":"canonical","figi":"DEMO-FIGI","isoCurrencyName":"usd","currency":"rub"}}).encode())
        profile=client.get_currency_terms("old-journal-uid",figi="DEMO-FIGI")
        self.assertEqual((profile["id"],profile["isoCurrencyName"],profile["currency"]),("old-journal-uid","USD","RUB"))
        self.assertEqual(json.loads(client.opener.open.call_args.args[0].data),
                         {"id":"DEMO-FIGI","idType":"INSTRUMENT_ID_TYPE_FIGI"})

    def test_read_only_equity_profile_uses_the_specialized_broker_methods(self):
        client = InvestClient("synthetic", opener=Mock())
        for kind, method in (("share","ShareBy"),("etf","EtfBy")):
            with self.subTest(kind=kind):
                client.opener.open.return_value = io.BytesIO(json.dumps({"instrument":{"uid":"demo","sector":"energy",
                                                                                       "countryOfRisk":"RU"}}).encode())
                self.assertEqual(client.get_equity_profile("demo",kind),{"sector":"energy","countryOfRisk":"RU"})
                request = client.opener.open.call_args.args[0]
                self.assertTrue(request.full_url.endswith(f".InstrumentsService/{method}"))
                self.assertEqual(json.loads(request.data),{"idType":"INSTRUMENT_ID_TYPE_UID","id":"demo"})

    def test_extra_ca_keeps_certificate_and_host_verification(self):
        context = ssl.create_default_context()
        with (patch("invest_client.ssl.create_default_context", return_value=context),
              patch.object(context, "load_verify_locations") as load_ca):
            client = InvestClient("synthetic", ca_file=Path("synthetic-ca.pem"))
        load_ca.assert_called_once_with(cafile="synthetic-ca.pem")
        context = next(handler._context for handler in client.opener.handlers if hasattr(handler, "_context"))
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_negative_money_and_closed_account(self):
        self.assertEqual(money({"units": "-3", "nano": -250_000_000, "currency": "rub"}),
                         {"value": "-3.25", "currency": "RUB"})
        with self.assertRaises(InvestError):
            money({"units": "1", "nano": -1, "currency": "rub"})
        client = InvestClient("synthetic", opener=Mock())
        client.opener.open.return_value = io.BytesIO(json.dumps({"accounts": [
            account("archive", status="ACCOUNT_STATUS_CLOSED"),
            account("jar", type="ACCOUNT_TYPE_INVEST_BOX", closedDate=None),
        ]}).encode())
        self.assertEqual([item.status for item in client.get_accounts()],
                         ["ACCOUNT_STATUS_CLOSED", "ACCOUNT_STATUS_OPEN"])
        request = client.opener.open.call_args.args[0]
        self.assertTrue(request.full_url.endswith(".UsersService/GetAccounts"))
        self.assertEqual(json.loads(request.data), {"status": "ACCOUNT_STATUS_ALL"})
        self.assertEqual(request.get_header("Authorization"), "Bearer synthetic")

    def test_authorization_is_not_logged_or_forwarded(self):
        secret = "test-token-not-for-output"
        client = InvestClient(secret)
        responses = [handler for handler in client.opener.handlers if hasattr(handler, "redirect_request")]
        self.assertEqual(len(responses), 1)
        with self.assertRaises(InvestError) as caught:
            responses[0].redirect_request(None, None, 307, "", {}, "https://example.invalid")
        self.assertNotIn(secret, str(caught.exception))
        client = InvestClient(secret, opener=Mock())
        client.opener.open.side_effect = HTTPError("https://example.invalid", 403, secret, {}, io.BytesIO())
        with self.assertRaises(InvestError) as caught:
            client.get_accounts()
        self.assertEqual(caught.exception.code, "access_denied")
        self.assertNotIn(secret, str(caught.exception))

    def test_failed_replacement_keeps_previous_readonly_key(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "token.dpapi"
            path.write_bytes(b"previous-encrypted-blob")
            for claims in ([account(access="ACCOUNT_ACCESS_LEVEL_FULL_ACCESS")],
                           [account(access="ACCOUNT_ACCESS_LEVEL_UNSPECIFIED")], []):
                with self.subTest(claims=claims):
                    client = InvestClient("synthetic", opener=Mock())
                    client.opener.open.return_value = io.BytesIO(json.dumps({"accounts": claims}).encode())
                    protect = Mock(return_value=b"new-encrypted-blob")
                    with (patch("invest_credentials.load_token", return_value="previous"),
                          self.assertRaises(InvestError)):
                        configure_token(path, "synthetic", client_factory=Mock(return_value=client), protect=protect)
                    self.assertEqual(path.read_bytes(), b"previous-encrypted-blob")
                    protect.assert_not_called()
            client = InvestClient("synthetic", opener=Mock())
            client.opener.open.return_value = io.BytesIO(json.dumps({"accounts": [account()]}).encode())
            with patch("invest_credentials.load_token", return_value="previous"):
                configure_token(path, "synthetic", client_factory=lambda _: client, protect=lambda _: b"ciphertext")
            self.assertEqual(path.read_bytes(), b"ciphertext")

    def test_key_configuration_never_replaces_sqlite(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.sqlite3"
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE decision (status TEXT)")
            db.close()
            original = path.read_bytes()
            client = Mock()
            client.get_accounts.return_value = [
                Account("sample", "Sample", "ACCOUNT_TYPE_TINKOFF", "ACCOUNT_STATUS_OPEN",
                        "ACCOUNT_ACCESS_LEVEL_READ_ONLY"),
            ]
            with self.assertRaises(InvestError):
                configure_token(path, "synthetic", client_factory=lambda _: client, protect=lambda _: b"encrypted")
            self.assertEqual(path.read_bytes(), original)

    @unittest.skipUnless(sys.platform == "win32", "DPAPI is available on Windows")
    def test_dpapi_round_trip_uses_encrypted_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "token.dpapi"
            self.assertIsNone(load_token(path))
            token = b"synthetic-for-dpapi"
            protected = dpapi(token)
            self.assertNotIn(token, protected)
            path.write_bytes(protected)
            self.assertEqual(load_token(path), token.decode())
            path.write_bytes(b"malformed")
            with self.assertRaises(InvestError):
                load_token(path)

    def test_portfolio_and_balances_are_independent_observations(self):
        client = InvestClient("synthetic", opener=Mock())
        client.opener.open.side_effect = [
            io.BytesIO(json.dumps({
                "accountId": "alpha",
                "totalAmountPortfolio": {"units": "101", "nano": 0, "currency": "rub"},
                "dailyYield": {"units": "-1", "nano": 0, "currency": "rub"},
                "expectedYield": {"units": "21", "nano": 0},
                "positions": [{"instrumentUid": "synthetic-uid", "quantity": {"units": "2", "nano": 0}}],
            }).encode()),
            io.BytesIO(b'{"accountId":"alpha","money":[{"units":"5","currency":"rub"}],"blocked":[]}'),
        ]
        portfolio = client.get_portfolio("alpha", currency="RUB")
        balances = client.get_positions("alpha")
        self.assertEqual(portfolio.total, {"value": "101", "currency": "RUB"})
        self.assertEqual(portfolio.daily_amount, {"value": "-1", "currency": "RUB"})
        self.assertEqual(portfolio.expected_yield, Decimal(21))
        self.assertEqual(portfolio.positions[0]["quantity"], "2")
        self.assertEqual(balances["money"], [{"value": "5", "currency": "RUB"}])
        self.assertEqual(json.loads(client.opener.open.call_args_list[0].args[0].data),
                         {"accountId": "alpha", "currency": "RUB"})

    def test_class_totals_keep_reported_zero_and_reject_mixed_currencies(self):
        opener = Mock()
        opener.open.return_value = io.BytesIO(json.dumps({
            "accountId": "alpha", "totalAmountPortfolio": {"units": "101", "currency": "rub"},
            "totalAmountShares": {"units": "80", "currency": "rub"},
            "totalAmountBonds": {"units": "0", "currency": "rub"},
            "totalAmountEtf": {"units": "21", "currency": "usd"},
            "totalAmountCurrencies": {"units": "invalid", "currency": "rub"},
        }).encode())
        portfolio = InvestClient("synthetic", opener=opener).get_portfolio("alpha")
        self.assertEqual(portfolio.class_values, {
            "share": {"value": "80", "currency": "RUB"}, "bond": {"value": "0", "currency": "RUB"},
        })
