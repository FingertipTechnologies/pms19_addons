# -*- coding: utf-8 -*-
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class EmployeeAdvance(models.Model):
    _name = "employee.advance"
    _description = "Employee Advance"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "advance_date desc, id desc"
    _rec_name = "advance_number"

    advance_number = fields.Char(
        string="Advance Number", required=True, copy=False,
        readonly=True, default=lambda self: _('New'))
    employee = fields.Many2one(
        'hr.employee', string="Employee", required=True, tracking=True)
    advance_date = fields.Date(
        string="Advance Date", required=True, tracking=True)
    advance_amount = fields.Monetary(
        string="Advance Amount", required=True, tracking=True)
    purpose = fields.Text(string="Purpose", required=True)

    # Many advances, many claims. Adjusted Amount is what the linked claims
    # actually consume from this advance using FIFO allocation (oldest
    # advance first, rejected claims count nothing), capped at the advance;
    # the balance is what is still available for the employee's next claim.
    claim_ids = fields.Many2many(
        'employee.expense.claim',
        'employee_advance_expense_claim_rel',
        'advance_id',
        'claim_id',
        string="Related Expense Claims",
        help="Claims adjusted against this advance.")
    claim_count = fields.Integer(compute='_compute_balance')
    adjusted_amount = fields.Monetary(
        string="Adjusted Amount", compute='_compute_balance', store=True)
    balance_amount = fields.Monetary(
        string="Balance Amount", compute='_compute_balance', store=True,
        tracking=True)
    status = fields.Selection(
        selection=[
            ('open', 'Open'),
            ('partially_adjusted', 'Partially Adjusted'),
            ('closed', 'Closed'),
        ],
        string="Status", compute='_compute_balance', store=True,
        tracking=True)

    currency_id = fields.Many2one(
        'res.currency', string='Currency',
        default=lambda self: self.env.company.currency_id)
    company_id = fields.Many2one(
        'res.company', string='Company',
        default=lambda self: self.env.company)

    _advance_number_uniq = models.Constraint(
        "unique(advance_number, company_id)",
        "Advance number must be unique per company.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('advance_number', _('New')) == _('New'):
                vals['advance_number'] = self.env[
                    'ir.sequence'].next_by_code(
                    'pms.employee.advance') or _('New')
        return super().create(vals_list)

    @api.depends(
        'claim_ids.advance_used',
        'claim_ids.advance_ids',
        'claim_ids.claim_date',
        'advance_amount',
        'advance_date',
    )
    def _compute_balance(self):
        # Expand connected component of advances <-> claims so multi-advance
        # claims always allocate FIFO consistently without double-counting.
        all_advances = self
        all_claims = self.env['employee.expense.claim']
        frontier = self
        while frontier:
            claims = frontier.mapped('claim_ids')
            new_advances = claims.mapped('advance_ids') - all_advances
            all_claims |= claims
            all_advances |= new_advances
            frontier = new_advances
        remaining = {adv.id: adv.advance_amount or 0.0 for adv in all_advances}
        used_by_adv = {adv.id: 0.0 for adv in all_advances}

        today = fields.Date.context_today(self)
        for claim in all_claims.sorted(
                key=lambda c: (c.claim_date or today, c.id or 0)):
            to_allocate = claim.advance_used or 0.0
            if to_allocate <= 0:
                continue
            linked = claim.advance_ids.sorted(
                key=lambda a: (a.advance_date or today, a.id or 0))
            for adv in linked:
                avail = remaining.get(adv.id, 0.0)
                if avail <= 0 or to_allocate <= 0:
                    continue
                take = min(avail, to_allocate)
                used_by_adv[adv.id] += take
                remaining[adv.id] = avail - take
                to_allocate -= take

        for rec in self:
            advance = rec.advance_amount or 0.0
            rec.claim_count = len(rec.claim_ids)
            rec.adjusted_amount = min(used_by_adv.get(rec.id, 0.0), advance)
            rec.balance_amount = advance - rec.adjusted_amount
            if advance and rec.balance_amount <= 0:
                rec.status = 'closed'
            elif rec.adjusted_amount > 0:
                rec.status = 'partially_adjusted'
            else:
                rec.status = 'open'

    @api.constrains('claim_ids', 'employee')
    def _check_claims_employee(self):
        for rec in self:
            others = rec.claim_ids.filtered(lambda c: c.employee != rec.employee)
            if others:
                raise ValidationError(_(
                    "Claim(s) %s belong to another employee and cannot be "
                    "adjusted against this advance.",
                    ', '.join(others.mapped('claim_number'))))
