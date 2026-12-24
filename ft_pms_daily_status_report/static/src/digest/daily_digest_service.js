/** @odoo-module **/

import { _t } from "@web/core/l10n/translation";
import { browser } from "@web/core/browser/browser";
import { reactive } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";

const LOG_MODEL = "ft.pms.daily.report.log";

function storageKey() {
    return `ft_daily_digest_dismissed_${user.userId || 0}`;
}

function isHomepageRoute() {
    // Support custom backend root prefixes from ta_remove_odoo_url (e.g. /fingertip)
    // as well as standard /odoo and /web; deep links have >= 2 path segments.
    const segments = (window.location.pathname || "").split("/").filter(Boolean);
    if (segments.length > 1) {
        return false;
    }
    const searchParams = new URLSearchParams(window.location.search || "");
    const hashParams = new URLSearchParams((window.location.hash || "").replace(/^#/, ""));
    for (const key of ["action", "menu_id", "model", "id", "resId"]) {
        if (searchParams.get(key) || hashParams.get(key)) {
            return false;
        }
    }
    return true;
}

function emptyDigest() {
    return {
        loaded: false,
        isOpen: false,
        reportDate: "",
        dateLabel: "",
        userName: "",
        categories: [],
        counts: { total: 0, sent: 0, queued: 0, failed: 0 },
        reports: [],
        loadingPreview: false,
        preview: null,
        previewTarget: null,
        previewError: "",
    };
}

export const dailyDigestService = {
    dependencies: ["orm"],

    start(...args) {
        const [, { orm }] = args;
        const state = reactive(emptyDigest());

        function isDismissedToday(reportDate) {
            if (!reportDate) {
                return true;
            }
            try {
                return browser.localStorage.getItem(storageKey()) === reportDate;
            } catch {
                return false;
            }
        }

        function markDismissedToday() {
            if (!state.reportDate) {
                return;
            }
            try {
                browser.localStorage.setItem(storageKey(), state.reportDate);
            } catch {
                // Ignore storage quota / privacy mode errors.
            }
        }

        async function refresh(autoOpen = false) {
            try {
                const data = await orm.call(LOG_MODEL, "get_user_daily_digest", []);
                state.reportDate = data?.report_date || "";
                state.dateLabel = data?.date_label || "";
                state.userName = data?.user_name || "";
                state.categories = Array.isArray(data?.categories) ? data.categories : [];
                state.counts = data?.counts || { total: 0, sent: 0, queued: 0, failed: 0 };
                state.reports = Array.isArray(data?.reports) ? data.reports : [];
                state.loaded = true;
                if (
                    autoOpen &&
                    isHomepageRoute() &&
                    state.reports.length > 0 &&
                    !isDismissedToday(state.reportDate)
                ) {
                    state.isOpen = true;
                }
            } catch (err) {
                // Never block WebClient startup if digest lookup fails.
                console.warn("ft_pms_daily_status_report: could not load daily digest", err);
                state.loaded = true;
            }
        }

        function open() {
            if (!state.reports.length) {
                return;
            }
            state.preview = null;
            state.previewTarget = null;
            state.previewError = "";
            state.loadingPreview = false;
            state.isOpen = true;
            refresh(false);
        }

        function dismiss() {
            markDismissedToday();
            state.isOpen = false;
            state.preview = null;
            state.previewTarget = null;
            state.previewError = "";
            state.loadingPreview = false;
        }

        function closePreview() {
            state.preview = null;
            state.previewTarget = null;
            state.previewError = "";
            state.loadingPreview = false;
        }

        async function openPreview(report) {
            if (!report || !report.id) {
                return;
            }
            state.previewTarget = report;
            state.preview = null;
            state.previewError = "";
            state.loadingPreview = true;
            try {
                const result = await orm.call(LOG_MODEL, "get_user_daily_digest_preview", [
                    report.id,
                ]);
                if (state.previewTarget && state.previewTarget.id === report.id) {
                    state.preview = result;
                }
            } catch (err) {
                if (state.previewTarget && state.previewTarget.id === report.id) {
                    state.previewError =
                        err?.data?.message ||
                        err?.message ||
                        _t("Could not load the mail preview for this report.");
                }
            } finally {
                if (state.previewTarget && state.previewTarget.id === report.id) {
                    state.loadingPreview = false;
                }
            }
        }

        refresh(true);

        return {
            state,
            refresh,
            open,
            dismiss,
            openPreview,
            closePreview,
        };
    },
};

registry.category("services").add("ft_daily_digest", dailyDigestService);
