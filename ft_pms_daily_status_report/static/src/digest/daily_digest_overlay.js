/** @odoo-module **/

import { Component, onMounted, onWillUnmount, useEffect, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

export class DailyDigestOverlay extends Component {
    static template = "ft_pms_daily_status_report.DailyDigestOverlay";
    static props = {};

    setup() {
        this.digest = useService("ft_daily_digest");
        this.state = useState(this.digest.state);
        this.ui = useState({ topOffset: 46 });

        this._updateTopOffset = () => {
            const navbar = document.querySelector(".o_main_navbar");
            if (navbar) {
                const bottom = Math.round(navbar.getBoundingClientRect().bottom);
                this.ui.topOffset = bottom > 0 ? bottom : 46;
            }
        };

        this._onKeyDown = (ev) => {
            if (!this.state.isOpen || ev.key !== "Escape") {
                return;
            }
            ev.preventDefault();
            ev.stopPropagation();
            if (this.state.previewTarget) {
                this.digest.closePreview();
                return;
            }
            this.digest.dismiss();
        };

        onMounted(() => {
            this._updateTopOffset();
            window.addEventListener("resize", this._updateTopOffset);
            window.addEventListener("keydown", this._onKeyDown, true);
        });

        onWillUnmount(() => {
            window.removeEventListener("resize", this._updateTopOffset);
            window.removeEventListener("keydown", this._onKeyDown, true);
        });

        useEffect(
            (isOpen) => {
                if (isOpen) {
                    this._updateTopOffset();
                }
            },
            () => [this.state.isOpen]
        );
    }

    get groupedSections() {
        const byCat = new Map();
        for (const cat of this.state.categories) {
            byCat.set(cat, []);
        }
        for (const report of this.state.reports) {
            const cat = report.category || "Other";
            if (!byCat.has(cat)) {
                byCat.set(cat, []);
            }
            byCat.get(cat).push(report);
        }
        const sections = [];
        for (const [title, items] of byCat.entries()) {
            if (items.length) {
                sections.push({ title, items });
            }
        }
        return sections;
    }

    get isPreviewMode() {
        return Boolean(this.state.previewTarget);
    }

    get previewSrcDoc() {
        const bodyHtml = this.state.preview?.body_html || "";
        if (!bodyHtml) {
            return "";
        }
        return [
            "<!DOCTYPE html>",
            "<html>",
            "<head>",
            '<meta charset="utf-8" />',
            '<base target="_blank" />',
            "<style>",
            "html, body { margin: 0; padding: 0; background: #ffffff; }",
            "body { padding: 18px 22px; font-family: Verdana, 'DejaVu Sans', Geneva, Arial, sans-serif; color: #1f2933; }",
            "table { max-width: 100%; }",
            "</style>",
            "</head>",
            `<body>${bodyHtml}</body>`,
            "</html>",
        ].join("");
    }

    badgeClass(state) {
        if (state === "sent") {
            return "ft_digest_badge ft_digest_badge--sent";
        }
        if (state === "failed") {
            return "ft_digest_badge ft_digest_badge--failed";
        }
        return "ft_digest_badge ft_digest_badge--queued";
    }

    countBadgeLabel(report) {
        if (report.report_type === "implementation" && report.implementation_count > 0) {
            return `${report.implementation_count} live projects`;
        }
        if (report.report_type === "support" && report.amc_task_count > 0) {
            return `${report.amc_task_count} open AMC tasks`;
        }
        return "";
    }

    onSelectReport(report) {
        this.digest.openPreview(report);
    }

    onBackToDigest() {
        this.digest.closePreview();
    }

    onDismiss() {
        this.digest.dismiss();
    }
}

registry
    .category("main_components")
    .add("ft_pms_daily_status_report.DailyDigestOverlay", { Component: DailyDigestOverlay });
