DAILY_STAGES = ('discussion', 'qualified', 'demo', 'estimation', 'proposition',
                'proposal', 'negotiation')
WEEKLY_STAGES = ('cold', 'nurture', 'lost')


def post_init_hook(env):
    """Pre-fill the follow-up frequency of the CRM stages and account
    statuses from their names; both stay editable afterwards."""
    for stage in env['crm.stage'].search([('ft_followup_frequency', '=', 'none')]):
        name = (stage.name or '').strip().lower()
        if name in DAILY_STAGES:
            stage.ft_followup_frequency = 'daily'
        elif name in WEEKLY_STAGES:
            stage.ft_followup_frequency = 'weekly'
    Status = env['res.partner.account.status'].with_context(active_test=False)
    for status in Status.search([('ft_followup_frequency', '=', 'none')]):
        name = (status.name or '').strip().lower()
        if name == 'working':
            status.ft_followup_frequency = 'weekly_no_opp'
        elif name == 'customer':
            status.ft_followup_frequency = 'weekly'
