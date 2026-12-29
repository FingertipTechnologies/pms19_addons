"""19.0.1.7.0: an expense claim can adjust multiple advances.

employee.expense.claim.advance_id (Many2one) is replaced by advance_ids
(Many2many via employee_advance_expense_claim_rel). Copy existing links
into the relation table and recompute advances' adjusted / balance / status.
"""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    cr.execute("""
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'employee_expense_claim' AND column_name = 'advance_id'
    """)
    if cr.fetchone():
        cr.execute("""
            INSERT INTO employee_advance_expense_claim_rel (claim_id, advance_id)
            SELECT id, advance_id
              FROM employee_expense_claim
             WHERE advance_id IS NOT NULL
            ON CONFLICT DO NOTHING
        """)
    env = api.Environment(cr, SUPERUSER_ID, {})
    Advance = env['employee.advance']
    advances = Advance.search([])
    for fname in ('adjusted_amount', 'balance_amount', 'status'):
        env.add_to_compute(Advance._fields[fname], advances)
    env.flush_all()
