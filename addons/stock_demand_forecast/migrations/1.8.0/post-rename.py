"""Rename the forecasting models called "RL: ...", so that nobody takes them for the agents.

These records are noupdate. Only what still has its original value is changed: a name or a text
entered by a person is kept."""
import hashlib

from odoo import SUPERUSER_ID, api

from odoo.addons.stock_demand_forecast.models.model_guides import GUIDES, METRICS_GUIDE

NAMES = {
    'forecast_model_rl_bandit': ('RL: Strategy Bandit', 'Strategy Mix (Bandit)'),
    'forecast_model_rl_policy_gradient': ('RL: Policy Gradient', 'Trial-and-Error Forecast (Policy Gradient)'),
    'forecast_model_rl_q_learning': ('RL: Q-Learning Stock Policy', 'Learnt Min/Max (Q-Learning)'),
}
# Checksums of the previous texts of the guides.
OLD_GUIDES = {
    'rl_bandit': {
        'description': '67bb47998713f8ab1be12c83ce5113ce',
        'how_it_works': 'd38269e36db0f1d7882e2f556bef5d30',
        'when_to_use': '117c0a16fe4ce839b1b16ac90733c0fe',
        'limitations': 'b7999668b249817a0e373794978a1267',
        'reading_guide': '4bbbac0b00ba349ece0b04984839061b',
    },
    'rl_policy_gradient': {
        'description': '110b6541e5f99cb9e945c7da9da34164',
        'how_it_works': 'ada8c1040eadf0f0a0045f9c59254aaa',
        'when_to_use': '5cde7178d35aaa222a10993356da1760',
        'limitations': '04e4587debe6b5f499f555130f87d6a5',
        'reading_guide': 'dd8a2f1f5798bffeb075ef052115b1d9',
    },
    'rl_q_learning': {
        'description': 'e9aad687ce39b92593d234f62c1589cf',
        'how_it_works': '1843056151269f3da3b6d68d59b1e028',
        'when_to_use': '04ded8a0a1357eb7f2eb0bcf4e333244',
        'limitations': 'c94403b66490780687b28da9ae5d03e8',
        'reading_guide': 'cd466e430cbf8b1c5d9b211e01bf98ad',
    },
}


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {'lang': 'en_US'})
    for xmlid, (old, new) in NAMES.items():
        model = env.ref(f'stock_demand_forecast.{xmlid}', raise_if_not_found=False)
        if not model or model.name != old:
            continue
        model.name = new
        # The explanations written with the previous name would point to nothing.
        for table, column in (
            ('stock_warehouse_orderpoint', 'planning_explanation'),
            ('demand_forecast', 'explanation'),
            ('demand_forecast_training', 'explanation'),
        ):
            cr.execute(
                f"UPDATE {table} SET {column} = replace({column}, %s, %s) WHERE {column} LIKE %s",  # noqa: S608
                [old, new, f'%{old}%'])
    for model in env['demand.forecast.model'].with_context(active_test=False).search(
            [('algorithm', 'in', list(OLD_GUIDES))]):
        guide = GUIDES[model.algorithm]
        for name, checksum in OLD_GUIDES[model.algorithm].items():
            if hashlib.md5((model[name] or '').encode()).hexdigest() == checksum:  # noqa: S324
                model[name] = guide[name] + ('\n\n' + METRICS_GUIDE if name == 'reading_guide' else '')
