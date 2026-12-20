import { Component, markRaw, onWillStart, proxy, t, useProps } from "@odoo/owl";
import { RecordSelector } from "@web/core/record_selectors/record_selector";
import { registry } from "@web/core/registry";
import { KeepLast } from "@web/core/utils/concurrency";
import { useOwnedDialogs } from "@web/core/utils/hooks";
import { ControlPanel } from "@web/search/control_panel/control_panel";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { CopilotAnswer } from "./copilot_answer";
import { CopilotExplanation } from "./copilot_explanation";
import { CopilotRecord } from "./copilot_record";
import { callCopilot } from "./copilot_rpc";
import { FeedbackDialog } from "./feedback_dialog";

/** The questions offered for a model, by what was chosen. */
const MODEL_QUESTIONS = {
    forecast_model: ["Comment fonctionne ce modèle ?", "Sur quels produits est-il fiable ?"],
    forecast: [
        "Comment expliquer les prédictions de ce modèle ?",
        "Peut-on faire confiance à ses prédictions ?",
        "Un autre modèle serait-il meilleur pour ce produit ?",
    ],
    algorithm: ["Comment ces agents décident-ils ?", "Font-ils mieux que le Min-Max ?"],
    agent: ["Comment expliquer les décisions de cet agent ?", "Fait-il mieux que le Min-Max ?"],
};

/**
 * The panel of the copilot (ODO-05, decision 3): opened by the menu as a client action, or placed in a form by
 * `mizan_smart_buyer`, which gives the product, the vendor and the proposal as props. An action gives them in
 * its context, under the same names. The answers live in the page only: the registry of the service keeps them.
 *
 * A free question goes with the last one understood in this panel, so that « Et en novembre ? » is answered in
 * full (plan CP-01, decision 12): its text only, never its answer. It is forgotten with the panel, when the page
 * is loaded again or another proposal shown. A record of Odoo, « commande P00012 » (plan CP-08), is no question
 * understood: the next one still follows the last question.
 *
 * A question is about the data of the company or, once a model is chosen, about this model: a forecasting model or
 * a replenishment agent, in general or for one product. Odoo then gives what it knows of it to the service.
 */
export class CopilotPanel extends Component {
    static template = "mizan_copilot.CopilotPanel";
    static components = { ControlPanel, CopilotAnswer, CopilotExplanation, CopilotRecord, RecordSelector };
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
            models: [], // what can be explained, none without the add-on of the forecasts
            modelKey: "",
            targetId: 0, // 0: the model in general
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
            this.loadModels();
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

    async loadModels() {
        const { data } = await callCopilot("explain_choices");
        this.state.models = data || [];
    }

    /** The models by group, as the list shows them. */
    get modelGroups() {
        const groups = {};
        for (const model of this.state.models) {
            (groups[model.group] ??= []).push(model);
        }
        return Object.entries(groups).map(([label, models]) => ({ label, models }));
    }

    /** The model chosen, or undefined: the questions are then about the data. */
    get model() {
        return this.state.models.find((model) => model.key === this.state.modelKey);
    }

    /** What the question is about, for Odoo: the model in general, or what it learnt of a product. */
    get subject() {
        const { model } = this;
        if (!model) {
            return null;
        }
        return this.state.targetId
            ? { kind: model.target_kind, key: this.state.targetId }
            : { kind: model.kind, key: model.id };
    }

    get modelQuestions() {
        return this.subject ? MODEL_QUESTIONS[this.subject.kind] : [];
    }

    get placeholder() {
        return this.model
            ? "Poser une question sur ce modèle : pourquoi prévoit-il une hausse ?"
            : "Poser une question sur les achats, les ventes ou le stock, ou demander une fiche : commande P00012";
    }

    /** The first product is chosen with the model: its predictions are what one wants explained first. */
    updateModel(key) {
        this.state.modelKey = key;
        this.state.targetId = this.model?.targets[0]?.id || 0;
    }

    updateTarget(id) {
        this.state.targetId = Number(id);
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
            if (this.subject) {
                this.explain(question);
                return;
            }
            this.ask(question, { question, question_precedente: this.previousQuestion });
        }
    }

    askPreset(preset) {
        this.ask(preset.question, { preset_id: preset.preset_id }, true);
    }

    /** Ask about the model chosen; it is no question understood, for the next one about the data. */
    explain(question) {
        return this.send("explain", question, { question, ...this.subject }, { explained: true });
    }

    async ask(question, params, preset = false) {
        const body = { ...params, ...this.context, proposal_id: this.proposalId };
        const result = await this.send("ask", question, body, { preset });
        const { question_comprise, avertissement } = result?.data || {};
        if (!preset && question_comprise && !avertissement) {
            // not understood, « Et en novembre ? » alone would lose the subject of the next question
            this.previousQuestion = question_comprise;
        }
    }

    /**
     * Add the card of a question, the most recent first, then fill it with the answer or its error. The same
     * question already pending is not asked again: a double click writes one line in the registry.
     */
    async send(route, question, body, { preset = false, explained = false }) {
        const key = JSON.stringify([route, body]);
        if (this.state.entries.some((entry) => entry.pending && entry.key === key)) {
            return;
        }
        const id = this.nextId++;
        const card = { id, key, question, preset, explained, pending: true, answer: null, error: "" };
        this.state.entries.unshift(card);
        const entry = this.state.entries.find((entry) => entry.id === id);
        let result = { error: "Erreur d'Odoo." };
        try {
            result = await callCopilot(route, body);
        } finally {
            // raw: up to 1 000 rows that never change, nothing to observe in them
            const answer = result.data ? markRaw(result.data) : null;
            Object.assign(entry, { pending: false, answer, error: result.error || "" });
        }
        this.loadHealth();
        return result;
    }

    /** The report bears on the question answered: the one understood, or the question pré-remplie. */
    report(entry) {
        const { answer_id, question_comprise } = entry.answer;
        this.addDialog(FeedbackDialog, { answerId: answer_id, question: question_comprise || entry.question });
    }
}

registry.category("actions").add("mizan_copilot.panel", CopilotPanel);
