import { Component, onWillStart, proxy, useProps } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { RecordSelector } from "@web/core/record_selectors/record_selector";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { Layout } from "@web/search/layout";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { DemandChart, formatDate, formatQuantity } from "./demand_forecast_chart";

const HISTORIES = {
    day: [
        [30, _t("30 days")],
        [90, _t("90 days")],
        [365, _t("1 year")],
        [0, _t("All")],
    ],
    week: [
        [26, _t("6 months")],
        [52, _t("1 year")],
        [0, _t("All")],
    ],
    month: [
        [12, _t("1 year")],
        [24, _t("2 years")],
        [0, _t("All")],
    ],
};
const DEFAULT_HISTORY = { day: 90, week: 52, month: 0 };

/** The sales and the predictions of one product at a time. */
export class DemandDashboard extends Component {
    static template = "stock_demand_forecast.Dashboard";
    static components = { DemandChart, Layout, RecordSelector };
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.formatQuantity = formatQuantity;
        this.state = proxy({ data: { product_ids: [] }, history: 0, version: 0 });
        const params = this.props.action.params || {};
        const productId = this.props.state?.productId || params.product_id || false;
        onWillStart(() => this.load({ productId }));
    }

    get data() {
        return this.state.data;
    }

    get grain() {
        return this.data.chart?.grain || "month";
    }

    get histories() {
        return HISTORIES[this.grain];
    }

    async load({ productId = this.data.product_id, grain = false, forecastId = false } = {}) {
        const data = await this.orm.call("demand.forecast", "get_dashboard_data", [
            productId,
            grain,
            forecastId,
        ]);
        const previousGrain = this.state.version && this.grain;
        this.state.data = data;
        if (this.grain !== previousGrain) {
            this.state.history = DEFAULT_HISTORY[this.grain];
        }
        this.state.version++;
        if (this.props.updateActionState) {
            this.props.updateActionState({ productId: data.product_id });
        }
    }

    selectProduct(productId) {
        if (productId) {
            this.load({ productId, grain: this.data.grain });
        }
    }

    selectHistory(history) {
        this.state.history = history;
        this.state.version++;
    }

    percentage(value) {
        return `${Math.round(value * 100)}%`;
    }

    formatDate(isoDate) {
        return formatDate(isoDate, this.grain);
    }

    get nextLabel() {
        return {
            day: _t("Expected tomorrow"),
            week: _t("Expected next week"),
            month: _t("Expected next month"),
        }[this.grain];
    }

    /** The running period is partly over: the next complete one tells more. */
    get next() {
        const upcoming = this.data.forecast?.next || [];
        return upcoming[1] || upcoming[0];
    }

    get gainText() {
        const { gain } = this.data.forecast;
        const value = this.percentage(Math.abs(gain));
        return gain >= 0
            ? _t("%s less error than the average", value)
            : _t("%s more error than the average", value);
    }

    get biasText() {
        const { bias } = this.data.forecast;
        const value = this.percentage(Math.abs(bias));
        return bias >= 0
            ? _t("Expects %s too much in total", value)
            : _t("Expects %s too little in total", value);
    }

    badgeClass(state) {
        return (
            { good: "text-bg-success", weak: "text-bg-warning", outdated: "text-bg-warning" }[
                state
            ] || "text-bg-info"
        );
    }

    openForecast() {
        this.openRecord("demand.forecast", this.data.forecast.id);
    }

    openRule() {
        this.openRecord("stock.warehouse.orderpoint", this.data.rule.id, "action_open_planning");
    }

    async openRecord(resModel, resId, method = false) {
        this.action.doAction(
            method
                ? await this.orm.call(resModel, method, [[resId]])
                : { type: "ir.actions.act_window", res_model: resModel, res_id: resId, views: [[false, "form"]] }
        );
    }

    /** Whether the rule of the product uses a model, that can then be changed from here. */
    get usesModel() {
        return this.data.rule?.mode === "forecast";
    }

    get compareLabel() {
        return _t("Compare Models");
    }

    get trainLabel() {
        return _t("Train Models");
    }

    /** Opens the comparison, or the training window, on the product, then shows the new results. */
    async trainModels() {
        if (this.usesModel) {
            const action = await this.orm.call("stock.warehouse.orderpoint", "action_choose_model", [[this.data.rule.id]]);
            return this.action.doAction(action, { onClose: () => this.load() });
        }
        this.action.doAction("stock_demand_forecast.action_demand_forecast_train", {
            additionalContext: {
                default_scope: "selection",
                default_product_ids: [this.data.product_id],
                [`default_train_${this.grain}`]: true,
                default_train_month: this.grain === "month",
            },
            onClose: () => this.load({ grain: this.grain }),
        });
    }
}

registry.category("actions").add("stock_demand_forecast.dashboard", DemandDashboard);
