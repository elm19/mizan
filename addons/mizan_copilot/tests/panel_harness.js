/**
 * The logic of the panel, run by Node without a browser nor Odoo (plan CP-01, lot 2, decisions 12 and 14).
 *
 * Usage: node panel_harness.js <folder of copilot_panel>. The image of the CI has Node and no browser: each
 * file is read as it is, its imports are replaced by the stubs below, and its component is driven by its
 * methods, never by its template. It prints {"<scenario>": null or the error} on one line of JSON.
 */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const FOLDER = process.argv[2];
const PREVIOUS = "Quel montant avons-nous livré en mars 2026 ?";
const UNDERSTOOD = "Quel montant avons-nous livré en novembre 2026 ?";
const VALUE = "valeur-de-l-erp-7c2f"; // a row of an answer, which no request may hold

/** The models that Odoo can explain: one trained for two products, one for none. */
const MODELS = [
    {
        key: "forecast_model:1", group: "Prévision", label: "Régression", kind: "forecast_model", id: 1,
        target_kind: "forecast", targets: [{ id: 7, label: "Vis" }, { id: 8, label: "Lampe" }],
    },
    { key: "algorithm:ppo", group: "Agents", label: "PPO", kind: "algorithm", id: "ppo", target_kind: "agent", targets: [] },
];

class Component {}

/** The class `name` of `file`, its imports read from `stubs`. */
function load(file, name, stubs) {
    const source = fs.readFileSync(path.join(FOLDER, file), "utf-8");
    const body = source.replace(/^import [^;]*;$/gm, "").replace(/^export /gm, "");
    return new Function(...Object.keys(stubs), `"use strict";\n${body}\nreturn ${name};`)(
        ...Object.values(stubs)
    );
}

/** Any call or property of a validator of props gives a validator. */
const type = new Proxy(() => type, { get: () => type });

/** A panel just opened, its requests kept in `sent` and answered by `reply(body)`, its state by `health()`. */
function open(reply, props = {}, health = () => ({ status: "ok" })) {
    const sent = [];
    const dialogs = [];
    const stubs = {
        Component,
        markRaw: (value) => value,
        onWillStart: (call) => call(),
        proxy: (value) => value,
        t: type,
        useProps: () => props,
        RecordSelector: null,
        ControlPanel: null,
        CopilotAnswer: null,
        CopilotExplanation: null,
        CopilotRecord: null,
        FeedbackDialog: "FeedbackDialog",
        standardActionServiceProps: {},
        KeepLast: class {
            add(promise) {
                return promise;
            }
        },
        useOwnedDialogs: () => (dialog, given) => dialogs.push([dialog, given]),
        registry: { category: () => ({ add() {} }) },
        callCopilot: async (route, body) => {
            if (!["ask", "explain"].includes(route)) {
                return { data: { health: health(), explain_choices: MODELS }[route] ?? [] };
            }
            sent.push(route === "ask" ? body : { route, ...body });
            return reply(body);
        },
    };
    const Panel = load("copilot_panel.js", "CopilotPanel", stubs);
    const panel = new Panel();
    panel.setup();
    const ask = async (text) => {
        panel.state.question = text;
        panel.askQuestion();
        await new Promise(setImmediate);
    };
    const preset = async () => {
        panel.askPreset({ preset_id: "couverture-stock", question: "Couverture du stock ?" });
        await new Promise(setImmediate);
    };
    return { panel, sent, dialogs, ask, preset };
}

/** The answer of the service to a question, understood as `understood`. */
const answered = (understood, extra = {}) => ({
    data: {
        answer_id: "a-1",
        columns: ["montant"],
        rows: [[VALUE]],
        sql: "SELECT 1",
        abstained: false,
        question_comprise: understood,
        avertissement: null,
        ...extra,
    },
});
const previous = (sent) => sent.map((body) => body.question_precedente ?? null);

/** A format of Odoo that tells what it got. */
const told = (name) => (...values) => `${name}(${values.map((value) => JSON.stringify(value)).join(",")})`;

/** The days given to `deserializeDate`: a date of the copilot is deserialized as a date, in no time zone. */
const deserialized = [];

/** The helpers of `copilot_format.js`, with the formats of Odoo told. */
function formats() {
    const stubs = {
        deserializeDate: (value) => deserialized.push(value) && value,
        formatDate: told("date"),
    };
    return load("copilot_format.js", "{ formatDay, formatDuration }", stubs);
}

