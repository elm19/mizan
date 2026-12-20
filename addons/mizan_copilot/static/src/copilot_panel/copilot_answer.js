import { Component, t, useProps } from "@odoo/owl";
import { formatFloat } from "@web/core/utils/numbers";
import { CopilotChart } from "./copilot_chart";
import { formatDay, formatDuration } from "./copilot_format";

const RAW_NUMBER = /(^|_)(id|annee|année|year)$/i; // an identifier or a year is no quantity

/**
 * The card of an answer (decision 3): the question, the confidence, the message of an abstention, or the
 * chart, the table and the query executed, always visible (CP-03, CP-04).
 */
export class CopilotAnswer extends Component {
    static template = "mizan_copilot.CopilotAnswer";
    static components = { CopilotChart };
    props = useProps({ entry: t.object(), report: t.function() });

    /**
     * How many draws of the model give the answer (plan ERG-01, decision 1): the confidence times the draws
     * that the service made, never a percentage that reads as a probability of being right.
     */
    get confidence() {
        const { answer, preset } = this.props.entry;
        if (answer.engine === "requete-relue") {
            return "Requête relue par une personne."; // without the model: no agreement of draws to show
        }
        if (preset) {
            return "Question pré-remplie : requête écrite à l'avance.";
        }
        const draws = answer.essais;
        if (typeof draws !== "number") {
            return `Accord des essais : ${Math.round(answer.confidence * 100)} %`; // a service of before
        }
        const agreeing = Math.round(answer.confidence * draws);
        if (answer.abstained && agreeing < 2) {
            return agreeing
                ? `Aucun des ${draws} essais ne donne la même réponse qu'un autre.`
                : `Aucun des ${draws} essais ne donne de réponse.`;
        }
        const told =
            agreeing < 2 ? `${agreeing} essai sur ${draws} donne` : `${agreeing} essais sur ${draws} donnent`;
        return answer.abstained
            ? `${told} la même réponse.`
            : `${told} cette réponse. À vérifier avant de décider.`;
    }

    /** The help of the confidence: what the draws are, and what an agreement is not; none without draws. */
    get confidenceHelp() {
        const { answer, preset } = this.props.entry;
        if (preset || answer.engine === "requete-relue" || typeof answer.essais !== "number") {
            return "";
        }
        return (
            `Le copilote pose la question ${answer.essais} fois au modèle et compte les réponses identiques. ` +
            "Un accord n'est pas une preuve : relisez la requête."
        );
    }

    /** Why there is no sentence above the table of a free question; a service of before says nothing of it. */
    get unwritten() {
        const { answer, preset } = this.props.entry;
        return !preset && !answer.abstained && answer.reponse === null
            ? "La réponse n'a pas pu être rédigée : voici le résultat."
            : "";
    }

    /** The question the engine answered, when it is not the one typed (plan CP-01, decision 14). */
    get understood() {
        const { question, answer } = this.props.entry;
        const understood = answer.question_comprise || question;
        return understood === question ? "" : understood;
    }

    /**
     * One line under the answer: the engine, the model and the duration (plan ERG-01, decision 5), and that the
     * model was not evaluated (plan CP-02/ODO-08, decision 8). A service of before says nothing of it.
     */
    get details() {
        const { latency_s, engine, model, modele_evalue } = this.props.entry.answer;
        const told = model && modele_evalue === false ? `${model} (modèle non évalué)` : model;
        return [engine, told, formatDuration(latency_s)].filter(Boolean).join(" · ");
    }

    /** The header of a column in French; its name, as the query wrote it, stays in its help. */
    label(index) {
        const { labels, columns } = this.props.entry.answer;
        return labels?.[index] ?? columns[index];
    }

    isNumeric(index) {
        return this.props.entry.answer.rows.some((row) => this.isNumber(row[index]));
    }

    isNumber(value) {
        return typeof value === "number";
    }

    format(value, column = "") {
        if (value === null) {
            return "";
        }
        if (typeof value === "boolean") {
            return value ? "Oui" : "Non";
        }
        if (this.isNumber(value) && !RAW_NUMBER.test(column)) {
            return formatFloat(value, { digits: [false, 6], trailingZeros: false });
        }
        return formatDay(value) ?? String(value);
    }
}
