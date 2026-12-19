import { Component, proxy, t, useProps } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { callCopilot } from "./copilot_rpc";

/** The report of an answer (decision 3, HITL-02): verdict, corrected query with « erronée » only, comment. */
export class FeedbackDialog extends Component {
    static template = "mizan_copilot.FeedbackDialog";
    static components = { Dialog };
    props = useProps({ close: t.function(), answerId: t.string(), question: t.string() });

    setup() {
        this.state = proxy({
            verdict: "erronee",
            correctedSql: "",
            comment: "",
            sending: false,
            error: "",
            correctionId: null,
        });
    }

    async send() {
        if (this.state.sending) {
            return;
        }
        const { verdict, correctedSql, comment } = this.state;
        Object.assign(this.state, { sending: true, error: "" });
        try {
            const { data, error } = await callCopilot("feedback", {
                answer_id: this.props.answerId,
                verdict,
                corrected_sql: verdict === "erronee" ? correctedSql.trim() : null,
                comment: comment.trim(),
            });
            Object.assign(this.state, { error: error || "", correctionId: data?.correction_id ?? null });
        } finally {
            this.state.sending = false;
        }
    }
}
