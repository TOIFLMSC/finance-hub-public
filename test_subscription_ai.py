import hashlib
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from finance_hub import connect, set_decision
from openai_subscription_research import (
    OpenAIResearch,
    ResearchError,
    clean_merchant,
    parse_response,
    public_merchant,
)
from subscription_ai import (
    SubscriptionAI,
    apply_candidate_result,
    claim_candidate,
    current_candidate,
    enqueue_pending,
    feature_hash,
    model_result,
)
from subscription_forecast import save_subscription_review, subscription_review
from subscription_payment_details import PaymentDetailContext
from sync_service import MOSCOW, SyncService
from test_spending import bank_csv, bank_row

PUBLIC_URL = "https://www.spotify.com/premium/"
OFFER = {"service":"Spotify Premium", "amount":"10.99", "currency":"USD", "cadence":"месяц", "source":PUBLIC_URL,
         "unrestricted":True}
EVIDENCE = {"kind":"subscription", "service":"Spotify Premium", "category":"Музыка", "reason":"Опубликован ежемесячный тариф.",
            "ambiguous":False, "identified":True, "plans":[OFFER], "sources":[PUBLIC_URL]}


def model_input(amount, currency):
    return {"amount":amount, "currency":currency, "cadence":"месяц", "series":{
        "category":None, "mcc":None, "debit_count":2, "distinct_days":2, "interval_days":[31],
        "amount_change":{"pattern":"fixed", "min_minor":amount, "max_minor":amount},
    }}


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

    def test_recognizes_public_platform_and_strips_only_supported_carrier_suffix(self):
        self.assertEqual(public_merchant("Oto*Tribute.Sg"), "Tribute")
        self.assertEqual(public_merchant("Boosty.to"), "Boosty")
        self.assertEqual(public_merchant("Билайн +7 (900) 000-00-00"), "Билайн")
        self.assertIsNone(public_merchant("Билайн клиент Иван Иванов"))
        self.assertIsNone(public_merchant("Мобайл"))

    def test_candidate_context_whitelists_category_and_summarizes_eligible_history(self):
        row={"status":None,"manual":False,"label":"Boosty.to","detected":"месяц"}
        common={"status":"Ок","bankKind":"purchase","posted":"2026-11-01","inAnalytics":True,
                "bankCategory":"Цифровые товары","category":"ПЕРСОНАЛЬНАЯ ПОМЕТКА","currency":"RUB","mcc":"5817"}
        payments=[common | {"date":"2026-09-01","cents":-89900}, common | {"date":"2026-09-01","cents":-89900},
                  common | {"date":"2026-10-01","cents":-99900},common | {"date":"2026-11-01","cents":-99900},
                  common | {"date":"2026-12-01","cents":-99900,"status":"Отказ"}]
        result=current_candidate(row,payments)["observed"]
        self.assertEqual(result["series"],{"category":"Цифровые товары","mcc":"5817","debit_count":4,
            "distinct_days":3,"interval_days":[30,31],"amount_change":{"pattern":"varied","min_minor":89900,"max_minor":99900}})
        self.assertNotIn("ПЕРСОНАЛЬНАЯ", json.dumps(result,ensure_ascii=False))
        custom_only=[p | {"bankCategory":None,"category":"Благотворительность"} for p in payments]
        self.assertIsNone(current_candidate(row,custom_only)["observed"]["series"]["category"])

    def test_all_eligible_candidates_get_a_model_verdict(self):
        self.add_series("unknown", "DEMO PRIVATE LABEL 00123", cents=-37900,currency="RUB")
        self.provider.return_value = {"kind":"recurring", "reason":"Повторяющийся платёж за услугу.",
                                      "service":"", "category":"Услуги", "sources":[]}
        self.assertEqual(self.enqueue(), 1)
        self.assertTrue(self.worker.run_once())
        self.provider.assert_called_once_with(None, model_input(37900, "RUB"))
        reviewed=subscription_review(self.db, "unknown")
        self.assertEqual((reviewed["kind"], reviewed["status"], reviewed["decisionSource"]), ("recurring", "rejected", "ai"))

    def test_sol_verdict_sends_payment_features_without_search_tools(self):
        root={"status":"completed", "output":[{"type":"message", "content":[{"type":"output_text",
            "text":json.dumps({"kind":"unknown", "reason":"Недостаточно признаков.", "service":"", "category":""})}]}]}
        opener=MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value=json.dumps(root).encode()
        context=model_input(37900,"RUB")
        context["series"].update(category="ЛИЧНАЯ ЗАМЕТКА",mcc="5817")
        verdict=OpenAIResearch("sk-synthetic",opener=opener).review_candidate(None,context)
        self.assertEqual(verdict["kind"],"unknown")
        payload=json.loads(opener.open.call_args.args[0].data)
        self.assertEqual((payload["model"],payload["reasoning"],payload["store"]),("gpt-6.2-sol",{"effort":"medium"},False))
        self.assertNotIn("tools",payload)
        self.assertEqual(json.loads(payload["input"])["payment"],{"amount":"379.00","currency":"RUB","cadence":"месяц"})
        self.assertEqual(json.loads(payload["input"])["series"],{"category":None,"mcc":"5817","debit_count":2,
            "distinct_days":2,"interval_days":[31],"amount_change":{"pattern":"fixed","min":"379.00","max":"379.00"}})

    def test_plain_purchase_does_not_create_outbound_request(self):
        self.add_payment("An ordinary grocery shop")
        self.assertEqual(self.enqueue(), 0)
        self.assertFalse(self.worker.run_once())
        self.provider.assert_not_called()

    def test_detailed_opt_in_keeps_payment_evidence_out_of_web_search_and_redacts_account_and_pan(self):
        self.add_series("demo", "Steam balance")
        self.add_series("sibling", "Steam balance")
        with self.db:
            self.db.execute("""UPDATE operation SET merchant='Steam balance | PERSONAL ACCOUNT | 4111–1111–1111–1112'
                WHERE id IN (SELECT op FROM link WHERE seq='demo')""")
            self.db.execute("UPDATE operation SET account='Personal Account'")
        client = OpenAIResearch("sk-synthetic", allow_payment_details=True)
        with patch.object(client, "_respond", side_effect=[{"sources":[]}, EVIDENCE]) as respond:
            worker = SubscriptionAI(lambda:connect(self.database), client.review_candidate, allow_payment_details=True)
            self.assertEqual(worker.seed(), 2)
            self.assertTrue(worker.run_once())
        search, verdict = [call.args[0] for call in respond.call_args_list]
        self.assertEqual(search["input"], "Steam")
        self.assertNotIn("tools", verdict)
        payload = json.loads(verdict["input"])
        payment = payload["payment_details"]["debits"][0]
        self.assertEqual(payment["date"], "2026-10-02")
        self.assertIn("Steam balance", payment["description"])
        self.assertNotIn("account", payment)
        outbound = json.dumps(payload, ensure_ascii=False).casefold()
        self.assertNotIn("personal account", outbound)
        self.assertNotIn("4111", outbound)
        self.assertIn("PERSONAL ACCOUNT", self.db.execute("SELECT merchant FROM operation ORDER BY id LIMIT 1").fetchone()[0])

    def test_description_redacts_full_numbers_and_account_names_in_multiple_formats(self):
        context = PaymentDetailContext(["Рабочий [RUB]+", "Family Account", "Office-Card", "Große Club"], {})
        numbers = ("4111111111111112", "4111 1111 1111 1112", "4111\u202f1111‐1111.1112",
                   "٤١١١.١١١١.١١١١.١١١٢", "４１１１\u200b１１１１\u00a0１１１１−１１１２", "123456789012345678901")
        for pan in numbers:
            with self.subTest(pan=pan):
                description = f"Steam balance | рабочий\u00a0[RUB]+ / FAMILY ACCOUNT | ({pan}) | card ****5678"
                self.assertEqual(context.redact(description),
                                 "Steam balance | [счёт скрыт] / [счёт скрыт] | ([номер карты скрыт]) | card ****5678")
        self.assertEqual(context.redact("Office‐Card | GROSSE CLUB"), "[счёт скрыт] | [счёт скрыт]")

    def test_related_segment_requires_same_account_descriptor_currency_and_amount(self):
        self.add_series("demo", "Boosty")
        self.add_series("sibling", "Boosty")
        self.add_series("different-account", "Boosty")
        with self.db:
            for key, account in (("sibling", "private-account"), ("different-account", "other-account")):
                self.db.execute("""UPDATE operation SET occurred=replace(replace(occurred,'2026-10','2026-07'),'2026-11','2026-08'),
                    account=? WHERE id IN (SELECT op FROM link WHERE seq=?)""", (account,key))
        worker = SubscriptionAI(lambda:connect(self.database), self.provider, allow_payment_details=True)
        worker.seed()
        self.assertTrue(worker.run_once())
        details = self.provider.call_args.args[1]["payment_details"]
        self.assertEqual(details["adjacent_same_amount_segments"],
                         [{"gap_days":61, "debit_count":2, "distinct_days":2, "interval_days":[31]}])

    def test_detailed_refresh_keeps_strict_direct_merchant_result_on_technical_failure(self):
        self.add_series("demo", "Spotify")
        self.enqueue()
        self.assertTrue(self.worker.run_once())
        worker = SubscriptionAI(lambda:connect(self.database), self.provider, allow_payment_details=True)
        self.assertEqual(worker.seed(), 1)
        pending = subscription_review(self.db, "demo")
        self.assertFalse(self.worker.run_once())
        self.provider.side_effect = ResearchError("research_incomplete")
        self.assertTrue(worker.run_once())
        failed = subscription_review(self.db, "demo")
        self.assertEqual((failed["status"], failed["version"], failed["ai"]["refreshState"]),
                         ("confirmed", pending["version"], "unavailable"))
        self.provider.side_effect = None
        self.provider.return_value = EVIDENCE | {"kind":"unknown"}
        worker.seed()
        self.assertTrue(worker.run_once())
        reviewed = subscription_review(self.db, "demo")
        self.assertEqual(reviewed["status"], "candidate")
        self.assertGreater(reviewed["version"], pending["version"])

    def test_cleaned_alias_matching_an_account_cannot_leave_in_the_web_search(self):
        self.add_series("demo", "North_Club")
        with self.db:
            self.db.execute("UPDATE operation SET account='North_Club'")
        client = OpenAIResearch("sk-synthetic", allow_clean_labels=True, allow_payment_details=True)
        with patch.object(client, "_respond", return_value=EVIDENCE) as respond:
            worker = SubscriptionAI(lambda:connect(self.database), client.review_candidate,
                                    allow_clean_labels=True, allow_payment_details=True)
            self.assertEqual(worker.seed(), 1)
            self.assertTrue(worker.run_once())
        respond.assert_called_once()
        outbound = json.loads(respond.call_args.args[0]["input"])
        self.assertIsNone(outbound["merchant"])
        self.assertNotIn("North", str(outbound))

    def test_freeform_currency_cannot_carry_private_text_in_detailed_verdict(self):
        self.add_series("demo", "Steam balance", currency="RUB My account 4111111111111111")
        with self.db:
            self.db.execute("UPDATE operation SET account='My account'")
        client = OpenAIResearch("sk-synthetic", allow_payment_details=True)
        with patch.object(client, "_respond", side_effect=[{"sources":[]}, EVIDENCE]) as respond:
            worker = SubscriptionAI(lambda:connect(self.database), client.review_candidate, allow_payment_details=True)
            worker.seed()
            self.assertTrue(worker.run_once())
        outbound = json.loads(respond.call_args.args[0]["input"])
        self.assertIsNone(outbound["payment_details"]["debits"][0]["currency"])
        self.assertNotIn("My account", str(outbound))
        self.assertNotIn("4111111111111111", str(outbound))

    def test_unlink_requeues_an_affected_neighbor_and_invalidates_its_open_editor(self):
        self.add_series("demo", "Boosty")
        self.add_series("sibling", "Boosty")
        with self.db:
            self.db.execute("""UPDATE operation SET occurred=replace(replace(occurred,'2026-10','2026-07'),'2026-11','2026-08')
                WHERE id IN (SELECT op FROM link WHERE seq='sibling')""")
        worker = SubscriptionAI(lambda:connect(self.database), self.provider, allow_payment_details=True)
        worker.seed()
        while worker.run_once():
            pass
        before = subscription_review(self.db, "demo")
        sibling = subscription_review(self.db, "sibling")
        save_subscription_review(self.db, {"id":"sibling","version":sibling["version"],"action":"unlink",
                                           "operation":sibling["payments"][0]["id"]})
        self.assertGreater(subscription_review(self.db, "demo")["version"], before["version"])
        self.assertTrue(worker.run_once())
        self.assertEqual(self.provider.call_args.args[1]["payment_details"]["adjacent_same_amount_segments"], [])

    def test_removing_adjacent_evidence_restores_the_cached_verdict_with_a_new_editor_version(self):
        self.add_series("demo", "Boosty")
        worker = SubscriptionAI(lambda:connect(self.database), self.provider, allow_payment_details=True)
        worker.seed()
        self.assertTrue(worker.run_once())
        self.add_series("sibling", "Boosty")
        with self.db:
            self.db.execute("""UPDATE operation SET occurred=replace(replace(occurred,'2026-10','2026-07'),'2026-11','2026-08')
                WHERE id IN (SELECT op FROM link WHERE seq='sibling')""")
        worker.seed()
        self.provider.return_value = EVIDENCE | {"kind":"oneoff"}
        while worker.run_once():
            pass
        before = subscription_review(self.db, "demo")
        self.assertEqual(before["status"], "rejected")
        set_decision(self.db, "sibling", "rejected")
        restored = subscription_review(self.db, "demo")
        self.assertEqual(restored["status"], "confirmed")
        self.assertGreater(restored["version"], before["version"])
        self.assertFalse(worker.run_once())

    def test_worker_sends_public_merchant_and_payment_features(self):
        self.add_series("private-id", "SPOTIFY AB")
        self.assertEqual(self.enqueue(), 1)
        self.assertTrue(self.worker.run_once())
        self.provider.assert_called_once_with("Spotify", model_input(1099, "USD"))
        row = subscription_review(self.db, "private-id")
        self.assertEqual((row["kind"], row["decisionSource"], row["status"]), ("subscription", "ai", "confirmed"))

    def test_unrecognized_private_description_stays_local(self):
        self.add_series("unknown", "PRIVATE PERSON 000000123 PAY")
        self.provider.return_value = EVIDENCE | {"kind":"unknown", "reason":"Нужен продавец.", "sources":[]}
        self.enqueue()
        self.assertTrue(self.worker.run_once())
        self.provider.assert_called_once_with(None, model_input(1099, "USD"))
        review = subscription_review(self.db, "unknown")["ai"]
        self.assertEqual(review["reason"], "model_uncertain")

    def test_opt_in_sends_clean_merchant_and_omits_unusable_labels(self):
        self.add_series("demo", "FITNESS CLUB • карта ****1234 • заказ 987654")
        self.add_series("transfer", "ПЕРЕВОД ИВАНОВ И.И. 001234")
        worker=SubscriptionAI(lambda:connect(self.database), self.provider, allow_clean_labels=True)
        self.assertEqual(worker.seed(),2)
        self.assertTrue(worker.run_once())
        self.assertTrue(worker.run_once())
        self.assertEqual([call.args[0] for call in self.provider.call_args_list], ["FITNESS CLUB",None])
        self.assertIsNone(clean_merchant("https://pay.example.com/secret"))
        self.assertIsNone(clean_merchant("1234567890123456"))
        self.assertEqual(clean_merchant("Music Shop заказ ABC12345"),"Music Shop")
        self.assertEqual(clean_merchant("ООО Вектор клиент Иван Иванов"),"ООО Вектор")
        self.assertEqual(clean_merchant("LLC Acme Customer John Smith"),"LLC Acme")

    def test_cleaning_does_not_treat_person_names_or_free_text_as_merchant_names(self):
        for text in ("Анна Сергеевна Петрова", "Иван Петров", "John Smith", "Фитнес для Анны Петровой",
                     "Тренировка для Ани в понедельник", "SPIN STUDIO for John Smith", "GYM John Smith"):
            with self.subTest(text=text):
                self.assertIsNone(clean_merchant(text))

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
        self.provider.return_value = EVIDENCE | {"kind":"unknown"}
        self.assertTrue(self.worker.run_once())
        self.assertEqual(subscription_review(self.db, "demo")["ai"]["state"], "needs_review")

    def test_same_features_enqueue_once(self):
        self.add_series("demo", "Spotify")
        self.assertEqual(self.worker.seed(), 1)
        self.assertEqual(self.worker.seed(), 0)
        self.assertEqual(self.enqueue(), 0)
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.worker.seed(), 0)

    def test_model_verdict_drives_the_result_without_a_local_price_filter(self):
        result = model_result("Spotify", EVIDENCE | {"plans":[OFFER | {"amount":"11.99"}]})
        self.assertEqual((result["state"],result["kind"]),("determined","subscription"))
        self.assertEqual(model_result("Spotify", EVIDENCE | {"reason":""})["state"],"determined")
        uncertain = model_result("Spotify", EVIDENCE | {"kind":"unknown", "sources":["https://unrelated.example"]})
        self.assertEqual((uncertain["state"],uncertain["sources"]),("needs_review",[]))

    def test_old_model_jobs_are_requeued_once_and_explicit_manual_decisions_survive(self):
        self.add_series("demo","Spotify")
        self.add_series("owner","Netflix")
        set_decision(self.db,"owner","rejected")
        with self.db:
            self.db.execute("""INSERT INTO subscription_ai_job(series,feature,merchant,state,updated,next_attempt)
                VALUES ('demo','v1-feature','Spotify','needs_review',1,1)""")
        self.assertEqual(self.worker.seed(),1)
        self.assertEqual(self.worker.seed(),0)
        self.assertTrue(self.worker.run_once())
        self.assertEqual(subscription_review(self.db,"demo")["decisionSource"],"ai")
        self.assertEqual(subscription_review(self.db,"owner")["decisionSource"],"manual")

    def test_compatible_previous_decision_remains_visible_until_recalculated(self):
        self.add_series("demo", "Spotify")
        old_observed={"cadence":"месяц", "currency":"USD", "amount":1099, "count":2, "uniform":True}
        legacy=hashlib.sha256(json.dumps([1,"Spotify","На проверку",old_observed],ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        old_result=json.dumps({"kind":"subscription", "category":"Музыка", "sources":[PUBLIC_URL]})
        with self.db:
            self.db.execute("""INSERT INTO subscription_ai_job(series,feature,merchant,state,updated,next_attempt,result)
                VALUES ('demo',?,'Spotify','determined',1,1,?)""", (legacy,old_result))
        self.assertEqual(subscription_review(self.db,"demo")["status"],"confirmed")
        self.assertEqual(self.enqueue(),1)
        pending=subscription_review(self.db,"demo")
        self.assertEqual((pending["status"],pending["ai"]["refreshState"]),("confirmed","queued"))
        self.provider.return_value=EVIDENCE | {"kind":"unknown"}
        self.assertTrue(self.worker.run_once())
        self.assertEqual(subscription_review(self.db,"demo")["status"],"candidate")

    def test_newer_uncertain_verdict_does_not_restore_older_confirmation(self):
        self.add_series("demo", "Spotify")
        observed={"cadence":"месяц", "currency":"USD", "amount":1099}
        v1=[1,"Spotify","На проверку",observed | {"count":2,"uniform":True}]
        v2=[2,"Spotify",observed]
        def digest(fields):
            return hashlib.sha256(json.dumps(fields,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        with self.db:
            self.db.executemany("""INSERT INTO subscription_ai_job(series,feature,merchant,state,updated,next_attempt,result)
                VALUES ('demo',?,'Spotify',?,?,1,?)""", ((digest(v1),"determined",1,'{"kind":"subscription","category":"Музыка"}'),
                                                           (digest(v2),"needs_review",2,'{"reason":"model_uncertain"}')))
        item=subscription_review(self.db,"demo")
        self.assertEqual((item["status"],item["ai"]["state"]),("candidate","needs_review"))

    def test_platform_prompt_refresh_keeps_only_the_exact_previous_verdict_visible(self):
        for key, brand in (("demo", "Boosty"), ("direct", "Spotify"), ("changed", "Tribute"), ("manual", "Boosty")):
            self.add_series(key, brand)
        set_decision(self.db, "manual", "rejected")
        previous = json.dumps({"kind":"subscription", "category":"Подписки", "sources":[]})
        with self.db:
            for key, brand, amount in (("demo", "Boosty", 1099), ("direct", "Spotify", 1099), ("changed", "Tribute", 2499)):
                self.db.execute("""INSERT INTO subscription_ai_job(series,feature,merchant,state,updated,next_attempt,result)
                    VALUES (?,?,?,'determined',1,1,?)""", (key,feature_hash([3,brand,model_input(amount,"USD")]),brand,previous))
        self.assertEqual(self.enqueue(), 2)
        self.assertEqual(self.enqueue(), 0)
        pending = subscription_review(self.db, "demo")
        self.assertEqual((pending["status"],pending["ai"]["refreshState"]),("confirmed","queued"))
        self.assertEqual(subscription_review(self.db, "changed")["ai"]["state"], "queued")
        self.assertEqual(subscription_review(self.db, "manual")["decisionSource"], "manual")
        self.provider.return_value = EVIDENCE | {"kind":"unknown"}
        while self.worker.run_once():
            pass
        reviewed = subscription_review(self.db, "demo")
        self.assertEqual((reviewed["status"], reviewed["ai"]["state"]), ("candidate", "needs_review"))
        self.assertGreater(reviewed["version"], pending["version"])

    def test_multi_product_platform_verdict_weighs_schedule_without_requiring_a_plan_name(self):
        with patch.object(OpenAIResearch, "_respond") as respond:
            respond.side_effect = [{"reason":"Подписки и донаты.","sources":[]}, EVIDENCE, EVIDENCE]
            client = OpenAIResearch("sk-synthetic")
            client.review_candidate("Boosty", model_input(1099, "USD"))
            client.review_candidate(None, model_input(1099, "USD"))
        search, platform, unnamed = (call.args[0] for call in respond.call_args_list)
        self.assertEqual(search["input"], "Boosty")
        self.assertNotIn("tools", platform)
        self.assertEqual(json.loads(platform["input"])["merchant_role"], "platform_or_processor")
        self.assertIn("separate payment type from service identity", platform["instructions"])
        self.assertIn("distinct billing dates", platform["instructions"])
        self.assertNotIn("separate payment type from service identity", unnamed["instructions"])

    def test_incomplete_platform_refresh_keeps_the_prior_verdict_until_retry(self):
        self.add_series("demo", "Boosty")
        previous = json.dumps({"kind":"subscription", "category":"Подписки", "sources":[]})
        feature = feature_hash([3, "Boosty", model_input(1099, "USD")])
        with self.db:
            self.db.execute("""INSERT INTO subscription_ai_job(series,feature,merchant,state,updated,next_attempt,result)
                VALUES ('demo',?,'Boosty','determined',1,1,?)""", (feature,previous))
        self.assertEqual(self.enqueue(), 1)
        previous_version = subscription_review(self.db, "demo")["version"]
        self.provider.side_effect = ResearchError("research_incomplete")
        self.assertTrue(self.worker.run_once())
        failed = subscription_review(self.db, "demo")
        self.assertEqual((failed["status"], failed["ai"]["state"], failed["ai"]["refreshState"], failed["version"]),
                         ("confirmed", "determined", "unavailable", previous_version))
        self.provider.side_effect = None
        self.provider.return_value = EVIDENCE | {"kind":"unknown"}
        self.worker.seed()
        self.assertTrue(self.worker.run_once())
        retried = subscription_review(self.db, "demo")
        self.assertEqual((retried["status"], retried["ai"]["state"]), ("candidate", "needs_review"))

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
        self.assertEqual((payload["model"],payload["reasoning"]),("gpt-6.2-sol",{"effort":"medium"}))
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

    def test_web_search_is_separate_from_verdict_and_only_sees_public_name(self):
        web = {"status":"completed", "output":[{"type":"web_search_call", "status":"completed",
            "action":{"type":"search", "sources":[{"url":PUBLIC_URL}]}},
            {"type":"message", "content":[{"type":"output_text", "text":json.dumps(EVIDENCE)}]}]}
        model = {"status":"completed", "output":[{"type":"message", "content":[{"type":"output_text", "text":json.dumps({
            "kind":"subscription", "reason":"Есть признаки регулярной подписки.", "service":"Premium", "category":"Музыка"})}]}]}
        opener=MagicMock()
        opener.open.return_value.__enter__.return_value.read.side_effect=[json.dumps(web).encode(),json.dumps(model).encode()]
        observed={"amount":1234,"currency":"private currency annotation","cadence":"месяц"}
        result=OpenAIResearch("sk-synthetic",opener=opener).review_candidate("Spotify",observed)
        first,second=[json.loads(call.args[0].data) for call in opener.open.call_args_list]
        self.assertEqual(first["input"],"Spotify")
        self.assertEqual(first["tools"][0]["type"],"web_search")
        self.assertNotIn("tools",second)
        self.assertEqual(json.loads(second["input"])["payment"],{"amount":"12.34","currency":None,"cadence":"месяц"})
        self.assertEqual(result["sources"],[PUBLIC_URL])

    def test_opt_in_research_uses_cleaned_name_without_domain_allowlist(self):
        source="https://www.fitnessbrand.ru/memberships"
        web={"status":"completed", "output":[{"type":"web_search_call", "status":"completed",
             "action":{"type":"search", "sources":[{"url":source}]}},
             {"type":"message", "content":[{"type":"output_text", "text":json.dumps(EVIDENCE | {"sources":[source]})}]}]}
        model={"status":"completed", "output":[{"type":"message", "content":[{"type":"output_text", "text":json.dumps({
            "kind":"subscription","reason":"Подходящий абонемент.","service":"Фитнес","category":"Спорт"})}]}]}
        opener=MagicMock()
        opener.open.return_value.__enter__.return_value.read.side_effect=[json.dumps(web).encode(),json.dumps(model).encode()]
        result=OpenAIResearch("sk-synthetic",allow_clean_labels=True,opener=opener).review_candidate(
            "FITNESS BRAND", {"amount":250000,"currency":"RUB","cadence":"месяц"})
        payloads=[json.loads(call.args[0].data) for call in opener.open.call_args_list]
        self.assertEqual(payloads[0]["input"],"FITNESS BRAND")
        self.assertEqual(payloads[0]["tools"],[{"type":"web_search"}])
        self.assertNotIn("tools",payloads[1])
        self.assertEqual(result["sources"],[source])

    def test_interrupted_http_body_is_retryable_and_sanitized(self):
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.read.side_effect = IncompleteRead(b"internal response")
        with self.assertRaises(ResearchError) as captured:
            OpenAIResearch("sk-secret", opener=opener).research_merchant("Spotify")
        self.assertEqual((captured.exception.code, captured.exception.retry), ("provider_unavailable", True))
        self.assertNotIn("internal response", str(captured.exception))
