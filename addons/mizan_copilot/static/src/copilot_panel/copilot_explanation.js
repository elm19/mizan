import { Component, t, useProps } from "@odoo/owl";
import { CopilotChart } from "./copilot_chart";
import { formatDuration } from "./copilot_format";

/**
 * The card of the explanation of a forecasting model or of an agent: the text that the model of language wrote
 * from what Odoo stored of it, and the chart of these figures, which Odoo draws from its own data.
 */
export class CopilotExplanation extends Component {
    static template = "mizan_copilot.CopilotExplanation";
    static components = { CopilotChart };
    props = useProps({ entry: t.object(), report: t.function() });

    get details() {
        const { latency_s, engine, model } = this.props.entry.answer;
        return [engine, model, formatDuration(latency_s)].filter(Boolean).join(" · ");
    }
}
