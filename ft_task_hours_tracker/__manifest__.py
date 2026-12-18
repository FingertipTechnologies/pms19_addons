{
    'name': 'FT Task Hours Tracker',
    # Bumped off 18.0.0.0.0, where it had sat since the module was first added,
    # through every commit that introduced a new stored field. Odoo compares the
    # installed version against this one, so an unchanged version means a
    # database that already has the module never gains the new columns:
    # ft_project_stage_id (added in d7a9431 and referenced by the task list view)
    # has no column on any database that was not manually updated, and selecting
    # it raises UndefinedColumn. Bump this whenever a stored field is added here.
    # 18.0.0.0.2 adds the stored ft_is_trainee flag on account.analytic.line,
    # which powers the "Trainees" option in the Timesheets Group By menu.
    # 18.0.0.0.3 re-runs that flag's backfill: 18.0.0.0.2 shipped before any
    # employee had been mapped to a Trainee job position, so it had nothing to
    # flag and the grouping read zero.
    # 18.0.0.0.4 replaces that boolean with ft_trainee_id, so grouping lists
    # each trainee by name instead of Yes/No.
    # 18.0.0.0.5 claims an employee's past time for the Trainee group the
    # moment HR gives them a Trainee job position, instead of it needing a
    # manual backfill each time.
    # 18.0.0.0.6 drops the "None" bucket when grouping by Trainee — it held
    # everybody who is not a trainee, so it dominated both the group list and
    # the total hours.
    # 18.0.0.0.7 makes the 18.0.0.0.5 hook actually fire. Its backfill reads
    # hr_employee.job_id in raw SQL, which the ORM had not yet flushed when
    # hr.employee.write called it, so every catch-up stamped zero lines and a
    # trainee's history only appeared if an upgrade happened to sweep it. The
    # sweep is re-run here for anyone mapped while that was broken.
    # 19.0.0.0.11 reduces the project Dates group to Start Date and End Date
    # for AMC and General projects, which have no delivery milestones. Fields
    # are hidden, never cleared.
    # 19.0.0.0.12 refuses timesheet entry on a task whose Deadline has already
    # passed, alongside the existing completed-task and task-required guards.
    # 19.0.0.0.14 reverses 19.0.0.0.12: the past-deadline guard is removed and
    # time can be logged on an overdue task again. Only that rule goes — the
    # completed-task and task-required guards are untouched, and Deadline
    # Changes is still counted on the task, so a slipped deadline stays visible
    # without blocking the hours.
    # 19.0.0.0.15 stops the task list rendering "Created On" twice. The
    # inherited project.project_task_view_tree_main_base already declares
    # create_date, so adding a second <field name="create_date"> appended a
    # duplicate column instead of replacing it; it is moved and re-attributed
    # now, leaving one column.
    # 19.0.0.0.16 keeps the task form tidy after ft_sprint_management turned
    # Sprints into Weeks: the Week's start and end dates are moved along with
    # the Week field itself, instead of being left behind next to Assignees.
    # 19.0.0.0.17 drops view_project_form_inherit_task_fields. It added the
    # Estimated and Actual Hours columns to the list inside the project's Tasks
    # tab; ft_sprint_management has replaced that list with the week board, so
    # its anchor is gone and both figures are on the cards instead.
    # 19.0.0.1.0 marks the Dates group required on a NEW project, matching
    # bt_project_customization's _ft_check_creation_dates. The milestones
    # also carry the Implementation test, or AMC and General would be
    # refused over fields their own form does not show.
    # 19.0.0.1.1 adds the non-stored Age (Days) column on tasks, a daily cron
    # that moves tasks more than 30 days past their Deadline to the project's
    # Completed stage, and refuses new timesheet lines on such tasks.
    # 19.0.0.1.2 lets time be entered again once such a task is reopened: the
    # deadline-based timesheet guard is removed (a task is blocked only while
    # it sits in Completed), and the new stored ft_auto_completed flag makes
    # the cron complete a task at most once, so a reopened task stays open.
    # The migration flags the tasks the cron had already completed.
    # 19.0.0.1.3 caps Internal/External Call tasks at 3:00 hours per person
    # per task, and only lets a task's assignees log time on it (Settings
    # administrators and superuser jobs exempt). No new fields.
    # 19.0.0.1.8 makes Task Status editable in the Timesheets list, so
    # selected entries can be moved to another status (e.g. Working) in bulk.
    'version': '19.0.0.1.8',
    'summary': 'project hours tracking',
    'category': 'Project',
    'author': 'Fingertip',
    'website': '',
    'depends': [
        'project',
        'hr_timesheet',
        'bt_project_customization',
        'qa_testapp',
        'ft_sprint_management',
    ],
    'assets': {'web.assets_backend': ['ft_task_hours_tracker/static/src/js/task_source_field.js']},
    'data': [
        'data/ir_cron_data.xml',
        'views/project_task_views.xml',
        'views/project_project_views.xml',
        'views/account_analytic_line_views.xml',
        'views/res_config_settings_views.xml',
    ],
'installable': True,
    'application': True,
    'auto_install': False,
    'license': 'LGPL-3',
}
