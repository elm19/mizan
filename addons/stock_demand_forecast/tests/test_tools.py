import math
import random
from datetime import date

from odoo.tests import BaseCase, tagged

from odoo.addons.stock_demand_forecast.tools import linear_regression, rl_q_learning
from odoo.addons.stock_demand_forecast.tools.periods import (
    iter_periods, period_days, period_start, quantity_between)


@tagged('at_install', '-post_install')
class TestTools(BaseCase):

    def test_periods(self):
        self.assertEqual(period_start(date(2026, 12, 18), 'week'), date(2026, 12, 14))
        self.assertEqual(
            list(iter_periods(date(2026, 1, 15), date(2026, 3, 1), 'month')),
            [date(2026, 1, 1), date(2026, 2, 1)])

    def test_quantity_between_is_pro_rata(self):
        quantities = {date(2026, 1, 1): 31.0, date(2026, 2, 1): 56.0}
        self.assertAlmostEqual(
            quantity_between(quantities, 'month', date(2026, 1, 30), date(2026, 2, 4)), 2 * 1 + 3 * 2)

    def test_regression_recovers_trend_and_yearly_cycle(self):
        def rate(day):
            middle = day.toordinal() + period_days(day, 'month') / 2
            return 10 + 0.01 * (middle - date(2023, 1, 1).toordinal()) \
                + 3 * math.sin(2 * math.pi * middle / 365.25)

        months = list(iter_periods(date(2023, 1, 1), date(2026, 1, 1), 'month'))
        state = linear_regression.fit([(m, rate(m) * period_days(m, 'month')) for m in months], 'month')
        future = list(iter_periods(date(2026, 1, 1), date(2027, 1, 1), 'month'))
        for month, quantity in zip(future, linear_regression.predict(state, future, 'month')):
            self.assertAlmostEqual(quantity, rate(month) * period_days(month, 'month'), places=2)

    def test_regression_recovers_weekdays(self):
        days = list(iter_periods(date(2026, 1, 5), date(2026, 3, 2), 'day'))
        state = linear_regression.fit([(d, 20.0 if d.weekday() == 4 else 5.0) for d in days], 'day')
        predicted = linear_regression.predict(state, [date(2026, 3, 5), date(2026, 3, 6)], 'day')
        self.assertAlmostEqual(predicted[0], 5.0, places=3)
        self.assertAlmostEqual(predicted[1], 20.0, places=3)

    def test_regression_survives_constant_demand(self):
        months = list(iter_periods(date(2025, 1, 1), date(2025, 8, 1), 'month'))
        state = linear_regression.fit([(m, 0.0) for m in months], 'month')
        self.assertAlmostEqual(linear_regression.predict(state, [date(2025, 8, 1)], 'month')[0], 0.0)

    def test_q_learning_always_orders(self):
        """Staying out of stock must cost more than ordering, however long the cycle is."""
        rng = random.Random(3)
        ratios = [rng.uniform(0.5, 1.5) for _day in range(400)]
        for cycle in (1, 7, 30):
            with self.subTest(cycle=cycle):
                policy = rl_q_learning.fit(ratios, 1, cycle, 0.95)
                self.assertGreater(policy['min_days'], 1)
                self.assertGreater(rl_q_learning.replay(ratios, 1, policy['min_days'], policy['max_days'])['served'], 0.97)
