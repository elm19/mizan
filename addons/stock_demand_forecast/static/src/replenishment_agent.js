import { Component, onWillStart, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";
import { LearningCurve } from "./demand_forecast_chart";

const REFRESH_DELAY = 3000;

/** Follows a training that runs in the background: leaving the page does not stop it. */
export class ReplenishmentAgentProgress extends Component {
    static template = "stock_demand_forecast.ReplenishmentAgentProgress";
    static components = { LearningCurve };
    props = useProps(standardWidgetProps);

    setup() {
        this.orm = useService("orm");
        this.state = proxy({ progress: 0, curve: [], status: this.props.record.data.state });
        onWillStart(() => this.refresh());
        onWillUnmount(() => {
            this.stopped = true;
            clearTimeout(this.timer);
        });
    }

    async refresh() {
        const { record } = this.props;
        if (record.resId && ["queued", "running"].includes(record.data.state)) {
            try {
                const result = await this.orm.silent.call(record.resModel, "get_progress", [
                    [record.resId],
                ]);
                if (this.stopped) {
                    return;
                }
                this.state.status = result.state;
                this.state.progress = Math.round(result.progress * 100);
                this.state.curve = result.curve;
                if (result.state !== record.data.state && !record.dirty) {
                    await record.load();
                }
            } catch {
                // The server may be restarting: the next refresh tells.
            }
        }
        if (!this.stopped) {
            this.timer = setTimeout(() => this.refresh(), REFRESH_DELAY);
        }
    }
}

registry.category("view_widgets").add("replenishment_agent_progress", {
    component: ReplenishmentAgentProgress,
    fieldDependencies: [{ name: "state", type: "selection" }],
});

export class AgentLearningCurve extends Component {
    static template = "stock_demand_forecast.AgentLearningCurve";
    static components = { LearningCurve };
    props = useProps(standardFieldProps);

    get curve() {
        return this.props.record.data[this.props.name] || [];
    }
}

registry.category("fields").add("agent_learning_curve", {
    component: AgentLearningCurve,
    supportedTypes: ["json"],
});
