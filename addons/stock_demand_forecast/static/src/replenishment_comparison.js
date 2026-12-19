import { Component, onWillStart, proxy, t, useProps } from "@odoo/owl";
import { cookie } from "@web/core/browser/cookie";
import { getCustomColor } from "@web/core/colors/colors";
import { formatCurrency } from "@web/core/currency";
import { _t } from "@web/core/l10n/translation";
import { RecordSelector } from "@web/core/record_selectors/record_selector";
import { registry } from "@web/core/registry";
import { useChart } from "@web/core/utils/chart_hook";
import { useService } from "@web/core/utils/hooks";
import { formatFloat } from "@web/core/utils/numbers";
import { Layout } from "@web/search/layout";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { formatQuantity } from "./demand_forecast_chart";

const { DateTime } = luxon;

const colorScheme = cookie.get("color_scheme");
const GRID_COLOR = getCustomColor(colorScheme, "#e7e7e7", "#3c404d");
const LABEL_COLOR = getCustomColor(colorScheme, "#111827", "#E4E4E4");
const MUTED_COLOR = getCustomColor(colorScheme, "#6B7280", "#9CA3AF");
const SURFACE_COLOR = getCustomColor(colorScheme, "#ffffff", "#262a36");
const STORAGE_COLOR = getCustomColor(colorScheme, "#257de0", "#338ced");
const STOCKOUT_COLOR = getCustomColor(colorScheme, "#f47230", "#e76624");
const ORDER_COLOR = getCustomColor(colorScheme, "#00b894", "#00a888");
const AGENTS = ["q_learning", "dqn", "ppo"];
const MAX_RATIO = 5;

/** Writes the total at the end of each bar. */
const barTotals = {
    id: "barTotals",
    afterDatasetsDraw(chart, _args, options) {
        const { ctx } = chart;
        const last = chart.getDatasetMeta(chart.data.datasets.length - 1);
        ctx.save();
        ctx.font = "600 12px sans-serif";
        ctx.fillStyle = LABEL_COLOR;
        ctx.textBaseline = "middle";
        last.data.forEach((bar, index) => ctx.fillText(options.labels[index], bar.x + 6, bar.y));
        ctx.restore();
    },
};

/** One horizontal bar per policy, possibly made of several parts. */
export class PolicyChart extends Component {
    static template = "stock_demand_forecast.PolicyChart";
    props = useProps({
        labels: t.array(),
        series: t.array(), // [{ label, color, values }]
        format: t.function(),
    });
    chart = useChart(() => this.getChartConfig());

    get height() {
        return this.props.labels.length * 38 + (this.props.series.length > 1 ? 70 : 34);
    }

    getChartConfig() {
        const { labels, series, format } = this.props;
        const totals = labels.map((_label, index) =>
            series.reduce((total, { values }) => total + values[index], 0)
        );
        return {
            type: "bar",
            data: {
                labels,
                datasets: series.map(({ label, color, values }, index) => ({
                    label,
                    data: values,
                    backgroundColor: color,
                    // The space between the parts of a bar.
                    borderColor: SURFACE_COLOR,
                    borderWidth: { right: index < series.length - 1 ? 2 : 0 },
                    borderSkipped: false,
                    borderRadius: index === series.length - 1 ? { topRight: 4, bottomRight: 4 } : 0,
                    maxBarThickness: 22,
                })),
            },
            plugins: [barTotals],
            options: {
                indexAxis: "y",
                maintainAspectRatio: false,
                animation: false,
                interaction: { intersect: false, mode: "index", axis: "y" },
                plugins: {
                    barTotals: { labels: totals.map(format) },
                    legend: {
                        display: series.length > 1,
                        align: "start",
                        onClick: () => {},
                        labels: { color: LABEL_COLOR, boxWidth: 12, boxHeight: 12 },
                    },
                    tooltip: {
                        callbacks: {
                            label: ({ raw, dataset }) => `${dataset.label}: ${format(raw)}`,
                            footer: ([item]) =>
                                item && series.length > 1
                                    ? _t("Total: %s", format(totals[item.dataIndex]))
                                    : "",
                        },
                    },
                },
                scales: {
                    x: {
                        stacked: true,
                        beginAtZero: true,
                        grace: "15%", // room for the totals
                        grid: { color: GRID_COLOR },
                        border: { display: false },
                        ticks: { color: MUTED_COLOR, maxTicksLimit: 6, callback: (value) => format(value) },
                    },
                    y: {
                        stacked: true,
                        grid: { display: false },
                        border: { color: GRID_COLOR },
                        ticks: { color: LABEL_COLOR },
                    },
                },
            },
        };
    }
}

