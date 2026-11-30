def migrate(cr, version):
    """One consolidated e-mail per report type and day: the log is no longer
    unique per recipient."""
    cr.execute("""
        ALTER TABLE ft_pms_daily_report_log
        DROP CONSTRAINT IF EXISTS ft_pms_daily_report_log_unique_user_date
    """)
