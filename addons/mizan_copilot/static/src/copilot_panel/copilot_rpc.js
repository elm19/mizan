import { ConnectionLostError, rpc, RPCError } from "@web/core/network/rpc";
import { user } from "@web/core/user";

/**
 * Call a route of the add-on, which calls the copilot service (decision 4): the browser never speaks to it.
 * Silent: the rest of Odoo stays usable during the answer, without its loading indicator (PERF-03).
 *
 * @param {string} route the last part of the route
 * @param {object} [params]
 * @returns {Promise<{data?: any, error?: string}>} never rejected by a failure of the server: its message
 */
export async function callCopilot(route, params = {}) {
    const context = { allowed_company_ids: user.context.allowed_company_ids };
    try {
        return await rpc(`/mizan_copilot/${route}`, { ...params, context }, { silent: true });
    } catch (error) {
        if (error instanceof ConnectionLostError) {
            return { error: "Connexion à Odoo perdue." };
        }
        if (!(error instanceof RPCError)) {
            throw error;
        }
        if (error.code === 100) {
            return { error: "Session expirée : se reconnecter à Odoo." };
        }
        const refused = error.exceptionName?.startsWith("odoo.exceptions.");
        return { error: (refused && error.data.message) || "Erreur d'Odoo." };
    }
}
