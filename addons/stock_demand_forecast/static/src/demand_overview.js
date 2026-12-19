import { Component, onWillStart, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { Layout } from "@web/search/layout";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";

/** First screen of the app: the five steps, the four methods, and what waits for someone. */
export class DemandOverview extends Component {
    static template = "stock_demand_forecast.Overview";
    static components = { Layout };
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.state = proxy({ data: { steps: [], methods: [], attention: [] } });
        onWillStart(async () => {
            this.state.data = await this.orm.call("demand.overview", "get_data", []);
        });
    }

    get data() {
        return this.state.data;
    }

    async open(key) {
        this.action.doAction(await this.orm.call("demand.overview", "get_action", [key]));
    }
}

registry.category("actions").add("stock_demand_forecast.overview", DemandOverview);
