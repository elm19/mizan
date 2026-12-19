import { Component, t, useProps } from "@odoo/owl";
import { formatCurrency } from "@web/core/currency";
import { deserializeDate, deserializeDateTime } from "@web/core/l10n/dates";
import { useService } from "@web/core/utils/hooks";
import { formatFloat } from "@web/core/utils/numbers";
import { formatDate, formatDateTime } from "@web/views/fields/formatters";
import { formatDuration } from "./copilot_format";

const NUMBERS = ["float", "integer", "monetary"];

/**
 * The card of records of Odoo, read by JSON-2 with the rights of the user (plan CP-08, decision 8): their fields
 * in two columns, their lines, the call executed, and a button to open each in Odoo; or what Odoo refused.
 */
export class CopilotRecord extends Component {
    static template = "mizan_copilot.CopilotRecord";
    props = useProps({ entry: t.object(), report: t.function() });

    setup() {
        this.action = useService("action");
    }

    /** As under an answer (plan ERG-01, decision 5): the engine and the duration, no model. */
    get details() {
        const { latency_s, engine } = this.props.entry.answer;
        return `${engine} · ${formatDuration(latency_s)}`;
    }

    /** Odoo checks the rights again: this opens the form that its own menus would open. */
    open(fiche) {
        return this.action.doAction({
            type: "ir.actions.act_window",
            res_model: fiche.modele,
            res_id: fiche.id,
            views: [[false, "form"]],
            target: "current",
        });
    }

    isNumeric(cell) {
        return NUMBERS.includes(cell.type);
    }

    /** A value as Odoo writes it, in the time zone and the language of the user, with its currency. */
    format({ type, valeur, devise }) {
        if (valeur === null) {
            return "";
        }
        if (type === "datetime") {
            return formatDateTime(deserializeDateTime(valeur));
        }
        if (type === "date") {
            return formatDate(deserializeDate(valeur));
        }
        if (type === "monetary") {
            return formatCurrency(valeur, devise, {});
        }
        if (this.isNumeric({ type })) {
            // a unit price may have more decimals than its currency
            return devise
                ? formatCurrency(valeur, devise, { digits: [false, 6], minDigits: 2 })
                : formatFloat(valeur, { digits: [false, 6], trailingZeros: false });
        }
        return String(valeur);
    }
}
