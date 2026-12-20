import { Component, onMounted, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { LearningCurve } from "./demand_forecast_chart";

/** Runs the trainings and the computations one by one, so that they can be followed and stopped.
 *  Each step is saved by the server as soon as it is done. */
export class DemandTraining extends Component {
    static template = "stock_demand_forecast.Training";
    static components = { LearningCurve };
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        const { steps, autostart } = this.props.action.params;
        this.state = proxy({
            status: "waiting", // waiting, running, done, stopped
            curve: null,
            steps: steps.map((step, index) => ({ ...step, index, status: "waiting", result: null })),
        });
        this.stopped = false;
        onMounted(() => {
            if (autostart) {
                this.run();
            }
        });
        onWillUnmount(() => (this.stopped = true));
    }

    get doneCount() {
        return this.state.steps.filter((step) => ["done", "failed"].includes(step.status)).length;
    }

    get failedCount() {
        return this.state.steps.filter((step) => step.status === "failed").length;
    }

    /** The products left out since nothing changed for them. */
    get skippedText() {
        const { skipped } = this.props.action.params;
        return skipped ? _t("%s product(s) already up to date were left out.", skipped) : "";
    }

    get trainCount() {
        return this.state.steps.filter((step) => step.kind === "train").length;
    }

    get progress() {
        return Math.round((100 * this.doneCount) / this.state.steps.length);
    }

    get headline() {
        const total = this.state.steps.length;
        switch (this.state.status) {
            case "waiting":
                return _t("%(trainings)s models to train, %(computations)s products to compute.", {
                    trainings: this.trainCount,
                    computations: total - this.trainCount,
                });
            case "running": {
                const step = this.state.steps.find((step) => step.status === "running");
                if (step?.kind === "choose") {
                    return _t("Comparing the models of %s...", step.title);
                }
                return step?.kind === "train"
                    ? _t("Training on the sales of %s...", step.title)
                    : _t("Computing the quantities of %s...", step?.title || "");
            }
            case "stopped":
                return _t("Stopped after %(done)s of %(total)s.", { done: this.doneCount, total });
        }
        return this.failedCount
            ? _t("Done, with %s failures.", this.failedCount)
            : _t("Done: %s step(s).", total);
    }

    badgeClass(step) {
        return (
            {
                good: "text-bg-success",
                ready: "text-bg-success",
                weak: "text-bg-warning",
                to_train: "text-bg-warning",
                average: "text-bg-info",
            }[step.result?.state] || "text-bg-secondary"
        );
    }

    async run() {
        this.state.status = "running";
        for (const step of this.state.steps) {
            if (this.stopped) {
                break;
            }
            if (step.status !== "waiting") {
                continue;
            }
            step.status = "running";
            try {
                step.result = await this.orm.silent.call(step.model, step.method, [[step.id]]);
                step.status = "done";
                if (step.result.learning_curve.length) {
                    this.state.curve = {
                        index: step.index,
                        title: `${step.title} · ${step.subtitle}`,
                        points: step.result.learning_curve,
                    };
                }
            } catch (error) {
                step.status = "failed";
                step.error = error.data?.message || error.message || _t("Unknown error");
            }
        }
        this.state.status = this.doneCount < this.state.steps.length ? "stopped" : "done";
    }

    stop() {
        this.stopped = true;
    }

    resume() {
        this.stopped = false;
        this.run();
    }

    close() {
        this.stopped = true;
        this.action.doAction({ type: "ir.actions.act_window_close" });
    }

    viewResults() {
        const ids = this.state.steps.filter((step) => step.kind === "train").map((step) => step.id);
        this.action.doAction({
            type: "ir.actions.act_window",
            name: _t("Trained Models"),
            res_model: "demand.forecast",
            views: [
                [false, "list"],
                [false, "form"],
            ],
            domain: [["id", "in", ids]],
        });
    }
}

registry.category("actions").add("stock_demand_forecast.training", DemandTraining);
