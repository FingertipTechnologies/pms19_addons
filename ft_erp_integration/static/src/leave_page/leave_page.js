import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { getDataURLFromFile } from "@web/core/utils/urls";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { WarningDialog } from "@web/core/errors/error_dialogs";
import { Component, onWillStart, useRef, useState } from "@odoo/owl";

const { DateTime } = luxon;
const MODEL = "ft.erp.leave";

// The ERP's answers are messages for the user, not server errors.
for (const name of ["ErpRefused", "ErpUnavailable"]) {
    registry
        .category("error_dialogs")
        .add(`odoo.addons.ft_erp_integration.models.erp_client.${name}`, WarningDialog);
}

// Same limits as the server.
const FILE_TYPES = ["pdf", "png", "jpg", "jpeg", "doc", "docx"];
const MAX_FILES = 5;
const MAX_BYTES = 10 * 1024 * 1024;

const day = (iso) => DateTime.fromISO(iso);
const clock = (hours) => {
    const minutes = Math.round((hours || 0) * 60);
    return `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
};
const hours = (text) => {
    const [h, m] = (text || "0:0").split(":").map(Number);
    return h + (m || 0) / 60;
};

export class LeavePage extends Component {
    static template = "ft_erp_integration.LeavePage";
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.dialog = useService("dialog");
        this.formRef = useRef("form");
        const params = this.props.action.params || {};
        this.state = useState({
            page: null, view: params.view || "me", busy: false, showAll: false, refusing: null, reason: "", form: {},
            team: null, teamSearch: "", teamYear: "", teamState: "", teamShown: 50,
        });
        onWillStart(async () => {
            this.state.page = await this.orm.call(MODEL, "get_page", []);
            this.resetForm();
            if (this.state.view === "history") {
                await this.openTeam();
            }
        });
    }

    // ---- form
    get type() {
        return this.state.page.types.find((t) => t.id === this.state.form.type_id);
    }
    get oneDay() {
        return this.state.form.date_from === this.state.form.date_to;
    }
    get types() {
        // Those with a balance first; the half-day ones ahead, so the choice shows at once.
        const half = (t) => t.unit === "half_day";
        return [...this.state.page.types].sort((a, b) => b.limited - a.limited || half(b) - half(a));
    }
    get session() {
        const { from_period, to_period } = this.state.form;
        return from_period === to_period ? from_period : "full";
    }

    resetForm() {
        const today = this.state.page.today;
        this.state.form = {
            id: false, type_id: this.types[0]?.id || false, date_from: today, date_to: today,
            from_period: "am", to_period: "pm", hour_from: "09:00", hour_to: "10:00", reason: "", documents: [],
        };
    }

    selectType(type) {
        this.state.form.type_id = type.id;
        if (type.unit !== "half_day") {
            Object.assign(this.state.form, { from_period: "am", to_period: "pm" });
        }
        if (type.unit === "hour") {
            this.state.form.date_to = this.state.form.date_from;
        }
    }

    setDate(field, value) {
        if (!value) {
            return;
        }
        const form = this.state.form;
        form[field] = value;
        if (form.date_to < form.date_from || this.type?.unit === "hour") {
            form.date_to = form.date_from = value;
        }
        // A single day cannot start in the afternoon and end after the forenoon.
        if (this.oneDay && form.from_period === "pm" && form.to_period === "am") {
            Object.assign(form, { from_period: "am", to_period: "pm" });
        }
    }

    setSession(value) {
        const periods = { full: ["am", "pm"], am: ["am", "am"], pm: ["pm", "pm"] }[value];
        Object.assign(this.state.form, { from_period: periods[0], to_period: periods[1] });
    }

    get formSummary() {
        return this.type ? this.when({ ...this.values(), unit: this.type.unit }) : "";
    }

    values() {
        const form = this.state.form;
        return {
            type_id: form.type_id, date_from: form.date_from, date_to: form.date_to,
            from_period: form.from_period, to_period: form.to_period,
            hour_from: hours(form.hour_from), hour_to: hours(form.hour_to), reason: form.reason,
        };
    }

    // ---- documents: {id, name, size} already sent, {name, size, data} new
    async addFiles(ev) {
        const files = [...ev.target.files];
        ev.target.value = ""; // so the same file can be picked again
        const form = this.state.form;
        const warn = (message) => this.notification.add(message, { type: "warning" });
        for (const file of files) {
            const size = form.documents.reduce((sum, doc) => sum + doc.size, file.size);
            if (!FILE_TYPES.includes(file.name.split(".").pop().toLowerCase())) {
                warn(_t("%s: attach PDF, JPG, PNG or Word files only.", file.name));
            } else if (!file.size) {
                warn(_t("%s is empty.", file.name));
            } else if (form.documents.length >= MAX_FILES || size > MAX_BYTES) {
                warn(_t("Attach at most 5 files, 10 MB in all."));
            } else {
                const doc = { name: file.name, size: file.size, data: "" };
                form.documents.push(doc);
                try {
                    const data = (await getDataURLFromFile(file)).split(",")[1];
                    form.documents.find((d) => d.name === doc.name && !d.id && !d.data).data = data;
                } catch {
                    form.documents = form.documents.filter((d) => d.id || d.data);
                    warn(_t("%s could not be read.", file.name));
                }
            }
        }
    }
    removeFile(doc) {
        this.state.form.documents = this.state.form.documents.filter((d) => d !== doc);
    }
    documents() {
        const docs = this.state.form.documents;
        return {
            keep: docs.filter((d) => d.id).map((d) => d.id),
            new: docs.filter((d) => !d.id).map(({ name, data }) => ({ name, data })),
        };
    }

    async run(callback) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            return await callback();
        } catch (error) {
            if (!error.data?.message) {
                throw error;
            }
            this.notification.add(error.data.message, { type: "danger", sticky: true });
        } finally {
            this.state.busy = false;
        }
    }

    submit() {
        return this.run(async () => {
            const { id } = this.state.form;
            const result = await this.orm.call(MODEL, "page_submit", [this.values(), id, this.documents()]);
            this.state.page = result.page;
            this.resetForm();
            if (result.state === "queued") {
                this.notification.add(_t("The ERP is not reachable now. Your request is saved and will be sent automatically."), { type: "warning" });
            } else {
                this.notification.add(_t("Your request was sent for approval."), { type: "success" });
            }
        });
    }

    change(leave) {
        const { id, type_id, date_from, date_to, from_period, to_period, reason } = leave;
        this.state.form = {
            id, type_id, date_from, date_to, from_period, to_period, reason,
            hour_from: clock(leave.hour_from), hour_to: clock(leave.hour_to),
            documents: leave.documents.map((doc) => ({ ...doc })),
        };
        this.formRef.el?.scrollIntoView({ behavior: "smooth" });
    }

    cancel(leave) {
        this.dialog.add(ConfirmationDialog, {
            title: _t("Cancel this request?"),
            body: `${leave.type}: ${this.when(leave)}`,
            confirmLabel: _t("Cancel request"),
            cancelLabel: _t("Keep it"),
            confirm: () =>
                this.run(async () => {
                    this.state.page = await this.orm.call(MODEL, "page_cancel", [[leave.id]]);
                    if (this.state.form.id === leave.id) {
                        this.resetForm();
                    }
                }),
            cancel: () => {},
        });
    }

    // ---- approvals
    startRefuse(leave) {
        Object.assign(this.state, { refusing: leave.id, reason: "" });
    }

    decide(leave, decision) {
        return this.run(async () => {
            this.state.page = await this.orm.call(MODEL, "page_decide", [[leave.id], decision, this.state.reason]);
            Object.assign(this.state, { refusing: null, reason: "" });
            this.notification.add(decision === "approve" ? _t("Approved.") : _t("Refused."), { type: "success" });
        });
    }

    // ---- words
    number(value) {
        return String(Math.round((value || 0) * 100) / 100);
    }
    amount(value, unit) {
        const word = unit === "hours" ? (value === 1 ? _t("hour") : _t("hours")) : value === 1 ? _t("day") : _t("days");
        return `${this.number(value)} ${word}`;
    }
    label(iso) {
        return day(iso).toFormat("ccc d LLL yyyy");
    }
    when(leave) {
        const start = this.label(leave.date_from);
        const end = this.label(leave.date_to);
        if (leave.unit === "hour") {
            return _t("%(day)s, %(from)s to %(to)s", { day: start, from: clock(leave.hour_from), to: clock(leave.hour_to) });
        }
        const { from_period, to_period } = leave;
        if (leave.date_from === leave.date_to) {
            if (from_period === to_period) {
                return from_period === "am" ? _t("%s, forenoon", start) : _t("%s, afternoon", start);
            }
            return _t("%s, full day", start);
        }
        const from = from_period === "pm" ? _t("%s afternoon", start) : start;
        const to = to_period === "am" ? _t("%s forenoon", end) : end;
        return _t("%(from)s to %(to)s", { from, to });
    }
    // ---- team leave
    async openTeam() {
        this.state.view = "history";
        if (!this.state.team) {
            this.state.team = await this.orm.call(MODEL, "get_team_leave", []);
        }
    }
    get teamYears() {
        return [...new Set((this.state.team || []).map((l) => l.date_from.slice(0, 4)))].sort().reverse();
    }
    get teamFiltered() {
        const { teamSearch, teamYear, teamState } = this.state;
        const words = teamSearch.trim().toLowerCase();
        return (this.state.team || []).filter((l) =>
            (!words || (l.employee || "").toLowerCase().includes(words)) &&
            (!teamYear || l.date_from.startsWith(teamYear) || l.date_to.startsWith(teamYear)) &&
            (!teamState || (teamState === "pending" ? ["pending", "pending2", "queued"].includes(l.state) : l.state === teamState))
        );
    }
    setTeamFilter(field, value) {
        Object.assign(this.state, { [field]: value, teamShown: 50 });
    }

    // ---- holidays
    get holidayYears() {
        const years = [...new Set(this.state.page.holidays.map((h) => h.date_from.slice(0, 4)))].sort();
        return years.map((year) => ({ year, holidays: this.state.page.holidays.filter((h) => h.date_from.startsWith(year)) }));
    }
    holidayWhen(holiday) {
        const start = day(holiday.date_from).toFormat("ccc d LLL");
        return holiday.date_to > holiday.date_from ? `${start} to ${day(holiday.date_to).toFormat("ccc d LLL")}` : start;
    }

    get requests() {
        const { requests } = this.state.page;
        return this.state.showAll ? requests : requests.slice(0, 6);
    }
    dayNumber(leave) {
        return day(leave.date_from).toFormat("d");
    }
    monthName(leave) {
        return day(leave.date_from).toFormat("LLL");
    }
    initials(name) {
        return (name || "?").split(/\s+/).map((part) => part[0]).slice(0, 2).join("").toUpperCase();
    }
}

registry.category("actions").add("ft_erp_leave", LeavePage);
