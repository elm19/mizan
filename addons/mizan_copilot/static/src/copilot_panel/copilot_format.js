import { deserializeDate } from "@web/core/l10n/dates";
import { formatDate } from "@web/views/fields/formatters";

// A date of the views (``::date``), or the timestamp at midnight that ``date_trunc`` makes of it, with or
// without its offset (a ``timestamptz``): the day is the one written, whatever the time zone of the user.
const DAY = /^(\d{4}-\d{2}-\d{2})(T00:00:00(Z|[+-]\d{2}:\d{2})?)?$/;

/**
 * A value of an answer as Odoo writes a date (plan ERG-01, decision 2), or null if it is no day. Only the day
 * is read, as a date: no conversion of time zone can move it to the day before.
 */
export function formatDay(value) {
    const day = typeof value === "string" ? DAY.exec(value) : null;
    return day ? formatDate(deserializeDate(day[1])) : null;
}

/** The duration of an answer, to the second (plan ERG-01, decision 5). */
export function formatDuration(seconds) {
    return seconds < 0.5 ? "moins d'une seconde" : `${Math.round(seconds)} s`;
}
