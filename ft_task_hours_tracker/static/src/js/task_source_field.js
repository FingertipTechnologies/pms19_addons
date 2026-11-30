/** @odoo-module **/
import { registry } from "@web/core/registry";
import { SelectionField, selectionField } from "@web/views/fields/selection/selection_field";
export class TaskSourceField extends SelectionField {
    get options() {
        const allowed = ["user_story", "testing"].includes(this.props.record.data.task_type);
        return super.options.filter(([value]) => allowed || value !== "unplanned");
    }
    get string() {
        // Keep historical values readable without offering them as new choices.
        const value = this.props.record.data[this.props.name];
        return this.props.record.fields[this.props.name].selection.find(([key]) => key === value)?.[1] || "";
    }
}
registry.category("fields").add("ft_task_source", { ...selectionField, component: TaskSourceField });
