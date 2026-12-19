import { Component, t, useProps } from "@odoo/owl";
import { cookie } from "@web/core/browser/cookie";
import { getColor, getCustomColor } from "@web/core/colors/colors";
import { useChart } from "@web/core/utils/chart_hook";
import { formatDay } from "./copilot_format";

/**
 * The chart of an answer (decision 7, CP-03): its data come from the server, ready for Chart.js; only the
 * colors are added here, those of the graph view, and the dates written as in the table (plan ERG-01).
 */
export class CopilotChart extends Component {
    static template = "mizan_copilot.CopilotChart";
    props = useProps({ type: t.string(), data: t.object() });

    chart = useChart(() => this.getConfig());

    getConfig() {
        const { type, data } = this.props;
        const colorScheme = cookie.get("color_scheme");
        const color = getCustomColor(colorScheme, "#111827", "#E4E4E5");
        const grid = { color: getCustomColor(colorScheme, "rgba(0,0,0,.1)", "rgba(255,255,255,.15)") };
        const datasets = data.datasets.map(({ label, data: values }, index) => {
            const itemColor = getColor(index, colorScheme, data.datasets.length);
            // Chart.js adds its own keys to the arrays it draws: it gets copies
            return { label, data: [...values], backgroundColor: itemColor, borderColor: itemColor };
        });
        return {
            type,
            data: { labels: data.labels.map((value) => formatDay(value) ?? value), datasets },
            options: {
                animation: false,
                maintainAspectRatio: false,
                plugins: { legend: { labels: { color } } },
                scales: {
                    x: { ticks: { color }, grid },
                    y: { ticks: { color }, grid, beginAtZero: true },
                },
            },
        };
    }
}
