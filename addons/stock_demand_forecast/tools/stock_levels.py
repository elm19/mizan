"""The two formulas of a Min/Max that knows the costs and how irregular the deliveries are.

In pure Python and without Odoo, like the other tools.
"""
import math
from statistics import NormalDist

# The service levels that can be entered: under 50%, the safety stock would be negative.
SERVICE_LIMITS = (0.5, 0.999)


def get_service_level(stockout_cost, holding_cost, daily_demand, quantity):
    """The service level worth paying for: p*D / (p*D + h*Q).

    :param stockout_cost: p, cost of a missing unit
    :param holding_cost: h, cost of keeping a unit for a day
    :param daily_demand: D
    :param quantity: Q, what is ordered each time
    :return: the level within `SERVICE_LIMITS`, and the one that the costs ask for. `(None, None)`
        when the costs or the demand say nothing.
    """
    missing, kept = stockout_cost * daily_demand, holding_cost * quantity
    if not missing + kept:
        return None, None
    wanted = missing / (missing + kept)
    low, high = SERVICE_LIMITS
    return min(max(wanted, low), high), wanted


def get_safety_stock(service_level, days, demand_deviation, daily_demand=0.0, delay_deviation=0.0):
    """z * sqrt(L * sigma_demand^2 + d^2 * sigma_delay^2)

    :param days: L, days until an order is received
    :param demand_deviation: standard deviation of the demand of a day
    :param daily_demand: d
    :param delay_deviation: standard deviation of the delay, in days. 0 for the original formula.
    """
    return NormalDist().inv_cdf(service_level) * math.sqrt(
        days * demand_deviation ** 2 + (daily_demand * delay_deviation) ** 2)
