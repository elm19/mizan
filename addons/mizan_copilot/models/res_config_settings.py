"""The settings of the copilot service (plan ODO-05, decision 5, ODO-08), and the choice of its engine and of
its local model (plan CP-02/ODO-08): the service checks the choice, its reason is shown as it is."""

from urllib.parse import urlsplit

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .copilot_client import DEFAULT_TIMEOUT
from .engines import DEFAULT_ENGINE, ENGINES, REFERENCE_MODEL


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    mizan_copilot_service_url = fields.Char("URL du copilote", config_parameter="mizan_copilot.service_url")
    mizan_copilot_token = fields.Char("Jeton du copilote", config_parameter="mizan_copilot.token")
    mizan_copilot_timeout = fields.Integer(
        "Délai du copilote (secondes)", config_parameter="mizan_copilot.timeout", default=DEFAULT_TIMEOUT
    )
    mizan_copilot_engine = fields.Selection(
        ENGINES, "Moteur du copilote", config_parameter="mizan_copilot.engine", default=DEFAULT_ENGINE
    )
    # a text, its list read by the page: Odoo would keep the options of a selection with the view, on the disk
    mizan_copilot_local_model = fields.Char(
        "Modèle local", config_parameter="mizan_copilot.local_model", default=REFERENCE_MODEL
    )

    @api.constrains("mizan_copilot_service_url")
    def _check_mizan_copilot_service_url(self):
        for settings in self:
            if not settings.mizan_copilot_service_url:
                continue
            try:
                url = urlsplit(settings.mizan_copilot_service_url.strip())
                valid = url.scheme in ("http", "https") and bool(url.hostname)
            except ValueError:  # an unfinished IPv6 address
                valid = False
            if not valid:
                raise ValidationError("L'URL du copilote doit commencer par http:// ou https://.")

    @api.constrains("mizan_copilot_timeout")
    def _check_mizan_copilot_timeout(self):
        if any(settings.mizan_copilot_timeout < 1 for settings in self):
            raise ValidationError("Le délai du copilote est d'une seconde au moins.")

    def set_values(self):
        """Write the parameters, the final slash of the URL removed (Odoo strips the spaces).

        An engine or a local model that changes is checked by the service, at the URL just written (decision
        10). Out of reach, it blocks nothing: a wrong URL could not be corrected otherwise.

        Raises:
            ValidationError: with the reason of the service, if it refuses the choice; nothing is written.
        """
        self.mizan_copilot_service_url = (self.mizan_copilot_service_url or "").strip().rstrip("/")
        client = self.env["mizan.copilot.client"]
        before = client._choice()
        result = super().set_values()
        if client._choice() != before:
            refused = client._engines().get("data", {}).get("refus")
            if refused:
                raise ValidationError(refused)
        return result

    @api.model
    def mizan_copilot_models(self):
        """The local models to choose from (decision 3), for the field of the page.

        Returns:
            ``{"models": [[name, label], ...], "notice": text}``: the reference model, the one saved, then
            those of Ollama. ``notice`` says why the last ones are unknown, else it is empty.
        """
        self.check_access("read")  # the administrators; a method called by the page checks it itself
        client = self.env["mizan.copilot.client"]
        answer = client._engines()
        found = answer.get("data", {})
        installed = [model["nom"] for model in found.get("modeles_installes", [])]
        notice = (
            f"Modèles installés inconnus. {answer['error']}" if "error" in answer else found["raison"] or ""
        )

        def label(name):
            evaluated = " (évalué, recommandé)" if name == REFERENCE_MODEL else ""
            missing = " (absent d'Ollama)" if not notice and name not in installed else ""
            return f"{name}{evaluated}{missing}"

        names = dict.fromkeys([REFERENCE_MODEL, client._choice()[1], *installed])
        return {"models": [[name, label(name)] for name in names], "notice": notice}

    def action_mizan_copilot_check(self):
        """« Vérifier le copilote » (decision 11): the state of the service, the choice saved, whether the
        service accepts it, and the models installed, in a notification that stays."""
        self.check_access("read")
        client = self.env["mizan.copilot.client"]
        health = client._health()
        if "error" in health:
            return self._mizan_copilot_notification("Copilote indisponible", "danger", [health["error"]])
        state = "prêt"
        if health["data"]["status"] != "ok":
            state = "dégradé : sa base ou son registre est injoignable"
        chosen, answer = client._chosen(), client._engines()
        found = answer.get("data") or {"modeles_installes": [], "raison": answer["error"], "refus": None}
        unknown = found["raison"] and ("error" in answer or not chosen["api"])  # the API needs no Ollama
        available = "Choix accepté par le service."
        if found["refus"]:
            available = f"Choix refusé. {found['refus']}"
        elif unknown:
            available = f"Choix non vérifié. {found['raison']}"
        installed = ", ".join(model["nom"] for model in found["modeles_installes"])
        return self._mizan_copilot_notification(
            f"Copilote {state}",
            "success" if state == "prêt" and not found["refus"] and not unknown else "warning",
            [
                f"Moteur : {chosen['label']}",
                f"Modèle : {chosen['model']}",
                available,
                f"Modèles installés : {installed or ('inconnus' if found['raison'] else 'aucun')}",
            ],
        )

    def _mizan_copilot_notification(self, title, kind, lines):
        """The notification of ``lines``, one under the other: Odoo cuts a message at two lines by default."""
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": title,
                "message": "\n".join(lines),
                "type": kind,
                "sticky": True,
                "className": "o_line_clamp_10 text-prewrap",
            },
        }
