from . import fresh, hooks, purchases, scenarios


def post_init_hook(env):
    hooks.seed_demo_data(env)
    scenarios.seed_scenarios(env)
    fresh.seed_fresh_products(env)
    fresh.plan_fresh_products(env)
    purchases.seed_purchases(env)
