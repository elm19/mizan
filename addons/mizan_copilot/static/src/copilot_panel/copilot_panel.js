import { Component, markRaw, onWillStart, proxy, t, useProps } from "@odoo/owl";
import { RecordSelector } from "@web/core/record_selectors/record_selector";
import { registry } from "@web/core/registry";
import { KeepLast } from "@web/core/utils/concurrency";
import { useOwnedDialogs } from "@web/core/utils/hooks";
import { ControlPanel } from "@web/search/control_panel/control_panel";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { CopilotAnswer } from "./copilot_answer";
import { CopilotRecord } from "./copilot_record";
import { callCopilot } from "./copilot_rpc";
import { FeedbackDialog } from "./feedback_dialog";

/**
 * The panel of the copilot (ODO-05, decision 3): opened by the menu as a client action, or placed in a form by
 * `mizan_smart_buyer`, which gives the product, the vendor and the proposal as props. An action gives them in
 * its context, under the same names. The answers live in the page only: the registry of the service keeps them.
 *
 * A free question goes with the last one understood in this panel, so that « Et en novembre ? » is answered in
 * full (plan CP-01, decision 12): its text only, never its answer. It is forgotten with the panel, when the page
 * is loaded again or another proposal shown. A record of Odoo, « commande P00012 » (plan CP-08), is no question
 * understood: the next one still follows the last question.
 */
export class CopilotPanel extends Component {
    static template = "mizan_copilot.CopilotPanel";
    static components = { ControlPanel, CopilotAnswer, CopilotRecord, RecordSelector };
    props = useProps({
        ...standardActionServiceProps,
        action: t.object().optional(), // none in a form
        productId: t.number().optional(),
        supplierId: t.number().optional(),
        proposalId: t.number().optional(),
    });

    setup() {
        const context = this.props.action?.context || {};
        this.proposalId = this.props.proposalId || context.proposalId || null;
        this.previousQuestion = null; // a service of before the follow-ups understands none: never sent to it
        this.state = proxy({
            health: null,
            healthError: "",
            productId: this.props.productId || context.productId || false,
            supplierId: this.props.supplierId || context.supplierId || false,
            presets: [],
            presetsError: "",
            question: "",
            entries: [],
        });
        // as the vendor of a purchase order: Odoo raises supplier_rank with a bill, so it sorts and never filters
        this.supplierContext = { res_partner_search_mode: "supplier" };
        this.addDialog = useOwnedDialogs();
        this.keepLastPresets = new KeepLast();
        this.nextId = 1;
        // not awaited: the panel opens at once, even when the service does not answer (PERF-03)
        onWillStart(() => {
            this.loadHealth();
            this.loadPresets();
        });
    }

    get pending() {
        return this.state.entries.some((entry) => entry.pending);
    }

    get canAsk() {
        return !this.pending && this.state.question.trim().length > 0;
    }

    get context() {
        return {
            product_id: this.state.productId || null,
            supplier_id: this.state.supplierId || null,
        };
    }

    /**
     * The state of the service and what answers, as the header says them. Read again when the buyer enters the
     * field of the question, then after each answer: the administrator may have chosen the engine by API since
     * the panel opened, and the buyer sees it before asking (plan CP-02/ODO-08, decision 9).
     */
    async loadHealth() {
        const { data, error } = await callCopilot("health");
        if (data && data.status !== "ok") {
            // it answers, but has no base to read or no registry to write its answers
            const reason = data.database_reachable ? "registre des réponses" : "base d'Odoo";
            Object.assign(this.state, { health: null, healthError: `${reason} injoignable par le copilote.` });
        } else {
            Object.assign(this.state, { health: data || null, healthError: error || "" });
        }
    }

    async loadPresets() {
        Object.assign(this.state, { presets: [], presetsError: "" });
        const { data, error } = await this.keepLastPresets.add(
            this.state.productId || this.state.supplierId
                ? callCopilot("context_questions", this.context)
                : Promise.resolve({ data: [] })
        );
        Object.assign(this.state, { presets: data || [], presetsError: error || "" });
    }

    updateProduct(productId) {
        this.state.productId = productId;
        this.loadPresets();
    }

    updateSupplier(supplierId) {
        this.state.supplierId = supplierId;
        this.loadPresets();
    }

    onKeydown(ev) {
        if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) {
            ev.preventDefault();
            this.askQuestion();
        }
    }

    /** The text stays in its field: to ask again after « occupé », or to reword it. */
    askQuestion() {
        if (this.canAsk) {
            const question = this.state.question.trim();
            this.ask(question, { question, question_precedente: this.previousQuestion });
        }
    }

    askPreset(preset) {
        this.ask(preset.question, { preset_id: preset.preset_id }, true);
    }

    /**
     * Add the card of a question, the most recent first, then fill it with the answer or its error. The same
     * question already pending is not asked again: a double click writes one line in the registry.
     */
    async ask(question, params, preset = false) {
        const body = { ...params, ...this.context, proposal_id: this.proposalId };
        const key = JSON.stringify(body);
        if (this.state.entries.some((entry) => entry.pending && entry.key === key)) {
            return;
        }
        const id = this.nextId++;
        this.state.entries.unshift({ id, key, question, preset, pending: true, answer: null, error: "" });
        const entry = this.state.entries.find((entry) => entry.id === id);
        let result = { error: "Erreur d'Odoo." };
        try {
            result = await callCopilot("ask", body);
        } finally {
            // raw: up to 1 000 rows that never change, nothing to observe in them
            const answer = result.data ? markRaw(result.data) : null;
            Object.assign(entry, { pending: false, answer, error: result.error || "" });
        }
        const { question_comprise, avertissement } = result.data || {};
        if (!preset && question_comprise && !avertissement) {
            // not understood, « Et en novembre ? » alone would lose the subject of the next question
            this.previousQuestion = question_comprise;
        }
        this.loadHealth();
    }

    /** The report bears on the question answered: the one understood, or the question pré-remplie. */
    report(entry) {
        const { answer_id, question_comprise } = entry.answer;
        this.addDialog(FeedbackDialog, { answerId: answer_id, question: question_comprise || entry.question });
    }
}

registry.category("actions").add("mizan_copilot.panel", CopilotPanel);
