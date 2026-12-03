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