/** The card of `entry`. */
function card(entry) {
    const stubs = {
        Component,
        t: type,
        useProps: () => ({ entry }),
        formatFloat: String,
        CopilotChart: null,
        ...formats(),
    };
    return new (load("copilot_answer.js", "CopilotAnswer", stubs))();
}

/** The list of the local models of the settings, Odoo answering by `reply()`; its calls kept in `asked`. */
function modelField(reply, asked = []) {
    const silent = { call: async (...sent) => asked.push(sent) && reply() };
    const stubs = {
        SelectionField: class {
            setup() {
                this.type = "char";
            }
        },
        selectionField: {},
        onWillStart: (call) => assert.equal(call(), undefined, "the page does not wait for the list"),
        proxy: (value) => value,
        registry: { category: () => ({ add() {} }) },
        useService: () => ({ silent }),
    };
    const field = new (load("../settings/copilot_model_field.js", "CopilotModelField", stubs))();
    field.setup();
    return field;
}

/** The card of the record `fiche`, its actions kept in `actions`; the formats of Odoo tell what they got. */
function recordCard(fiche, actions = [], latency_s = 0.25) {
    const answer = { answer_id: "a-2", fiches: [fiche], message: null, latency_s, engine: "json-2" };
    const stubs = {
        Component,
        t: type,
        useProps: () => ({ entry: { question: "commande P00012", answer } }),
        useService: () => ({ doAction: (action) => actions.push(action) }),
        deserializeDate: (value) => value,
        deserializeDateTime: (value) => value,
        formatCurrency: told("devise"),
        formatDate: told("date"),
        formatDateTime: told("moment"),
        formatFloat: told("nombre"),
        formatDuration: formats().formatDuration,
    };
    const card = new (load("copilot_record.js", "CopilotRecord", stubs))();
    card.setup();
    return card;
}
const FICHE = { modele: "purchase.order", id: 12, titre: "Commande d'achat P00012", champs: [], lignes: [] };

