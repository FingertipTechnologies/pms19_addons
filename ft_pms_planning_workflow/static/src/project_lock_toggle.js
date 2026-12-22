/** @odoo-module **/
import { Component, useState, xml } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { CheckBox } from "@web/core/checkbox/checkbox";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { _t } from "@web/core/l10n/translation";

export class ProjectLockToggle extends Component {
    static props = { ...standardFieldProps };
    static components = { CheckBox };
    static template = xml`
        <CheckBox t-key="state.key" value="props.record.data[props.name]"
            disabled="state.busy || !props.record.resId || !props.record.data.pwf_can_manage_lock"
            className="'o_field_boolean o_boolean_toggle form-switch'"
            onChange.bind="onChange">&#8203;</CheckBox>`;
    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.state = useState({ busy: false, key: 0 });
    }
    async onChange(locked) {
        if (this.state.busy || !this.props.record.resId || !this.props.record.data.pwf_can_manage_lock) return;
        this.state.busy = true;
        try {
            if (await this.props.record.isDirty()) {
                this.notification.add(_t("Save or discard your project changes before changing the lock."), { type: "warning" });
                return;
            }
            const message = await this.orm.call("project.project", locked ? "action_pwf_lock_project" : "action_pwf_unlock_project", [[this.props.record.resId]]);
            this.notification.add(message, { type: "success" });
            await this.props.record.load();
        } finally {
            this.state.busy = false;
            this.state.key++; // draw the saved status again: show the server-confirmed status
        }
    }
}
registry.category("fields").add("pwf_project_lock_toggle", {
    component: ProjectLockToggle,
    supportedTypes: ["boolean"],
});
