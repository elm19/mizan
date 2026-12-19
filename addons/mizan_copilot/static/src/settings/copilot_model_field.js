import { onWillStart, proxy } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { SelectionField, selectionField } from "@web/views/fields/selection/selection_field";

/**
 * The local model of the copilot (plan CP-02/ODO-08, decision 3): a text, chosen in the list of the models that
 * Ollama holds. The service gives the list, through Odoo; the page does not wait for it, and the field says under
 * the list why it is incomplete.
 */
export class CopilotModelField extends SelectionField {
    static template = "mizan_copilot.CopilotModelField";

    setup() {
        super.setup();
        this.type = "selection"; // a char for the server: the value is the one chosen, as for a selection
        this.orm = useService("orm");
        this.list = proxy({ models: [], notice: "Lecture des modèles installés…" });
        onWillStart(() => {
            this.load();
        });
    }

    get options() {
        return this.list.models;
    }

    async load() {
        let found;
        try {
            found = await this.orm.silent.call("res.config.settings", "mizan_copilot_models", []);
        } catch {
            // the page stays usable: the value saved is shown, and kept
            found = { models: [], notice: "Modèles installés inconnus. Erreur d'Odoo." };
        }
        Object.assign(this.list, found);
    }
}

registry.category("fields").add("mizan_copilot_model", {
    ...selectionField,
    component: CopilotModelField,
    supportedTypes: ["char"],
    isEmpty: (record, fieldName) => !record.data[fieldName],
});
