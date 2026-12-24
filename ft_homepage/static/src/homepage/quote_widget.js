/** @odoo-module **/

import { Component, onWillStart, useState, markup } from "@odoo/owl";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import { AppsMenu } from "@web_responsive/components/apps_menu/apps_menu.esm";

// The footer shows at most this many media posts. The server refuses to
// activate a fifth (ft.quote.announcement.MAX_ACTIVE_MEDIA), so this is a
// backstop for data that predates that rule rather than the rule itself —
// keep the two numbers in step.
const MAX_FOOTER_POSTS = 4;

/**
 * Shared data and helpers for the two Homepage widgets.
 *
 * The split is by CONTENT TYPE, not by `kind`: every text entry goes to the
 * panel beside the app icons whether it was recorded as a Quote, an
 * Announcement or an Org-wide Update, and every media entry goes to the
 * footer. Routing on `kind` used to send a text Quote to the footer marquee
 * and a text Announcement to the panel, so where a quote appeared depended on
 * a dropdown the author had no reason to connect with placement.
 *
 * They are two components rendered in two places over the same set of records
 * rather than one component owning both, because the panel and the footer sit
 * at different points in web_responsive's template.
 */
class FtHomepageContent extends Component {
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.state = useState({ items: [], loaded: false });

        onWillStart(async () => {
            try {
                const items = await this.orm.call(
                    "ft.quote.announcement",
                    "get_homepage_content",
                    []
                );
                if (Array.isArray(items)) {
                    for (const item of items) {
                        if (item.content_type === "text" && item.text_content) {
                            item.text_content_html = markup(item.text_content);
                        }
                    }
                    this.state.items = items;
                } else {
                    this.state.items = [];
                }
            } catch (e) {
                // Never let these widgets break the Homepage for any user.
                console.warn("ft_homepage: could not load quote/announcement", e);
                this.state.items = [];
            }
            this.state.loaded = true;
        });
    }

    /**
     * Every text entry, for the panel beside the app icons — regardless of
     * whether it is a Quote, an Announcement or an Org-wide Update.
     */
    get panelItems() {
        return this.state.items.filter((item) => item.content_type === "text");
    }

    /** Image/video/social entries — the cards in the footer, max 4. */
    get posts() {
        return this.state.items
            .filter((item) => item.content_type !== "text")
            .slice(0, MAX_FOOTER_POSTS);
    }

    /**
     * Inline size for a social embed, from the height/width the platform put
     * in its own embed code for that post. The frame is never wider than the
     * platform measured it for, so the post inside is laid out exactly as
     * measured and its full height, Like / Comment / Share bar included, fits
     * without an inner scrollbar. A plain URL has no size: the stylesheet's
     * per-platform default height applies.
     */
    socialFrameStyle(item) {
        const parts = [];
        if (item.social_embed_height) {
            parts.push(`height: ${item.social_embed_height}px`);
        }
        if (item.social_embed_width) {
            parts.push(`max-width: ${item.social_embed_width}px`);
        }
        return parts.length ? parts.join("; ") : undefined;
    }

    /** Platform share dialog for the post under the action bar. */
    shareUrl(item) {
        const url = encodeURIComponent(item.social_post_url || "");
        if (item.social_platform === "facebook") {
            return `https://www.facebook.com/sharer/sharer.php?u=${url}`;
        }
        return `https://www.linkedin.com/sharing/share-offsite/?url=${url}`;
    }

    isYoutube(item) {
        const url = item.video_url;
        return !!url && (url.includes("youtube.com") || url.includes("youtu.be"));
    }

    youtubeEmbedUrl(item) {
        const url = item.video_url;
        let videoId = "";
        if (url.includes("youtu.be/")) {
            videoId = url.split("youtu.be/")[1];
        } else if (url.includes("v=")) {
            videoId = url.split("v=")[1];
        }
        videoId = videoId ? videoId.split("&")[0].split("?")[0] : "";
        // autoplay=1 starts the video immediately; browsers only allow
        // autoplay when muted (mute=1). loop needs the playlist param.
        return `https://www.youtube.com/embed/${videoId}?autoplay=1&mute=1&loop=1&playlist=${videoId}`;
    }
}

/** Quotes/posts row, rendered as the Homepage footer. */
export class FtQuoteWidget extends FtHomepageContent {
    static template = "ft_homepage.QuoteWidget";
}

/** Announcements panel, rendered to the right of the app icons grid. */
export class FtAnnouncementsPanel extends FtHomepageContent {
    static template = "ft_homepage.AnnouncementsPanel";
}

function isHomepageRootRoute() {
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

// Register both as child components of web_responsive's AppsMenu so they can
// be rendered inside its template (see quote_widget.xml).
patch(AppsMenu, {
    components: { ...AppsMenu.components, FtQuoteWidget, FtAnnouncementsPanel },
});

// Odoo 19 uses path-based URLs (/odoo/project/123) without a legacy `menu_id`
// param, so web_responsive's `menuId === 0` check opens the Homepage before
// the target record finishes loading. Keep AppsMenu closed on deep links.
patch(AppsMenu.prototype, {
    setup() {
        super.setup();
        if (this.state && this.state.open && !isHomepageRootRoute()) {
            this.state.open = false;
        }
    },
});
