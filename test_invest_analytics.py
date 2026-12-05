import unittest
from decimal import Decimal

from invest_analytics import FifoBook, build_valuation_series, calculate_returns, xirr

FIRST = "2025-01-01"
MID = "2026-01-01"
LAST = "2027-01-01"


class PortfolioAnalyticsTests(unittest.TestCase):
    def test_profit_and_xirr_need_endpoints_but_not_every_daily_value(self):
        series = {"points":[{"date":FIRST,"value":"100"}, {"date":MID,"value":None},
                            {"date":LAST,"value":"125"}]}
        result = calculate_returns(series, [])
        self.assertEqual(result["profit"], "25")
        self.assertIsNotNone(result["xirr"]["value"])
        self.assertEqual(result["twr"]["reason"],"incomplete_valuation")

    def test_unpriced_position_retains_identified_subtotal_without_confirming_total(self):
        series=build_valuation_series(None,(FIRST,FIRST),{"days":{FIRST:{"cash":{"RUB":"10"},
            "holdings":{"paper":"2","no-quote":"1"}}},"quotes":{("paper",FIRST):{"close":"40","currency":"RUB","unit":"money"}}})
        point=series["points"][0]
        self.assertIsNone(point["value"])
        self.assertEqual(point["confirmedSubtotal"],"90")
        self.assertEqual(point["positions"],{"paper":"80"})
        self.assertEqual(point["unpriced"],{"no-quote":"missing_quote"})

    def test_reference_returns(self):
        series = {"points":[{"date":FIRST,"value":"0"}, {"date":MID,"value":"1300"}]}
        self.assertEqual(calculate_returns(series, [{"date":FIRST,"amount":"1200"}])["profit"], "100")
        self.assertAlmostEqual(float(xirr([(FIRST, "-1000"), (MID, "1100")])["value"]), 10.0, places=7)
        series = {"points":[{"date":FIRST,"value":"100"}, {"date":MID,"value":"110"},
                            {"date":LAST,"value":"189"}]}
        result = calculate_returns(series, [{"date":MID,"amount":"100","before":"110","after":"210"}])
        self.assertEqual(result["twr"]["value"], "-1")

    def test_xirr_rejects_multiple_and_absent_roots(self):
        self.assertEqual(xirr([(FIRST, "-100"), (MID, "230"), (LAST, "-132")])["reason"], "multiple_roots")
        self.assertEqual(xirr([(FIRST, "-100"), (MID, "140"), (LAST, "-100")])["reason"], "no_root")
        self.assertEqual(xirr([(FIRST, "-100"), (MID, "200"), (LAST, "-100")])["value"], "0")

    def test_fifo_and_internal_transfer(self):
        book = FifoBook()
        book.buy("closed", "paper", "1", "100", FIRST)
        book.buy("closed", "paper", "1", "120", MID)
        book.transfer("closed", "active", "paper", "2")
        self.assertEqual(book.sell("active", "paper", "1", "150", "2"), Decimal(48))
        self.assertEqual(book.basis("active", "paper"), Decimal(120))
        self.assertEqual(book.basis("closed", "paper"), Decimal(0))

    def test_missing_quote_or_fx_breaks_return(self):
        marked = {"2025-01-01":{"cash":{"USD":"2"},"holdings":{"bond":"1"}},
                  "2025-01-02":{"cash":{"USD":"2"},"holdings":{"bond":"1"}}}
        observations = {"days":marked, "quotes":{("bond", FIRST):{"close":"101","currency":"RUB","unit":"points"}},
            "bonds":{("bond", FIRST):{"nominal":{"value":"1000","currency":"RUB"},"aci":{"value":"5","currency":"RUB"}}},
            "fx":{("USD", FIRST):{"value":"8000","nominal":"100"}}}
        series = build_valuation_series("all", (FIRST,"2025-01-02"), observations)
        self.assertEqual([point["value"] for point in series["points"]], ["1175", None])
        self.assertIsNone(calculate_returns(series, [])["profit"])
        self.assertEqual(calculate_returns(series, [])["twr"]["reason"], "incomplete_valuation")
