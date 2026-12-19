"""What each family of models is, in plain words.

The texts are copied on the forecasting models, in the database, for the users and for any tool
that has to explain a result without access to this code.
"""

CATEGORIES = [
    ('statistics', 'Statistics'),
    ('reinforcement', 'Learnt by Trial and Error'),
    ('other', 'Other'),
]

GUIDES = {
    'linear_regression': {
        'category': 'statistics',
        'description': (
            "Draws the straight line that fits the past sales best, and adds the habits of the "
            "year and of the week to it."),
        'how_it_works': (
            "The daily sales are explained by a base quantity, a steady growth or decline (trend), "
            "a yearly wave and one effect per weekday. The weight of each is the one that makes "
            "the squared errors on the past sales as small as possible (ordinary least squares). "
            "To predict, the same weights are applied to the future dates."),
        'when_to_use': (
            "Products sold regularly, with a clear growth, decline or season. A good first choice: "
            "it trains instantly and is the easiest to explain."),
        'limitations': (
            "It assumes that the trend goes on as it was: it reacts slowly when the sales change "
            "suddenly, and predicts poorly the products sold once in a while. The yearly wave "
            "needs 18 months of sales."),
        'reading_guide': (
            "columns lists the effects and coefficients their weights, in units a day. intercept: "
            "daily sales at the date given by origin. trend: units a day gained each year. "
            "year_sin and year_cos: the yearly wave. weekday_1 to weekday_6: Tuesday to Sunday "
            "compared to Monday."),
    },
    'exponential_smoothing': {
        'category': 'statistics',
        'description': (
            "Follows the level of the sales as it moves, giving more importance to the latest "
            "periods than to the old ones (Holt-Winters)."),
        'how_it_works': (
            "The model goes through the sales in order and keeps three values up to date: the "
            "current level, the current trend and the usual pattern of the season. After each "
            "period, they move a little towards what was really sold. How fast they move is "
            "chosen by trying several speeds and keeping the one with the smallest errors. The "
            "trend fades over the future periods, so that a growth does not go on forever."),
        'when_to_use': (
            "Products whose sales level changes over time, without following a straight line. "
            "Also good for recent products."),
        'limitations': (
            "It follows the changes, so it is always slightly late. The yearly season needs two "
            "years of sales, and is not learnt when planning daily (the week is)."),
        'reading_guide': (
            "level: daily sales at the end of the history. trend: change per period, faded by "
            "damping at each step. seasonal: what each position of the season adds, in units a "
            "day. alpha, beta, gamma: how fast the level, the trend and the season adapt, from 0 "
            "(never) to 1 (only the last period counts)."),
    },
    'intermittent_demand': {
        'category': 'statistics',
        'description': (
            "Made for the products sold once in a while: learns separately how often they sell "
            "and how much is sold each time (Croston, TSB variant)."),
        'how_it_works': (
            "The average of a product that rarely sells says little. This model estimates the "
            "chance that a period has sales, and the quantity sold when it does. Both are updated "
            "as the periods go by. The prediction is one multiplied by the other."),
        'when_to_use': (
            "Spare parts, expensive items, project orders: anything with many periods without sales."),
        'limitations': (
            "The prediction is the same for every future period: it tells how much is needed on "
            "average, not when the next order comes. It ignores the trend and the season."),
        'reading_guide': (
            "sale_chance: chance that a period has sales, from 0 to 1. sale_size_per_day: quantity "
            "sold in the periods with sales, in units a day. Their product is the prediction. "
            "size_step and chance_step: how fast they adapt."),
    },
    'rl_bandit': {
        'category': 'reinforcement',
        'description': (
            "Predicts the sales: it decides no order. It learns by trial and error which simple strategy "
            "predicts this product best, and mixes the best ones (multi-armed bandit)."),
        'how_it_works': (
            "The model chooses a forecasting strategy. Actions: expect the latest sales to repeat, "
            "the recent average, the average of the year, the momentum, or the same time last "
            "year. Reward: the closer the strategy was to the sales that followed, the better. "
            "The model goes back to every past date, many times. It picks at random at first "
            "(exploration), then more and more what earned the most (exploitation). The latest "
            "dates count more than the old ones. The prediction mixes the strategies according "
            "to what they earned."),
        'when_to_use': (
            "When you do not know which method suits a product, or when its behaviour changes "
            "over time: the model finds out by itself."),
        'limitations': (
            "It cannot do better than the strategies it chooses from. In particular, it follows a "
            "long steady growth with some delay. It needs a bit more history than the others."),
        'reading_guide': (
            "weights: share of each strategy in the prediction. average_error: average miss of "
            "each strategy, relative to the average sales (0.1 = 10%). rates: what each strategy "
            "expects, in units a day; for last_year, the adjustment applied to last_year_rates. "
            "weekday_factors: Monday to Sunday, 1 being an average day."),
    },
    'rl_policy_gradient': {
        'category': 'reinforcement',
        'description': (
            "Predicts the sales: it decides no order. It observes the situation of the product, answers with "
            "a quantity, and improves its way of answering from the rewards it gets (policy "
            "gradient, REINFORCE)."),
        'how_it_works': (
            "Observation: recent sales, sales of the past year, momentum, time of the year, "
            "weekday. Action: the quantity expected. Reward: the closer to the real sales, the "
            "better; beyond a certain distance the penalty grows more slowly, so that a one-off "
            "peak does not dictate the policy. On thousands of past situations, the model tries "
            "slightly more and slightly less than what it believes, and moves towards what earned "
            "the best reward."),
        'when_to_use': (
            "Products that depend on several things at once (season, weekday, recent level), with "
            "at least a year of sales and possibly some exceptional orders."),
        'limitations': (
            "It takes longer to train, and its result varies slightly from one set of sales to "
            "another. With little history, the simpler models are safer. It may expect too little "
            "for products sold in rare and big orders."),
        'reading_guide': (
            "policy holds one weight per entry of columns. base: the average level. recent and "
            "long: weight of the recent sales and of the sales of the past year. momentum: weight "
            "of the recent change. year_sin and year_cos: yearly wave. weekday_0 to weekday_6: "
            "Monday to Sunday. Everything is multiplied by scale, the average daily sales. "
            "situation: what the model observed at the end of the history."),
    },
    'rl_q_learning': {
        'category': 'reinforcement',
        'description': (
            "Calculates a Min and a Max, once: it does not decide each day as the models do. It plays the warehouse manager on the real sales of "
            "the product and learns when to order and how much: it decides the Min and the Max "
            "directly (Q-learning)."),
        'how_it_works': (
            "State: the quantity in stock or on order. Action: order nothing, or order up to a "
            "level. Cost: every unit kept, every unit missing, and every order. In a simulated "
            "warehouse where the demand comes from the real sales, the model plays thousands of "
            "days and learns the long-term cost of each stock level. Min is the level below which "
            "ordering becomes worth it, Max the best level to order up to. The costs follow the "
            "settings: a higher service level makes a missing unit more expensive, a longer "
            "frequency makes an order and a missing unit more expensive. The demand itself is predicted with a "
            "linear regression, and the levels follow it."),
        'when_to_use': (
            "Products kept in stock, when the stock is expensive: the usual formula assumes "
            "regular errors, while the model learns from the real ones. It often needs less stock."),
        'limitations': (
            "It accepts a few more shortages than the formula when that costs less overall: check "
            "the replayed results. The levels are learnt for a lead time, a frequency and a "
            "service level: it must be trained again when one of them changes. For a short shelf "
            "life, or for a component that is not sold itself, only its demand prediction is used. "
            "The usual formula replaces a policy that would have served at least 5 points less of "
            "the demand, which happens with rare sales."),
        'reading_guide': (
            "demand: the linear regression that predicts the sales. policy: min_days and max_days "
            "are the levels, in days of expected demand. protection_days: days until an order is "
            "received. missing_cost and order_cost: compared to keeping one day of demand for a "
            "day. replay: share of the demand served, average stock and number of orders, when "
            "running the last year of sales with the learnt policy and with the usual formula."),
    },
}

METRICS_GUIDE = (
    "The quality is measured by hiding the latest fifth of the sales from the model and asking it "
    "to predict them. accuracy: 100% minus the total error relative to the quantity sold. gain: "
    "how much smaller the error is than with the plain average (negative: the average does "
    "better). bias: positive when it expects too much. mae and rmse: average error per period, in "
    "units.")
