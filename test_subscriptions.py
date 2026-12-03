import unittest

from finance_hub import connect, set_decision, snapshot
from subscriptions import refresh_subscriptions


class SubscriptionRefreshTests(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(connect(":memory:"))

    def add_payments(self, *payments):
        with self.db:
            self.db.executemany("INSERT INTO operation VALUES (?,?,?,?,?,?,?,?,?)", [
                (key, day + "T10:00:00", "Карта", "Spotify", "Цифровые товары", "RUB", -price, "Ок", 1)
                for key, day, price in payments
            ])
            refresh_subscriptions(self.db)

    def series(self):
        return {row["id"]: (row["status"], row["cadence"], tuple(row["operations"]))
                for row in snapshot(self.db)["series"]}

    def test_rejected_monthly_series_survives_tariff_change(self):
        self.add_payments((1, "2026-09-02", 39900), (2, "2026-10-02", 39900), (3, "2026-11-02", 39900))
        key, = self.series()
        set_decision(self.db, key, "rejected")

        for payment in ((4, "2026-12-02", 49900), (5, "2027-01-02", 49900), (6, "2027-02-02", 49900)):
            with self.subTest(payment=payment):
                self.add_payments(payment)
                expected = {key: ("rejected", "месяц", tuple(range(1, payment[0] + 1)))}
                self.assertEqual(self.series(), expected)
                with self.db:
                    refresh_subscriptions(self.db)
                self.assertEqual(self.series(), expected)

    def test_reviewed_unknown_cadence_can_become_monthly(self):
        self.add_payments((1, "2026-10-02", 39900))
        key, = self.series()
        set_decision(self.db, key, "confirmed")

        self.add_payments((2, "2026-11-02", 39900), (3, "2026-12-02", 39900))
        self.assertEqual(self.series(), {key: ("confirmed", "месяц", (1, 2, 3))})

    def test_same_day_identical_charges_are_not_arbitrarily_attached_to_rejected_series(self):
        self.add_payments((1, "2026-09-02", 39900), (2, "2026-10-02", 39900), (3, "2026-11-02", 39900))
        key, = self.series()
        set_decision(self.db, key, "rejected")

        self.add_payments((4, "2026-12-02", 39900), (5, "2026-12-02", 39900))
        state = self.series()
        self.assertEqual(state[key], ("rejected", "месяц", (1, 2, 3)))
        self.assertEqual(sorted(op for id_, (status, _, ops) in state.items()
                                if id_ != key and status == "candidate" for op in ops), [4, 5])
        with self.db:
            refresh_subscriptions(self.db)
        self.assertEqual(self.series(), state)

    def test_distinguishes_tariff_change_from_parallel_payments_by_same_merchant(self):
        self.add_payments((1, "2026-09-02", 39900), (2, "2026-10-02", 39900), (3, "2026-11-02", 39900),
                          (4, "2026-09-02", 89900), (5, "2026-10-02", 89900), (6, "2026-11-02", 89900))
        first, second = sorted(self.series(), key=lambda key: self.series()[key][2])
        set_decision(self.db, first, "confirmed")
        set_decision(self.db, second, "rejected")

        self.add_payments((7, "2026-12-02", 49900), (8, "2026-12-02", 89900))
        self.assertEqual(self.series(), {first: ("confirmed", "месяц", (1, 2, 3, 7)),
                                        second: ("rejected", "месяц", (4, 5, 6, 8))})

    def test_charge_with_two_plausible_series_reaches_queue_without_inheriting_decision(self):
        self.add_payments((1, "2026-09-02", 39900), (2, "2026-10-02", 39900), (3, "2026-11-02", 39900),
                          (4, "2026-09-06", 89900), (5, "2026-10-06", 89900), (6, "2026-11-06", 89900))
        first, second = sorted(self.series(), key=lambda key: self.series()[key][2])
        set_decision(self.db, first, "confirmed")
        set_decision(self.db, second, "rejected")

        self.add_payments((7, "2026-12-04", 49900))
        state = self.series()
        self.assertEqual(state.pop(first), ("confirmed", "месяц", (1, 2, 3)))
        self.assertEqual(state.pop(second), ("rejected", "месяц", (4, 5, 6)))
        self.assertEqual(list(state.values()), [("candidate", "не определена", (7,))])
