def migrate(cr, version):
    """Milestone billing left this module; its job is noupdate, so drop it here."""
    cr.execute("SELECT res_id FROM ir_model_data WHERE module = 'ft_erp_integration' AND name = 'cron_billing'")
    row = cr.fetchone()
    if row:
        cr.execute("DELETE FROM ir_cron WHERE id = %s", row)
        cr.execute("DELETE FROM ir_model_data WHERE module = 'ft_erp_integration' AND name = 'cron_billing'")
