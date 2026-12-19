"""The scope of the reading key of Mizan: two methods of nine models, by JSON-2 (plan CP-08, decision 4).

An ordinary key, of scope ``rpc``, opens every public method of every model to its holder: it can confirm a
purchase order. The key that the copilot gets for a record has the scope ``mizan.consultation``, which Odoo
accepts nowhere. This module accepts it on the addresses that read the records, and there only: what the key
cannot do does not depend on the service that holds it.
"""

from odoo import models
from odoo.http import request

READING_SCOPE = "mizan.consultation"
READ_METHODS = ("search_read", "fields_get")
# The models of decision 1, records and lines; a test of the service compares them to those it reads.
READ_MODELS = (
    "purchase.order",
    "purchase.order.line",
    "sale.order",
    "sale.order.line",
    "stock.picking",
    "stock.move",
    "product.product",
    "product.supplierinfo",
    "res.partner",
)
READ_PATHS = frozenset(f"/json/2/{model}/{method}" for model in READ_MODELS for method in READ_METHODS)


class ResUsersApikeys(models.Model):
    _inherit = "res.users.apikeys"

    def _check_credentials(self, *, scope, key):
        """The user of ``key`` for ``scope``: what Odoo says, else that of a reading key on its addresses.

        Odoo answers first, and an accepted key is never looked at again. The reading scope is tried only if
        a key of scope ``rpc`` is asked, the one of JSON-2 and of passwords, and if the address of the request
        is one of ``READ_PATHS``, letter for letter. This address is the one that Odoo routes, decoded and
        without its parameters: written in another way, it is refused, whatever it would lead to.
        """
        user_id = super()._check_credentials(scope=scope, key=key)
        if user_id or scope != "rpc" or not request or request.httprequest.path not in READ_PATHS:
            return user_id
        return super()._check_credentials(scope=READING_SCOPE, key=key)
