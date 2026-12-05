import unittest

from invest_workspace import (
    asset_results,
    bond_metrics,
    bond_results,
    closing_twr,
    growth_rows,
    risk_statistics,
)


class WorkspaceCalculations(unittest.TestCase):
    def test_growth_removes_external_flow_and_preserves_unknown(self):
        points = [
            {"date":"2026-10-31","value":"100"},
            {"date":"2026-11-01","value":"160"},
            {"date":"2026-11-02","value":None},
            {"date":"2026-11-03","value":"175"},
        ]
        growth = growth_rows(points,[{"date":"2026-11-01","amount":"50"}])
        self.assertEqual([row["value"] for row in growth["profit"]], ["10",None,"25"])
        self.assertEqual(growth["monthly"][0], {"month":"2026-11","value":"25","percent":"25","through":"2026-11-03"})
        unknown = growth_rows(points,[{"date":"2026-11-01","amount":None}])
        self.assertIsNone(unknown["monthly"][0]["value"])

    def test_risk_uses_only_comparable_dates_and_requires_explicit_rate(self):
        points = [{"date":day,"value":v} for day,v in (
            ("2026-10-31","100"),("2026-11-01","110"),("2026-11-02","99"),("2026-11-03","118.8"))]
        index = {p["date"]:{"value":p["value"]} for p in points}
        metrics = risk_statistics(points,[],index,minimum=3)
        self.assertEqual(metrics["beta"]["value"],"1")
        self.assertEqual(metrics["sharpe"]["reason"],"rate_required")
        self.assertIsNotNone(risk_statistics(points,[],index,rate="0",minimum=3)["sortino"]["value"])

    def test_bonds_require_explicit_complete_same_currency_cashflows(self):
        result = bond_metrics("1000","2026-01-01",[("2027-01-01","1100")],complete=True)
        self.assertEqual(result["simple"],"10")
        self.assertEqual(result["effective"],"10")
        self.assertEqual(result["duration"],"1")
        self.assertIsNone(bond_metrics("1000","2026-01-01",[("2027-01-01","100")],complete=False)["effective"])

    def test_bond_yield_requires_confirmed_principal_and_no_upcoming_offer(self):
        nominal = {"value":"1000","currency":"RUB"}
        bond = {"fixed":True,"frequency":1,"maturity":"2027-01-01","nominal":nominal,
                "coupons":[{"date":"2027-01-01","amount":{"value":"100","currency":"RUB"}}]}
        self.assertIsNone(bond_results(bond,"2026-01-01","1000")["effective"])
        bond["redemptions"] = [{"date":"2027-01-01","amount":nominal,"kind":"redemption"}]
        self.assertEqual(bond_results(bond,"2026-01-01","1000")["effective"],"10")
        self.assertIsNone(bond_results(bond | {"offers":["2026-06-01"]},"2026-01-01","1000")["effective"])

    def test_asset_rankings_use_only_selected_account_and_reject_unknown_basis(self):
        points = [{"value":"100","positions":{"asset":"100"}},{"value":"160","positions":{"asset":"160"}}]
        trade = {"date":"2026-11-01T12:00:00+00:00","type":"OPERATION_TYPE_BUY","state":"OPERATION_STATE_EXECUTED",
                 "instrumentUid":"asset","account":"a","payment":{"value":"-50","currency":"RUB"}}
        result = asset_results([trade,trade | {"account":"b"}],points,{},"a","2026-11-01","2026-11-02")
        self.assertEqual(result[0]["value"],"10")
        transfer=trade | {"type":"OPERATION_TYPE_INPUT_SECURITIES","payment":None}
        result = asset_results([trade,transfer],points,{},"a","2026-11-01","2026-11-02")
        self.assertIsNone(result[0]["value"])

    def test_closing_twr_discounts_flows_and_fails_without_opening_value(self):
        points=[{"date":"2026-11-01","value":"100"},{"date":"2026-11-02","value":"160"}]
        self.assertEqual(closing_twr(points,[{"date":"2026-11-02","amount":"50"}])["value"],"10")
        self.assertIsNone(closing_twr([points[0] | {"value":None},points[1]],[])["value"])
