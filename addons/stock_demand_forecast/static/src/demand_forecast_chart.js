import { Component, t, useProps } from "@odoo/owl";
import { cookie } from "@web/core/browser/cookie";
import { getColor, getCustomColor, hexToRGBA } from "@web/core/colors/colors";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useChart } from "@web/core/utils/chart_hook";
import { formatFloat } from "@web/core/utils/numbers";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

const { DateTime } = luxon;

const colorScheme = cookie.get("color_scheme");
const ACTUAL_COLOR = getColor(1, colorScheme, "md");
const EXPECTED_COLOR = getColor(7, colorScheme, "md");
const GRID_COLOR = getCustomColor(colorScheme, "rgba(0,0,0,.1)", "rgba(255,255,255,.15)");
const LABEL_COLOR = getCustomColor(colorScheme, "#111827", "#E4E4E4");
const MUTED_COLOR = getCustomColor(colorScheme, "#6B7280", "#9CA3AF");
const TESTED_COLOR = getCustomColor(colorScheme, "rgba(0,0,0,.04)", "rgba(255,255,255,.05)");
const FORECAST_COLOR = hexToRGBA(EXPECTED_COLOR, 0.08);

export function formatDate(isoDate, grain) {
    return DateTime.fromISO(isoDate).toLocaleString(
        grain === "month"
            ? { month: "short", year: "numeric" }
            : { day: "numeric", month: "short" }
    );
}

/** A tooltip needs the year, and the weekday when it matters. */
function formatFullDate(isoDate, grain) {
    const date = DateTime.fromISO(isoDate);
    if (grain === "month") {
        return date.toLocaleString({ month: "long", year: "numeric" });
    }
    const text = date.toLocaleString({
        weekday: "short",
        day: "numeric",
        month: "short",
        year: "numeric",
    });
    return grain === "week" ? _t("Week of %s", text) : text;
}

export function formatQuantity(quantity) {
    return formatFloat(quantity, { digits: [16, Math.abs(quantity) < 100 ? 1 : 0] });
}

/** Colors the periods that were tested and the future ones, and names them. */
const zones = {
    id: "demandZones",
    beforeDatasetsDraw(chart, _args, options) {
        const { ctx, chartArea, scales } = chart;
        const points = options.points || [];
        if (!points.length) {
            return;
        }
        const half = chartArea.width / points.length / 2;
        const draw = (type, color, label) => {
            const first = points.findIndex((point) => point.type === type);
            if (first === -1) {
                return;
            }
            const last = points.findLastIndex((point) => point.type === type);
            const left = Math.max(scales.x.getPixelForValue(first) - half, chartArea.left);
            const right = Math.min(scales.x.getPixelForValue(last) + half, chartArea.right);
            ctx.save();
            ctx.fillStyle = color;
            ctx.fillRect(left, chartArea.top, right - left, chartArea.height);
            ctx.font = "12px sans-serif";
            if (ctx.measureText(label).width + 8 < right - left) {
                ctx.fillStyle = MUTED_COLOR;
                ctx.textBaseline = "top";
                ctx.fillText(label, left + 6, chartArea.top + 4);
            }
            ctx.restore();
        };
        draw("validation", TESTED_COLOR, _t("Tested"));
        draw("forecast", FORECAST_COLOR, _t("Forecast"));
    },
};

/** What was sold (bars) against what was expected (line), then what is expected next, with the
 *  range where the sales are likely to fall and the average to compare with. */
export class DemandChart extends Component {
    static template = "stock_demand_forecast.DemandChart";
    props = useProps({
        data: t.object(),
        history: t.number().optional(0), // number of past periods to display, 0 for all
    });
    chart = useChart(() => this.getChartConfig());

    get points() {
        const points = this.props.data.points || [];
        const past = points.filter((point) => point.actual !== null).length;
        return this.props.history ? points.slice(Math.max(past - this.props.history, 0)) : points;
    }