/** The agents against the static policies, on months that none of them had seen. */
export class ReplenishmentComparison extends Component {
    static template = "stock_demand_forecast.ReplenishmentComparison";
    static components = { Layout, PolicyChart, RecordSelector };
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.formatQuantity = formatQuantity;
        this.formatMoney = this.formatMoney.bind(this);
        this.formatWholeMoney = this.formatWholeMoney.bind(this);
        this.formatRate = this.formatRate.bind(this);
        this.state = proxy({ data: { products: [], rows: [] }, version: 0 });
        const { productId = false, monthly = false } = this.props.state || {};
        onWillStart(() => this.load({ productId, monthly }));
    }

    get data() {
        return this.state.data;
    }

    /** @param monthly the additional comparison, rather than the first evaluation */
    async load({
        productId = this.data.product_id,
        scenario = this.data.scenario || "holdout",
        monthly = this.data.is_monthly || false,
    } = {}) {
        this.state.data = await this.orm.call("replenishment.evaluation", "get_comparison_data", [
            productId || false,
            scenario,
            monthly,
        ]);
        this.state.version++;
        if (this.props.updateActionState) {
            this.props.updateActionState({ productId: this.data.product_id, monthly });
        }
    }

    get title() {
        const product = this.data.products.find(({ id }) => id === this.data.product_id);
        return product ? product.name : _t("All %s products", this.data.products.length);
    }

    get productIds() {
        return this.data.products.map(({ id }) => id);
    }

    get labels() {
        return this.data.rows.map(({ label }) => label);
    }

    /** The policies that cost many times the Min-Max would make the bars of the others unreadable. */
    get isFar() {
        const reference = this.data.rows.find(({ verdict }) => verdict === "reference");
        return (row) => reference && row.cost > MAX_RATIO * reference.cost;
    }

    get drawnRows() {
        return this.data.rows.filter((row) => !this.isFar(row));
    }

    get drawnLabels() {
        return this.drawnRows.map(({ label }) => label);
    }

    get farText() {
        return this.data.rows
            .filter(this.isFar)
            .map((row) => `${row.label}: ${this.formatMoney(row.cost)}`)
            .join(", ");
    }

    get costSeries() {
        const rows = this.drawnRows;
        return [
            { label: _t("Storage"), color: STORAGE_COLOR, values: rows.map((row) => row.holding) },
            { label: _t("Stockouts"), color: STOCKOUT_COLOR, values: rows.map((row) => row.stockout) },
            { label: _t("Orders"), color: ORDER_COLOR, values: rows.map((row) => row.ordering) },
        ];
    }

    get missedSeries() {
        const values = this.data.rows.map((row) => 1 - row.served);
        return [{ label: _t("Demand not served"), color: STORAGE_COLOR, values }];
    }

    get stockSeries() {
        const values = this.data.rows.map((row) => row.stock_value);
        return [{ label: _t("Average value of the stock"), color: STORAGE_COLOR, values }];
    }

    get agents() {
        return this.data.rows.filter(({ policy }) => AGENTS.includes(policy));
    }

    /** The policies to compare with the reference, product by product. */
    get compared() {
        return this.data.rows.filter(({ verdict }) => verdict !== "reference");
    }

    /** In how many products a policy is cheaper, and whether the total hides one product alone. */
    getDetail(policy) {
        const results = this.data.by_product
            .filter(({ policies }) => policies[policy] && policies.s_s)
            .map(({ name, policies }) => ({
                name,
                verdict: policies[policy].verdict,
                usual: policies.s_s.cost,
                gap: policies[policy].cost - policies.s_s.cost,
            }));
        const count = (verdict) => results.filter((result) => result.verdict === verdict).length;
        const largest = results.reduce((a, b) => (Math.abs(b.gap) > Math.abs(a.gap) ? b : a));
        const others = results.filter((result) => result !== largest);
        const sum = (name) => others.reduce((total, result) => total + result[name], 0);
        return {
            better: count("better"),
            equal: count("equal"),
            worse: count("worse"),
            largest: largest.name,
            rateWithout: sum("usual") ? sum("gap") / sum("usual") : 0,
        };
    }

    formatMoney(value) {
        return formatCurrency(value, this.data.currency_id);
    }

    formatWholeMoney(value) {
        return formatCurrency(value, this.data.currency_id, { digits: [16, 0] });
    }

    formatRate(value) {
        return `${formatFloat(value * 100, { digits: [16, 1] })}%`;
    }

    /** With its sign: the minus of a gap is the good news. */
    signed(value, format) {
        return `${value > 0 ? "+" : value < 0 ? "−" : ""}${format(Math.abs(value))}`;
    }

    formatDate(isoDate) {
        return DateTime.fromISO(isoDate).toLocaleString(DateTime.DATE_MED);
    }

    badgeClass(verdict) {
        return (
            { better: "text-bg-success", worse: "text-bg-danger", reference: "text-bg-info" }[verdict] ||
            "text-bg-secondary"
        );
    }

    /** So that the verdict does not depend on the colors. */
    verdictSign(verdict) {
        return { better: "↓", worse: "↑", equal: "≈" }[verdict] || "";
    }

    get recommendations() {
        return this.data.by_product.filter(
            ({ id, recommended }) => recommended && (!this.data.product_id || id === this.data.product_id)
        );
    }

    async compareMonthly() {
        await this.orm.call("replenishment.evaluation", "action_compare_monthly", []);
        await this.load();
    }

    openFigures() {
        this.action.doAction("stock_demand_forecast.action_replenishment_evaluation_line", {
            additionalContext: { [`search_default_${this.data.is_monthly ? "monthly" : "first"}`]: 1 },
        });
    }
}

registry
    .category("actions")
    .add("stock_demand_forecast.replenishment_comparison", ReplenishmentComparison);
