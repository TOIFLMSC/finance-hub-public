import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from finance_hub import connect, set_decision
from openai_subscription_research import OpenAIResearch, ResearchError, parse_response
from subscription_ai import (
    SubscriptionAI,
    apply_candidate_result,
    claim_candidate,
    enqueue_pending,
    match_evidence,
)
from subscription_forecast import save_subscription_review, subscription_review
from sync_service import MOSCOW, SyncService
from test_spending import bank_csv, bank_row

PUBLIC_URL = "https://www.spotify.com/premium/"
OFFER = {"service":"Spotify Premium", "amount":"10.99", "currency":"USD", "cadence":"месяц", "source":PUBLIC_URL,
         "unrestricted":True}
EVIDENCE = {"kind":"subscription", "service":"Spotify Premium", "category":"Музыка", "reason":"Опубликован ежемесячный тариф.",
            "ambiguous":False, "identified":True, "plans":[OFFER], "sources":[PUBLIC_URL]}


class CandidateAITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = Path(temporary.name) / "demo.sqlite3"
        self.db = self.enterContext(connect(self.database))
        self.provider = Mock(return_value=EVIDENCE)
        self.worker = SubscriptionAI(lambda: connect(self.database), self.provider)

    def add_payment(self, merchant, cents=-1099, currency="USD", day="2026-11-02"):
        with self.db:
            return self.db.execute("""INSERT INTO operation(occurred,account,merchant,category,currency,cents,status,in_analytics)
                VALUES (?,'private-account',?,'Музыка',?,?,'Ок',1)""", (day + "T10:00:00", merchant, currency, cents)).lastrowid

    def add_series(self, key, merchant, cadence="месяц", cents=-1099, currency="USD"):
        with self.db:
            self.db.execute("INSERT INTO series VALUES (?,?, 'На проверку',?,'Локальная проверка')", (key, merchant, cadence))
            for day in ("2026-10-02", "2026-11-02"):
                operation = self.add_payment(merchant, cents, currency, day)
                self.db.execute("INSERT INTO link VALUES (?,?)", (key, operation))

    def enqueue(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return enqueue_pending(self.db)

    def test_plain_purchase_does_not_create_outbound_request(self):
        self.add_payment("An ordinary grocery shop")
        self.assertEqual(self.enqueue(), 0)
        self.assertFalse(self.worker.run_once())
        self.provider.assert_not_called()

    def test_worker_sends_public_merchant_only(self):
        self.add_series("private-id", "SPOTIFY AB")
        self.assertEqual(self.enqueue(), 1)
        self.assertTrue(self.worker.run_once())
        self.provider.assert_called_once_with("Spotify")
        row = subscription_review(self.db, "private-id")
        self.assertEqual((row["kind"], row["decisionSource"], row["status"]), ("subscription", "ai", "confirmed"))

    def test_unrecognized_private_description_stays_local(self):
        self.add_series("unknown", "PRIVATE PERSON 000000123 PAY")
        self.enqueue()
        self.assertFalse(self.worker.run_once())
        self.provider.assert_not_called()
        review = subscription_review(self.db, "unknown")["ai"]
        self.assertEqual(review["reason"], "public_name_unverified")

    def test_late_result_does_not_override_manual_decision(self):
        self.add_series("demo", "Spotify")
        self.enqueue()
        job = claim_candidate(self.db)
        with connect(self.database) as separate:
            set_decision(separate, "demo", "rejected")
        self.assertFalse(apply_candidate_result(self.db, job, EVIDENCE))
        view = subscription_review(self.db, "demo")
        self.assertEqual((view["status"], view["decisionSource"]), ("rejected", "manual"))

    def test_manual_decision_wins_concurrent_worker_completion(self):
        for ai_first in (True, False):
            key = str(ai_first)
            self.add_series(key, "Spotify")
            self.worker.seed()
            job = claim_candidate(self.db)
            evidence = EVIDENCE | {"kind":"recurring"}
            if ai_first:
                self.assertTrue(apply_candidate_result(self.db, job, evidence))
            with connect(self.database) as separate:
                set_decision(separate, key, "confirmed")
            if not ai_first:
                self.assertFalse(apply_candidate_result(self.db, job, evidence))
            resolved = subscription_review(self.db, key)
            self.assertEqual((resolved["status"], resolved["kind"], resolved["decisionSource"]), ("confirmed", "subscription", "manual"))

    def test_manual_edit_preserves_unchanged_ai_kind_and_category(self):
        self.add_series("demo", "Spotify")
        self.provider.return_value = EVIDENCE | {"kind":"recurring", "category":"Публичная категория"}
        self.worker.seed()
        self.worker.run_once()
        current = subscription_review(self.db, "demo")
        updated = save_subscription_review(self.db, {"action":"update", "id":"demo", "version":current["version"], "status":"review"})
        self.assertEqual((updated["kind"], updated["decisionSource"], updated["category"]), ("recurring", "manual", "Публичная категория"))

    def test_label_and_category_edits_keep_queue_eligible_and_are_preserved(self):
        self.add_series("demo", "Spotify")
        self.worker.seed()
        job = claim_candidate(self.db)
        current = subscription_review(self.db, "demo")
        edited = save_subscription_review(self.db, {"action":"update", "id":"demo", "version":current["version"],
                                                    "category":"Моя категория", "label":"Моё название"})
        self.assertEqual((edited["decisionSource"], edited["ai"]["state"]), (None, "running"))
        self.assertTrue(apply_candidate_result(self.db, job, EVIDENCE))
        updated = subscription_review(self.db, "demo")
        self.assertEqual((updated["label"], updated["category"], updated["decisionSource"]), ("Моё название", "Моя категория", "ai"))
        reviewed = save_subscription_review(self.db, {"action":"reconsider", "id":"demo", "version":updated["version"]})
        self.assertEqual((reviewed["category"], reviewed["decisionSource"]), ("Моя категория", "manual"))

    def test_changed_payment_features_discard_late_result(self):
        self.add_series("demo", "Spotify")
        self.enqueue()
        job = claim_candidate(self.db)
        with connect(self.database) as separate, separate:
            separate.execute("UPDATE operation SET cents=cents-100")
        self.assertFalse(apply_candidate_result(self.db, job, EVIDENCE))
        self.assertIsNone(subscription_review(self.db, "demo")["decisionSource"])
        self.assertEqual(self.enqueue(), 1)
        self.assertTrue(self.worker.run_once())
        self.assertEqual(subscription_review(self.db, "demo")["ai"]["state"], "needs_review")

    def test_same_features_enqueue_once(self):
        self.add_series("demo", "Spotify")
        self.assertEqual(self.worker.seed(), 1)
        self.assertEqual(self.worker.seed(), 0)
        self.assertEqual(self.enqueue(), 0)
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.worker.seed(), 0)

    def test_matching_requires_one_direct_official_offer_and_exact_amount(self):
        observed = {"currency":"USD", "cadence":"месяц", "amount":1099, "count":2}
        self.assertEqual(match_evidence("Spotify", observed, EVIDENCE)["state"], "determined")
        for evidence in (EVIDENCE | {"plans":[OFFER | {"amount":"11.99"}]}, EVIDENCE | {"ambiguous":True},
                         EVIDENCE | {"sources":[]}, EVIDENCE | {"plans":[OFFER,OFFER | {"service":"Another plan"}]}):
            self.assertEqual(match_evidence("Spotify", observed, evidence)["state"], "needs_review")
        self.assertEqual(match_evidence("Apple", observed, EVIDENCE)["state"], "needs_review")

    def test_provider_unavailable_preserves_data_and_retries_after_restart(self):
        self.add_series("demo", "Spotify")
        self.add_series("owner", "Netflix")
        set_decision(self.db, "owner", "review")
        self.enqueue()
        self.provider.side_effect = ResearchError("provider_unavailable", shared=True)
        self.assertTrue(self.worker.run_once())
        self.assertEqual(subscription_review(self.db, "demo")["ai"]["state"], "unavailable")
        self.assertEqual(subscription_review(self.db, "owner")["status"], "review")
        self.assertEqual(self.db.execute("SELECT count(*) FROM operation").fetchone()[0], 4)
        self.provider.side_effect = None
        self.assertEqual(self.worker.seed(), 0)
        self.assertTrue(self.worker.run_once())
        self.assertEqual(subscription_review(self.db, "demo")["ai"]["state"], "determined")

    def test_queue_is_committed_once_with_the_csv_receipt(self):
        exports = self.database.parent / "downloads"
        (exports / "FinanceHub").mkdir(parents=True)
        date = datetime(2026,12,3,13,tzinfo=MOSCOW)
        service = SyncService(self.database, downloads=exports, clock=lambda: date, subscription_ai=True)
        rows = []
        for merchant, category in (("Spotify","Цифровые товары"), ("Netflix","Цифровые товары"),
                                   ("Apple.com/bill","Цифровые товары"), ("Grocery","Супермаркеты")):
            row = list(bank_row("02.12.2026", merchant, "-10.99"))
            row[3], row[5] = category, "USD"
            rows.append(row)
        blob = bank_csv(*rows)

        def deliver():
            job = service.claim()
            leaf = job["id"] + ".csv"
            (exports / "FinanceHub" / leaf).write_bytes(blob)
            return service.finish({"id":job["id"], "status":"downloaded", "filename":leaf})

        with patch("sync_service.record_spending_receipt", side_effect=sqlite3.IntegrityError):
            self.assertEqual(deliver()["state"], "error")
        self.assertEqual(self.db.execute("SELECT count(*) FROM subscription_ai_job").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM operation").fetchone()[0], 0)
        service.request_now()
        self.assertEqual(deliver()["state"], "ok")
        self.assertEqual(self.db.execute("SELECT count(*) FROM subscription_ai_job").fetchone()[0], 3)
        service.request_now()
        self.assertEqual(deliver()["counts"]["inserted"], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM subscription_ai_job").fetchone()[0], 3)
        self.assertEqual(self.db.execute("SELECT count(*) FROM export_receipt").fetchone()[0], 2)
        self.provider.assert_not_called()

    def test_provider_request_parameters_and_raw_response_shape(self):
        root = {"status":"completed", "output":[{"type":"web_search_call", "status":"completed",
            "action":{"type":"search", "sources":[{"url":PUBLIC_URL}]}},
            {"type":"message","content":[{"type":"output_text","text":json.dumps(EVIDENCE),"annotations":[]}]}]}
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value = json.dumps(root).encode()
        client = OpenAIResearch("sk-synthetic", opener=opener)
        self.assertEqual(client.research_merchant("Spotify"), parse_response(root))
        request = opener.open.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(payload["input"], "Spotify")
        self.assertFalse(payload["store"])
        self.assertEqual(payload["tools"][0]["type"], "web_search")
        self.assertEqual(payload["tools"][0]["filters"]["allowed_domains"], ["spotify.com"])
        self.assertNotIn("private-account", request.data.decode())
        root["output"][0]["action"]["sources"] = [{"url":"https://www.spotify.com/about/"}]
        root["output"][1]["content"][0]["annotations"] = [{"type":"url_citation", "url":PUBLIC_URL}]
        self.assertEqual(parse_response(root)["sources"], [])
        root["output"].pop(0)
        with self.assertRaises(ResearchError):
            parse_response(root)

    def test_interrupted_http_body_is_retryable_and_sanitized(self):
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.read.side_effect = IncompleteRead(b"internal response")
        with self.assertRaises(ResearchError) as captured:
            OpenAIResearch("sk-secret", opener=opener).research_merchant("Spotify")
        self.assertEqual((captured.exception.code, captured.exception.retry), ("provider_unavailable", True))
        self.assertNotIn("internal response", str(captured.exception))