    getChartConfig() {
        const { uom, grain, average_rate: rate } = this.props.data;
        const points = this.points;
        const averages = points.map((point) => (rate || 0) * (point.days || 1));
        const line = { type: "line", pointRadius: 0, pointHoverRadius: 0, borderWidth: 0 };
        const hasRange = points.some((point) => typeof point.upper === "number");
        const datasets = [
            {
                ...line,
                id: "expected",
                label: _t("Expected"),
                data: points.map((point) => point.expected),
                borderColor: EXPECTED_COLOR,
                backgroundColor: EXPECTED_COLOR,
                borderWidth: 2,
                pointHoverRadius: 4,
            },
        ];
        if (rate) {
            datasets.push({
                ...line,
                id: "average",
                label: _t("Average"),
                data: averages,
                borderColor: MUTED_COLOR,
                backgroundColor: MUTED_COLOR,
                borderWidth: 1.5,
                borderDash: [6, 4],
            });
        }
        if (hasRange) {
            datasets.push(
                {
                    ...line,
                    id: "upper",
                    label: _t("Likely range"),
                    data: points.map((point) => point.upper ?? null),
                    backgroundColor: hexToRGBA(EXPECTED_COLOR, 0.25),
                    fill: "+1",
                },
                {
                    ...line,
                    id: "lower",
                    label: "lower",
                    data: points.map((point) => point.lower ?? null),
                }
            );
        }
        datasets.push({
            type: "bar",
            id: "sold",
            label: _t("Sold"),
            data: points.map((point) => point.actual),
            backgroundColor: ACTUAL_COLOR,
            borderRadius: 4,
            maxBarThickness: 24,
        });
        return {
            data: { labels: points.map((point) => formatDate(point.date, grain)), datasets },
            plugins: [zones],
            options: {
                maintainAspectRatio: false,
                animation: false,
                interaction: { intersect: false, mode: "index" },
                plugins: {
                    demandZones: { points },
                    legend: {
                        position: "top",
                        align: "end",
                        reverse: true,
                        onClick: () => {},
                        labels: {
                            color: LABEL_COLOR,
                            boxWidth: 12,
                            boxHeight: 12,
                            filter: ({ text }) => text !== "lower",
                            // Without the dashes of the line, which do not fit in the box.
                            generateLabels: (chart) =>
                                Chart.defaults.plugins.legend.labels
                                    .generateLabels(chart)
                                    .map((label) => ({ ...label, lineWidth: 0 })),
                        },
                    },
                    tooltip: {
                        filter: ({ raw, dataset }) => raw !== null && dataset.id !== "lower",
                        callbacks: {
                            title: ([item]) =>
                                item ? formatFullDate(points[item.dataIndex].date, grain) : "",
                            label: ({ dataset, raw, dataIndex }) => {
                                if (dataset.id === "upper") {
                                    const { lower, upper } = points[dataIndex];
                                    return _t("Likely between %(lower)s and %(upper)s", {
                                        lower: formatQuantity(lower),
                                        upper: formatQuantity(upper),
                                    });
                                }
                                return `${dataset.label}: ${formatQuantity(raw)} ${uom}`;
                            },
                            footer: ([item]) => {
                                const point = item && points[item.dataIndex];
                                if (!point?.actual) {
                                    return "";
                                }
                                const miss = (point.expected - point.actual) / point.actual;
                                const percentage = formatFloat(Math.abs(miss) * 100, {
                                    digits: [16, 0],
                                });
                                return miss >= 0
                                    ? _t("Expected %s%% too much", percentage)
                                    : _t("Expected %s%% too little", percentage);
                            },
                        },
                    },
                },
                scales: {
                    x: {
                        grid: { display: false },
                        border: { color: GRID_COLOR },
                        ticks: { color: LABEL_COLOR, maxTicksLimit: 12, maxRotation: 0 },
                    },
                    y: {
                        beginAtZero: true,
                        title: { display: Boolean(uom), text: uom, color: LABEL_COLOR },
                        grid: { color: GRID_COLOR },
                        border: { display: false },
                        ticks: { color: LABEL_COLOR, maxTicksLimit: 6 },
                    },
                },
            },
        };
    }
}

