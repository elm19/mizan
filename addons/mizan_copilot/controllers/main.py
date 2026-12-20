"""The JSON-RPC routes of the panel (plan ODO-05, decision 4): no logic, the client model does everything.

A ``jsonrpc`` route of Odoo 20 gets no context by itself: each route takes the one of the web client, as those
of ``lunch`` and of ``mail`` do, and keeps its active companies only, which ``env.companies`` checks. The
login and the companies sent to the service are read by the model: a route has no parameter for them.
"""

from odoo.http import Controller, request, route


def _client(context):
    """The client model, under the active companies of the web client."""
    active = (context or {}).get("allowed_company_ids", [])
    return request.env["mizan.copilot.client"].with_context(allowed_company_ids=active)


class MizanCopilot(Controller):
    @route("/mizan_copilot/health", type="jsonrpc", auth="user")
    def health(self, context=None):
        return _client(context).health()

    @route("/mizan_copilot/context_questions", type="jsonrpc", auth="user")
    def context_questions(self, product_id=None, supplier_id=None, context=None):
        return _client(context).context_questions(product_id, supplier_id)

    @route("/mizan_copilot/ask", type="jsonrpc", auth="user")
    def ask(
        self,
        question=None,
        preset_id=None,
        product_id=None,
        supplier_id=None,
        proposal_id=None,
        question_precedente=None,
        context=None,
    ):
        return _client(context).ask(
            question, preset_id, product_id, supplier_id, proposal_id, question_precedente
        )

    @route("/mizan_copilot/explain_choices", type="jsonrpc", auth="user")
    def explain_choices(self, context=None):
        return _client(context).explain_choices()

    @route("/mizan_copilot/explain", type="jsonrpc", auth="user")
    def explain(self, question, kind, key, context=None):
        return _client(context).explain(question, kind, key)

    @route("/mizan_copilot/feedback", type="jsonrpc", auth="user")
    def feedback(self, answer_id, verdict, corrected_sql=None, comment=None, context=None):
        return _client(context).feedback(answer_id, verdict, corrected_sql, comment)
