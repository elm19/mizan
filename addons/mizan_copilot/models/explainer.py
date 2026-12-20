"""The models that the copilot can explain, and what Odoo knows of them.

The demand forecasts and the replenishment agents come from ``stock_demand_forecast``, on which this add-on does
not depend: without it, there is nothing to explain and the panel shows no list. Everything is read with the
rights of the user. The facts are those stored by the trainings: the service writes the explanation from them, and
computes nothing.
"""

from odoo import api, fields, models
from odoo.exceptions import ValidationError

MAX_PERIODS = 12  # past and future periods given to the model, and shown on the chart
MAX_DECISIONS = 5
MAX_FACTS = 15_000  # characters, under the limit of the service

FORECASTS = "Prévision de la demande"
AGENTS = "Agents d'approvisionnement"
KINDS = ("forecast_model", "forecast", "algorithm", "agent")

# What an agent is, in plain words: ``stock_demand_forecast/rl/environment.py`` and ``rl/training.py``.
AGENT_GUIDE = (
    "What it is: a neural network trained by deep reinforcement learning. Every day it decides how many units of one "
    "product to order, possibly none.\n"
    "What it observes: the stock, the orders expected within 3, 7, 14 and 21 days and those that are late, the days "
    "of demand covered, the sales of the last 7 and 28 days and how much they vary, the forecast of the demand, the "
    "average delay of the vendor and its deviation, the weekday and the season.\n"
    "How it learns: it plays thousands of days in a simulator of this product, made from its real sales and the real "
    "delays of its vendor. Each day costs the storage of what is left, a penalty for each missing unit and the cost "
    "of an order. It is rewarded for the lowest total cost over time, not for the accuracy of a forecast.\n"
    "PPO improves its way of deciding directly, from many simulations played side by side. DQN learns what each "
    "possible order is worth, from a memory of past decisions.\n"
    "Compared with: the usual Min-Max (from the formula) and the tuned Min-Max (the best fixed levels in the same "
    "simulator). Costs are per day: lower is better.\n"
    "Safety net: if it would order nothing even with an empty stock, it is judged unreliable for that situation and "
    "the tuned Min-Max decides instead."
)


def _percent(value):
    return f"{100 * value:.0f}%"


