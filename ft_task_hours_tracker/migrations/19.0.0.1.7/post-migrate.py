def migrate(cr, version):
    """Time entries logged before Task Type was captured: show the type of
    their task. The Task Status at that time is not known and stays empty
    (the current status would be wrong for entries of a finished task)."""
    cr.execute("""
        UPDATE account_analytic_line l
           SET ft_entry_task_type = t.task_type
          FROM project_task t
         WHERE l.task_id = t.id
           AND l.ft_entry_task_type IS NULL
           AND t.task_type IS NOT NULL
    """)