const SCENARIOS = {
    async "a record does not change the last question understood"() {
        const record = { data: { answer_id: "a-2", fiches: [FICHE], message: null, engine: "json-2" } };
        const { panel, sent, dialogs, ask } = open((body) =>
            body.question === "commande P00012" ? record : answered(body.question)
        );
        await ask(PREVIOUS);
        await ask("commande P00012");
        await ask("Et en novembre ?");
        assert.deepEqual(previous(sent), [null, PREVIOUS, PREVIOUS]);
        panel.report(panel.state.entries[1]);
        assert.deepEqual(dialogs, [["FeedbackDialog", { answerId: "a-2", question: "commande P00012" }]]);
    },

    "a record is opened in Odoo by its model and its identifier"() {
        const actions = [];
        recordCard(FICHE, actions).open(FICHE);
        assert.deepEqual(actions, [
            {
                type: "ir.actions.act_window",
                res_model: "purchase.order",
                res_id: 12,
                views: [[false, "form"]],
                target: "current",
            },
        ]);
    },

    "the values of a record go through the formats of Odoo"() {
        const card = recordCard(FICHE);
        const format = (type, valeur, devise = null) => card.format({ type, valeur, devise });
        assert.equal(format("datetime", "2026-12-01 09:00:00"), 'moment("2026-12-01 09:00:00")');
        assert.equal(format("date", "2026-12-01"), 'date("2026-12-01")');
        assert.equal(format("monetary", 1250.5, 3), "devise(1250.5,3,{})");
        // a unit price keeps the decimals that the currency has not
        assert.equal(format("float", 0.125, 3), 'devise(0.125,3,{"digits":[false,6],"minDigits":2})');
        assert.equal(format("float", 4), 'nombre(4,{"digits":[false,6],"trailingZeros":false})');
        assert.equal(format("char", "P00012"), "P00012");
        assert.equal(format("many2one", null), "");
    },

    async "the question understood goes with the next one, and nothing else of its answer"() {
        const { sent, ask } = open((body) => answered(sent.length === 1 ? body.question : UNDERSTOOD));
        await ask(`  ${PREVIOUS} `);
        await ask("Et en novembre ?");
        await ask("Et en décembre ?");
        assert.deepEqual(previous(sent), [null, PREVIOUS, UNDERSTOOD]);
        assert.deepEqual(sent[1], {
            question: "Et en novembre ?",
            question_precedente: PREVIOUS,
            product_id: null,
            supplier_id: null,
            proposal_id: null,
        });
        assert.ok(!JSON.stringify(sent).includes(VALUE) && !JSON.stringify(sent).includes("SELECT"));
    },

    async "a question pré-remplie sends no previous question and is not one"() {
        const { sent, ask, preset } = open((body) => answered(body.question ?? "Couverture du stock ?"));
        await preset();
        await ask(PREVIOUS);
        await preset();
        await ask("Et en novembre ?");
        assert.deepEqual(previous(sent), [null, null, null, PREVIOUS]);
        assert.ok(!("question_precedente" in sent[0]) && !("question_precedente" in sent[2]));
    },

    async "an abstention is a question understood, an error is not"() {
        const replies = [
            answered(PREVIOUS, { abstained: true, sql: null, rows: [] }),
            { error: "Copilote occupé : réessayer dans 30 s." },
            answered(UNDERSTOOD),
        ];
        const { sent, ask } = open(() => replies[sent.length - 1]);
        await ask(PREVIOUS);
        await ask("Et en novembre ?");
        await ask("Et en novembre ?");
        assert.deepEqual(previous(sent), [null, PREVIOUS, PREVIOUS]);
    },

    async "a failed rewriting does not make the panel forget the subject"() {
        const { sent, ask } = open((body) =>
            answered(body.question, sent.length === 2 ? { avertissement: "Réécriture : illisible." } : {})
        );
        await ask(PREVIOUS);
        await ask("Et en novembre ?");
        await ask("Et en novembre ?");
        assert.deepEqual(previous(sent), [null, PREVIOUS, PREVIOUS]);
    },

    async "a panel opened again, or on another proposal, has forgotten the question"() {
        const reply = (body) => answered(body.question);
        const first = open(reply, { proposalId: 4 });
        await first.ask(PREVIOUS);
        const second = open(reply, { proposalId: 5 });
        await second.ask("Et en novembre ?");
        assert.deepEqual(previous(second.sent), [null]);
        assert.equal(second.sent[0].proposal_id, 5);
    },

    async "a service of before the follow-ups gets no previous question"() {
        const { sent, ask } = open(() => {
            const reply = answered(undefined);
            delete reply.data.question_comprise;
            return reply;
        });
        await ask(PREVIOUS);
        await ask("Et en novembre ?");
        assert.deepEqual(previous(sent), [null, null]);
    },

    "any contact can be chosen as the vendor, those already billed first"() {
        const { panel } = open(() => answered(PREVIOUS));
        assert.equal(panel.supplierDomain, undefined); // supplier_rank > 0 hid a vendor that has orders and no bill
        assert.deepEqual(panel.supplierContext, { res_partner_search_mode: "supplier" });
    },

    async "the report bears on the question understood"() {
        const { panel, dialogs, ask } = open(() => answered(UNDERSTOOD));
        await ask("Et en novembre ?");
        panel.report(panel.state.entries[0]);
        assert.deepEqual(dialogs, [["FeedbackDialog", { answerId: "a-1", question: UNDERSTOOD }]]);
    },

    "the card shows the question understood when it is not the one typed"() {
        const entry = (question, understood, preset = false) => ({
            question,
            preset,
            answer: answered(understood).data,
        });
        assert.equal(card(entry("Et en novembre ?", UNDERSTOOD)).understood, UNDERSTOOD);
        assert.equal(card(entry(PREVIOUS, PREVIOUS)).understood, "");
        assert.equal(card(entry("Couverture du stock ?", null, true)).understood, "");
        assert.equal(card(entry(PREVIOUS, undefined)).understood, "");
    },

    "the confidence says how many draws agree, and that an agreement is no proof"() {
        const entry = (extra, preset = false) => ({
            question: PREVIOUS,
            preset,
            answer: answered(PREVIOUS, { engine: "copilote-local", essais: 5, ...extra }).data,
        });
        const shown = (extra, preset) => {
            const found = card(entry(extra, preset));
            return [found.confidence, found.confidenceHelp];
        };
        const check = "À vérifier avant de décider.";
        const help =
            "Le copilote pose la question 5 fois au modèle et compte les réponses identiques. " +
            "Un accord n'est pas une preuve : relisez la requête.";
        assert.deepEqual(shown({ confidence: 1 }), [`5 essais sur 5 donnent cette réponse. ${check}`, help]);
        assert.deepEqual(shown({ confidence: 0.8 }), [`4 essais sur 5 donnent cette réponse. ${check}`, help]);
        assert.deepEqual(shown({ confidence: 0.6 }), [`3 essais sur 5 donnent cette réponse. ${check}`, help]);
        assert.equal(shown({ confidence: 0.2 })[0], `1 essai sur 5 donne cette réponse. ${check}`);
        assert.equal(shown({ confidence: 2 / 3, essais: 3 })[0], `2 essais sur 3 donnent cette réponse. ${check}`);
        assert.match(shown({ confidence: 2 / 3, essais: 3 })[1], /question 3 fois/);
        const abstained = (confidence) => shown({ confidence, abstained: true, sql: null, rows: [] });
        assert.deepEqual(abstained(0.4), ["2 essais sur 5 donnent la même réponse.", help]);
        assert.equal(abstained(0.2)[0], "Aucun des 5 essais ne donne la même réponse qu'un autre.");
        assert.equal(abstained(0)[0], "Aucun des 5 essais ne donne de réponse.");
        // without the model: no draws, and no help about them
        const none = (extra, preset) => shown({ essais: null, confidence: 1, ...extra }, preset);
        assert.deepEqual(none({ engine: "catalogue" }, true), ["Question pré-remplie : requête écrite à l'avance.", ""]);
        assert.deepEqual(none({ engine: "requete-relue" }), ["Requête relue par une personne.", ""]);
        // a service of before this plan gives no number of draws
        assert.deepEqual(shown({ essais: undefined, confidence: 1 }), ["Accord des essais : 100 %", ""]);
    },

    "a date, and a timestamp at midnight, are written as Odoo writes a date, on the same day"() {
        const found = card({ question: PREVIOUS, preset: false, answer: answered(PREVIOUS).data });
        deserialized.length = 0;
        assert.equal(found.format("2026-10-01", "jour"), 'date("2026-10-01")');
        assert.equal(found.format("2026-10-01T00:00:00", "mois"), 'date("2026-10-01")');
        assert.equal(found.format("2026-10-01T00:00:00+00:00", "mois"), 'date("2026-10-01")');
        assert.deepEqual(deserialized, ["2026-10-01", "2026-10-01", "2026-10-01"]); // the day alone, no zone
        for (const kept of ["2026-10-01T08:30:00", "2026-10", "2026-10-01 00:00:00", "P00012", "1 day, 0:00:00"]) {
            assert.equal(found.format(kept, "valeur"), kept);
        }
        assert.equal(found.format(3.5, "quantite"), "3.5");
        assert.equal(found.format(2026, "annee"), "2026");
        assert.equal(found.format(true, "a_temps"), "Oui");
    },

    "the headers are the labels, and the names of the columns stay those of the query"() {
        const answer = answered(PREVIOUS, {
            columns: ["jour", "quantite_livree", "article_id"],
            labels: ["Jour", "Quantité livrée", "Article (identifiant)"],
            rows: [["2026-10-01", 3, 27]],
        }).data;
        const found = card({ question: PREVIOUS, preset: false, answer });
        assert.deepEqual([0, 1, 2].map((index) => found.label(index)), answer.labels);
        assert.deepEqual([0, 1, 2].map((index) => found.isNumeric(index)), [false, true, true]);
        delete answer.labels; // nothing to translate: the name of the column
        assert.equal(found.label(1), "quantite_livree");
    },

    "the details give the engine, the model and the duration to the second"() {
        const details = (extra) =>
            card({ question: PREVIOUS, preset: false, answer: answered(PREVIOUS, extra).data }).details;
        assert.equal(details({ engine: "copilote-local", model: "qwen", latency_s: 3.4 }), "copilote-local · qwen · 3 s");
        assert.equal(details({ engine: "copilote-local", model: "qwen", latency_s: 0.5 }), "copilote-local · qwen · 1 s");
        assert.equal(details({ engine: "catalogue", model: null, latency_s: 0.49 }), "catalogue · moins d'une seconde");
        assert.equal(recordCard(FICHE).details, "json-2 · moins d'une seconde");
        assert.equal(recordCard(FICHE, [], 12.6).details, "json-2 · 13 s");
    },

    async "a panel already open says the engine chosen since, after each answer"() {
        let api = false;
        const { panel, ask } = open(() => answered(PREVIOUS), {}, () => ({ status: "ok", choice: { api } }));
        await new Promise(setImmediate);
        assert.equal(panel.state.health.choice.api, false);
        api = true; // the administrator chooses the engine by API
        await ask(PREVIOUS);
        assert.equal(panel.state.health.choice.api, true);
    },

    "a model that was not evaluated is said so, next to its name"() {
        const details = (extra) =>
            card({ question: PREVIOUS, preset: false, answer: answered(PREVIOUS, { latency_s: 3, ...extra }).data })
                .details;
        const local = { engine: "copilote-local", model: "autre:7b" };
        assert.equal(
            details({ ...local, modele_evalue: false }),
            "copilote-local · autre:7b (modèle non évalué) · 3 s"
        );
        assert.equal(details({ ...local, modele_evalue: true }), "copilote-local · autre:7b · 3 s");
        assert.equal(details(local), "copilote-local · autre:7b · 3 s"); // a service of before
        assert.equal(details({ engine: "catalogue", model: null, modele_evalue: null }), "catalogue · 3 s");
    },

    async "the settings list the models that Odoo gives, without waiting for them"() {
        const models = [["qwen:7b", "qwen:7b (évalué, recommandé)"]];
        const asked = [];
        const field = modelField(() => ({ models, notice: "" }), asked);
        assert.deepEqual([field.options, field.list.notice], [[], "Lecture des modèles installés…"]);
        await new Promise(setImmediate);
        assert.deepEqual([field.options, field.list.notice, field.type], [models, "", "selection"]);
        assert.deepEqual(asked, [["res.config.settings", "mizan_copilot_models", []]]);
    },

    async "a list that Odoo cannot give leaves the settings usable, and says so"() {
        const field = modelField(() => {
            throw new Error("500");
        });
        await new Promise(setImmediate);
        assert.deepEqual([field.options, field.list.notice], [[], "Modèles installés inconnus. Erreur d'Odoo."]);
    },

    async "a question goes to the model chosen, and to the data without one"() {
        const { panel, sent, ask } = open(() => answered(UNDERSTOOD, { reponse: "Parce que." }));
        await new Promise(setImmediate);
        assert.deepEqual(panel.modelGroups.map(({ label }) => label), ["Prévision", "Agents"]);
        panel.updateModel("forecast_model:1");
        await ask("Pourquoi ?");
        panel.updateTarget("0");
        await ask("Comment ?");
        panel.updateModel("algorithm:ppo");
        await ask("Et lui ?");
        assert.deepEqual(sent, [
            { route: "explain", question: "Pourquoi ?", kind: "forecast", key: 7 },
            { route: "explain", question: "Comment ?", kind: "forecast_model", key: 1 },
            { route: "explain", question: "Et lui ?", kind: "algorithm", key: "ppo" },
        ]);
        assert.equal(panel.state.entries[0].explained, true);
        panel.updateModel("");
        await ask(PREVIOUS);
        assert.equal(sent[3].question_precedente, null); // an explanation is no question understood
        assert.equal(sent[3].route, undefined);
    },

    "an answer that could not be written is said so, above its table"() {
        const unwritten = (extra, preset = false) =>
            card({ question: PREVIOUS, preset, answer: answered(PREVIOUS, extra).data }).unwritten;
        assert.match(unwritten({ reponse: null }), /pas pu être rédigée/);
        assert.equal(unwritten({ reponse: "Il a vendu 3 lampes." }), "");
        assert.equal(unwritten({ reponse: null, abstained: true }), "");
        assert.match(unwritten({ reponse: null }, true), /pas pu être rédigée/); // a question pré-remplie too
        assert.equal(unwritten({}), ""); // a service of before
    },

    "the chart writes its dates as the table does"() {
        const stubs = {
            Component,
            t: type,
            useProps: () => ({ type: "line", data: { labels: ["2026-10-01", "2026-10-08T00:00:00", "A", null], datasets: [] } }),
            cookie: { get: () => null },
            getColor: () => "c",
            getCustomColor: () => "c",
            useChart: () => null,
            formatDay: formats().formatDay,
        };
        const chart = new (load("copilot_chart.js", "CopilotChart", stubs))();
        assert.deepEqual(chart.getConfig().data.labels, ['date("2026-10-01")', 'date("2026-10-08")', "A", null]);
    },
};

(async () => {
    const results = {};
    for (const [name, run] of Object.entries(SCENARIOS)) {
        try {
            await run();
            results[name] = null;
        } catch (error) {
            results[name] = String(error.stack);
        }
    }
    console.log(JSON.stringify(results));
})();