/** How the error went down while the model was learning. The points are `[step, value]`, or
 *  `[step, value in the simulator, value on the validation period]` for the agents. */
export class LearningCurve extends Component {
    static template = "stock_demand_forecast.LearningCurve";
    props = useProps({
        curve: t.array(),
        height: t.number().optional(160),
        logarithmic: t.boolean().optional(false), // for what falls to a small part of where it started
    });
    chart = useChart(() => this.getChartConfig());

    getChartConfig() {
        const curve = this.props.curve;
        const isAgent = curve[0]?.length > 2;
        const title = isAgent ? _t("Daily cost") : _t("Error or cost");
        const getLine = (label, index, color) => ({
            label,
            data: curve.map((point) => point[index]),
            borderColor: color,
            backgroundColor: color,
            borderWidth: 2,
            pointRadius: 0,
            pointHoverRadius: 4,
            tension: isAgent ? 0 : 0.2,
        });
        const datasets = isAgent
            ? [
                  getLine(_t("In the simulator"), 1, EXPECTED_COLOR),
                  getLine(_t("On the validation period"), 2, ACTUAL_COLOR),
              ]
            : [getLine(title, 1, EXPECTED_COLOR)];
        return {
            type: "line",
            data: { labels: curve.map(([step]) => step.toLocaleString()), datasets },
            options: {
                maintainAspectRatio: false,
                animation: { duration: 600 },
                interaction: { intersect: false, mode: "index" },
                plugins: {
                    legend: {
                        display: isAgent,
                        align: "end",
                        onClick: () => {},
                        labels: { color: LABEL_COLOR, boxWidth: 12, boxHeight: 12 },
                    },
                    tooltip: {
                        callbacks: {
                            title: ([item]) =>
                                isAgent
                                    ? _t("After %s simulated days", item.label)
                                    : _t("After %s rounds", item.label),
                            label: ({ raw, dataset }) =>
                                `${dataset.label}: ${formatFloat(raw, { digits: [16, 2] })}`,
                        },
                    },
                },
                scales: {
                    x: {
                        title: {
                            display: true,
                            text: isAgent ? _t("Simulated days") : _t("Rounds played"),
                            color: MUTED_COLOR,
                        },
                        grid: { display: false },
                        border: { color: GRID_COLOR },
                        ticks: { color: MUTED_COLOR, maxTicksLimit: 6, maxRotation: 0 },
                    },
                    y: {
                        type: this.props.logarithmic ? "logarithmic" : "linear",
                        title: { display: true, text: title, color: MUTED_COLOR },
                        grid: { color: GRID_COLOR },
                        border: { display: false },
                        ticks: { color: MUTED_COLOR, maxTicksLimit: 4 },
                    },
                },
            },
        };
    }
}

export class DemandForecastChart extends Component {
    static template = "stock_demand_forecast.DemandForecastChart";
    static components = { DemandChart, LearningCurve };
    props = useProps(standardFieldProps);

    get data() {
        return this.props.record.data[this.props.name] || { grain: "month", uom: "", points: [] };
    }

    /** Three years of days would not be readable. */
    get history() {
        return { day: 90, week: 78 }[this.data.grain] || 0;
    }

    /** Draws the chart again whenever the data changes. */
    get key() {
        const last = this.data.points.at(-1);
        return `${this.data.grain}-${this.data.points.length}-${last?.date}-${last?.expected}`;
    }
}

export const demandForecastChart = {
    component: DemandForecastChart,
    displayName: _t("Demand Forecast Chart"),
    supportedTypes: ["json"],
};

registry.category("fields").add("demand_forecast_chart", demandForecastChart);