class MizanCopilotExplainer(models.AbstractModel):
    _name = "mizan.copilot.explainer"
    _description = "Modèles que le copilote Mizan peut expliquer"

    def _readable(self, model):
        """The model ``model`` of Odoo, or None if it is not installed or the user cannot read it."""
        return self.env[model] if model in self.env and self.env[model].has_access("read") else None

    @api.model
    def _choices(self):
        """What the panel lists: each model or algorithm, and the products it was trained on.

        Returns:
            ``[{"key", "group", "label", "kind", "id", "target_kind", "targets": [{"id", "label"}]}]``: ``kind``
            and ``id`` name the model in general; ``target_kind`` and the ``id`` of a target, what was trained
            for a product.
        """
        choices = []
        forecasts = self._readable("demand.forecast")
        if forecasts is not None:
            grains = dict(forecasts._fields["grain"]._description_selection(self.env))
            trained = forecasts.search([("state", "!=", "draft")]).grouped("model_id")
            for model in self.env["demand.forecast.model"].search([]):
                found = trained.get(model, forecasts).sorted(lambda f: (f.product_id.display_name, f.grain))
                choices.append(
                    {
                        "key": f"forecast_model:{model.id}",
                        "group": FORECASTS,
                        "label": model.name,
                        "kind": "forecast_model",
                        "id": model.id,
                        "target_kind": "forecast",
                        "targets": [
                            {"id": f.id, "label": f"{f.product_id.display_name} · {grains[f.grain]}"}
                            for f in found
                        ],
                    }
                )
        agents = self._readable("replenishment.agent")
        if agents is not None:
            trained = agents.search([("state", "=", "trained")]).grouped("algorithm")
            for algorithm, label in agents._fields["algorithm"]._description_selection(self.env):
                if algorithm not in trained:
                    continue
                choices.append(
                    {
                        "key": f"algorithm:{algorithm}",
                        "group": AGENTS,
                        "label": label,
                        "kind": "algorithm",
                        "id": algorithm,
                        "target_kind": "agent",
                        "targets": [
                            {"id": a.id, "label": f"{a.product_id.display_name} · {a.trained_on:%Y-%m-%d %H:%M}"}
                            for a in trained[algorithm].sorted(lambda a: (a.product_id.display_name, a.id))
                        ],
                    }
                )
        return choices

    @api.model
    def _facts(self, kind, key):
        """What Odoo knows of a model: ``{"subject", "facts", "chart"}``, the chart in data for Chart.js or None.

        Raises:
            ValidationError: if the choice is malformed or no longer exists.
            AccessError: if the user cannot read it.
        """
        names = {
            "forecast_model": "demand.forecast.model",
            "forecast": "demand.forecast",
            "agent": "replenishment.agent",
        }
        if kind not in KINDS:
            raise ValidationError("Modèle à expliquer invalide.")
        if kind == "algorithm":
            agents = self._readable("replenishment.agent")
            labels = {}
            if agents is not None:
                labels = dict(agents._fields["algorithm"]._description_selection(self.env))
            if key not in labels:
                raise ValidationError("Modèle à expliquer invalide.")
            subject, facts, chart = labels[key], self._algorithm_facts(agents, key), None
        else:
            if type(key) is not int or names[kind] not in self.env:
                raise ValidationError("Modèle à expliquer invalide.")
            record = self.env[names[kind]].browse(key).exists()
            if not record:
                raise ValidationError("Ce modèle n'existe plus : recharger la page.")
            record.check_access("read")
            subject, facts, chart = getattr(self, f"_{kind}_facts")(record)
        facts = f"Today: {fields.Date.context_today(self)}\n\n{facts}"
        return {"subject": subject[:300], "facts": facts[:MAX_FACTS], "chart": chart}

    # --- Demand forecasts --------------------------------------------------------------------------------

    def _guide(self, model):
        """The texts of ``model``, written for this by ``stock_demand_forecast``."""
        parts = [
            ("Description", model.description),
            ("How it works", model.how_it_works),
            ("When to use it", model.when_to_use),
            ("Limitations", model.limitations),
        ]
        return "\n".join(f"{title}: {text}" for title, text in parts if text)

    def _quality(self, forecast):
        """The result of the training of ``forecast``, in one line."""
        state = dict(forecast._fields["state"]._description_selection(self.env))[forecast.state]
        if not forecast.validation_count:
            return f"result {state}, not tested on hidden sales"
        return (
            f"result {state}, accuracy {_percent(forecast.accuracy)}, error {_percent(abs(forecast.gain))} "
            f"{'smaller' if forecast.gain >= 0 else 'bigger'} than the plain average, "
            f"{_percent(abs(forecast.bias))} too {'much' if forecast.bias >= 0 else 'little'} expected in total"
        )

    def _forecast_model_facts(self, model):
        """A forecasting model in general: what it is, and its result on each product."""
        forecasts = self.env["demand.forecast"].search([("model_id", "=", model.id), ("state", "!=", "draft")])
        lines = [
            f"- {forecast.product_id.display_name} ({forecast.grain}): {self._quality(forecast)}"
            for forecast in forecasts
        ]
        facts = [
            f"Forecasting model: {model.name}. It predicts the sales of a product.",
            self._guide(model),
            "Result for each product it was trained on:" if lines else "Not trained on any product.",
            *lines,
        ]
        return model.name, "\n".join(facts), None

    def _forecast_facts(self, forecast):
        """A forecast of one product: the explanation stored by its training, its periods, and the other models."""
        unit = forecast.uom_id.name or ""
        lines = forecast.line_ids.sorted("date")
        future = lines.filtered(lambda line: line.period_type == "forecast")[:MAX_PERIODS]
        past = lines.filtered(lambda line: line.period_type != "forecast")[-MAX_PERIODS:]
        others = self.env["demand.forecast"].search(
            [
                ("product_id", "=", forecast.product_id.id),
                ("warehouse_id", "=", forecast.warehouse_id.id),
                ("id", "!=", forecast.id),
                ("state", "!=", "draft"),
            ]
        )
        facts = [
            forecast.explanation or "No explanation was stored by the training.",
            f"\nTrained on {forecast.trained_on}, one prediction per {forecast.grain}. "
            f"Mean error {forecast.mae:.2f} {unit} per period. {self._quality(forecast)}.",
            f"\nAbout the model:\n{self._guide(forecast.model_id)}",
            f"\nLatest periods, expected against sold ({unit}):",
            *(
                f"- {line.date}: expected {line.forecast_qty:.1f}, sold {line.actual_qty:.1f}"
                f"{' (hidden from the model)' if line.period_type == 'validation' else ''}"
                for line in past
            ),
            f"\nPredictions ({unit}), with the range where the sales should be 8 times out of 10:",
            *(
                f"- {line.date}: {line.forecast_qty:.1f} ({line.lower_qty:.1f} to {line.upper_qty:.1f})"
                for line in future
            ),
        ]
        if others:
            facts.append("\nOther models trained on the same product:")
            facts += [f"- {other.model_id.name} ({other.grain}): {self._quality(other)}" for other in others]
        shown = past + future
        chart = {
            "type": "line",
            "data": {
                "labels": [line.date.isoformat() for line in shown],
                "datasets": [
                    {"label": "Vendu", "data": [line.actual_qty for line in past] + [None] * len(future)},
                    {"label": "Prévu par le modèle", "data": [line.forecast_qty for line in shown]},
                ],
            },
        }
        subject = f"{forecast.model_id.name} · {forecast.product_id.display_name}"
        return subject, "\n".join(facts), chart if shown else None

    # --- Replenishment agents ----------------------------------------------------------------------------

    def _verdict(self, agent):
        return dict(agent._fields["verdict"]._description_selection(self.env)).get(agent.verdict, "no verdict")

    def _algorithm_facts(self, agents, algorithm):
        """An algorithm in general: what an agent is, and the result of each agent trained with it."""
        trained = agents.search([("algorithm", "=", algorithm), ("state", "=", "trained")])
        lines = [
            f"- {agent.product_id.display_name}: {agent.cost:.2f} {agent.currency_id.name}, usual Min-Max "
            f"{agent.formula_cost:.2f}, tuned Min-Max {agent.tuned_cost:.2f}. {self._verdict(agent)}."
            for agent in trained
        ]
        return "\n".join(
            [
                f"Replenishment agents trained with {algorithm.upper()}.",
                AGENT_GUIDE,
                "Result of each agent, cost per day on sales it did not learn from:",
                *lines,
            ]
        )

    def _agent_facts(self, agent):
        """An agent of one product: its result, its situation today, and its latest decisions."""
        algorithm, currency, unit = agent.algorithm.upper(), agent.currency_id.name, agent.uom_id.name
        policies = [
            ("agent", f"this agent ({algorithm})"),
            ("tuned", "tuned Min-Max"),
            ("formula", "usual Min-Max"),
            ("q_learning", "Min-Max learnt by Q-learning"),
        ]
        facts = [
            f"Replenishment agent {algorithm} for {agent.product_id.display_name}.",
            AGENT_GUIDE,
            f"\nTrained on {agent.trained_on}, on {agent.total_steps} simulated days. Verdict on sales it did not "
            f"learn from: {self._verdict(agent)}.",
            f"Costs per day, in {currency}:",
        ]
        for name, label in policies:
            if result := (agent.results or {}).get(name):
                levels = result.get("levels")
                facts.append(
                    f"- {label}: total {result['cost']:.2f} = storage {result['holding']:.2f} + missing units "
                    f"{result['stockout']:.2f} + orders {result['ordering']:.2f}; {_percent(result['served'])} of the "
                    f"demand served, {result['stock']:.0f} {unit} in stock on average, {result['orders']:.1f} orders "
                    f"over {result['days']} days" + (f", Min {levels[0]:g} and Max {levels[1]:g}" if levels else "")
                )
        if agent.decision_text:
            facts.append(f"\nLatest situation seen: {agent.decision_text}")
            facts.append(
                "The number of days given with the expected demand is how long this stock would last, not the "
                "delay of the vendor."
            )
            facts.append(f"Order it would place then: {agent.decision_qty:g} {unit}.")
            if agent.decision_unreliable:
                facts.append("This decision was judged unreliable: the tuned Min-Max decides instead.")
        decisions = self._readable("replenishment.decision")
        if decisions is not None and (found := decisions.search([("agent_id", "=", agent.id)], limit=MAX_DECISIONS)):
            facts.append("\nLatest real decisions:")
            facts += [
                f"- {decision.date}: {decision.state}, decided by {decision.source or 'nobody'}, "
                f"{decision.quantity:g} {unit} {'ordered' if decision.state in ('ordered', 'nothing') else 'proposed, not ordered'} (agent: {decision.agent_qty:g}), {decision.stock:g} in stock, "
                f"{decision.on_order:g} on order, {decision.expected_demand:.1f} expected a day, vendor delay "
                f"{decision.lead_days:.1f} days. {decision.message or ''}"
                for decision in found
            ]
        costs = [agent.cost, agent.tuned_cost, agent.formula_cost]
        chart = {
            "type": "bar",
            "data": {
                "labels": [algorithm, "Min-Max réglé", "Min-Max habituel"],
                "datasets": [{"label": f"Coût par jour ({currency})", "data": costs}],
            },
        }
        return f"{algorithm} · {agent.product_id.display_name}", "\n".join(facts), chart
