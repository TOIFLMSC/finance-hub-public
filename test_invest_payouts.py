import unittest

from invest_payouts import build_payout_calendar


class PayoutCalendarTests(unittest.TestCase):
    def test_coupon_and_redemption_stay_distinct(self):
        data = [
            {"key":1,"date":"2026-03-12T06:00:00Z","type":"OPERATION_TYPE_COUPON",
             "state":"OPERATION_STATE_EXECUTED","payment":{"value":"60","currency":"RUB"}},
            {"key":2,"date":"2026-03-14T06:00:00Z","type":"OPERATION_TYPE_BOND_REPAYMENT_FULL",
             "state":"OPERATION_STATE_EXECUTED","payment":{"value":"1000","currency":"RUB"}},
        ]
        expected = [{"kind":"coupon","time":"2026-04-12T06:00:00Z","amount":{"value":"60","currency":"RUB"}}]
        calendar = build_payout_calendar("all", ("2026-03-01","2026-04-30"), data, expected)
        self.assertEqual([row["kind"] for row in calendar["posted"]], ["coupon", "redemption"])
        self.assertEqual(calendar["regularTotals"], {"RUB":"60"})
        self.assertEqual(len(calendar["announced"]), 1)

    def test_announcements_estimate_rights_quantity_and_ignore_known_zero(self):
        issuer = {"instrument":"demo", "status":"announced", "kind":"amortization", "time":"2026-04-12T06:00:00Z",
                  "rightsTime":"2026-04-04T07:00:00Z", "amount":{"value":"6", "currency":"RUB"}}
        period = ("2026-04-08", "2026-04-30")
        covered = {"2026-04-04":{"holdings":{"demo":"10"}}}
        estimate = build_payout_calendar("demo", period, [], [issuer], holdings=covered)["announced"][0]["estimate"]
        self.assertEqual(estimate, {"value":"60", "currency":"RUB"})
        self.assertIsNone(build_payout_calendar("demo", period, [], [issuer])["announced"][0]["estimate"])
        covered["2026-04-04"]["holdings"].clear()
        self.assertEqual(build_payout_calendar("demo", period, [], [issuer], holdings=covered)["announced"], [])
