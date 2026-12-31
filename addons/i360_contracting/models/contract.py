from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare


class Contract(models.Model):
    _name = 'i360.contract'
    _description = "Construction Contract"
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'date desc, id desc'
    _check_company_auto = True

    name = fields.Char("Contract", required=True, tracking=True)
    code = fields.Char("Reference", required=True, copy=False, tracking=True,
                       help="Used as the prefix of the claim numbers.")
    contract_type = fields.Selection(
        [('customer', "Customer contract"), ('subcontract', "Subcontract")],
        required=True, default='customer')
    state = fields.Selection(
        [('draft', "Draft"), ('open', "In progress"), ('closed', "Closed")],
        default='draft', required=True, copy=False, tracking=True)
    company_id = fields.Many2one('res.company', required=True, index=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one('res.currency', required=True, default=lambda self: self.env.company.currency_id)
    partner_id = fields.Many2one('res.partner', "Customer / Subcontractor", required=True, check_company=True, tracking=True)
    project_id = fields.Many2one('project.project', required=True, check_company=True, tracking=True,
                                 domain="[('is_template', '=', False)]")
    date = fields.Date("Contract Date", default=fields.Date.context_today)
    user_id = fields.Many2one('res.users', "Contract Manager", default=lambda self: self.env.user)

    item_ids = fields.One2many('i360.contract.item', 'contract_id', "BOQ", copy=True)
    variation_ids = fields.One2many('i360.contract.variation', 'contract_id', "Variations")
    claim_ids = fields.One2many('i360.claim', 'contract_id', "Claims")
    claim_count = fields.Integer(compute='_compute_claim_count')

    tax_ids = fields.Many2many('account.tax', string="Taxes", check_company=True,
                               domain="[('company_id', '=', company_id)]")
    account_id = fields.Many2one('account.account', "Work Account", check_company=True,
                                 help="Revenue account of a customer contract, cost account of a subcontract.")
    advance_percent = fields.Float("Advance %", tracking=True)
    advance_amount = fields.Monetary(compute='_compute_amounts', store=True, help="Advance before tax.")
    advance_account_id = fields.Many2one('account.account', "Advance Account", check_company=True)
    advance_taxed = fields.Boolean("Tax on Advance", default=True,
                                   help="The advance invoice carries tax, so its recovery in each claim reduces the tax.")
    advance_booked = fields.Boolean("Advance Recorded Earlier", tracking=True,
                                    help="Tick when the advance was invoiced before this contract was entered here.")
    advance_move_id = fields.Many2one('account.move', "Advance Invoice", readonly=True, copy=False, ondelete='restrict')
    advance_recovered = fields.Monetary(compute='_compute_progress')
    retention_percent = fields.Float("Retention %", tracking=True)
    retention_account_id = fields.Many2one('account.account', "Retention Account", check_company=True)
    retention_taxed = fields.Boolean("Retention Reduces Tax",
                                     help="Off: tax is charged now on the full certified value, retention included.")
    retention_held = fields.Monetary(compute='_compute_progress')

    amount_original = fields.Monetary("Original Value", compute='_compute_amounts', store=True)
    amount_revised = fields.Monetary("Revised Value", compute='_compute_amounts', store=True)
    budget_total = fields.Monetary("Cost Budget", compute='_compute_amounts', store=True)
    amount_certified = fields.Monetary("Certified Value", compute='_compute_progress')
    progress = fields.Float("Progress", compute='_compute_progress')
    actual_cost = fields.Monetary("Actual Cost", compute='_compute_actual_cost', groups='project.group_project_manager',
                                  currency_field='company_currency_id',
                                  help="All costs on the project's analytic account: bills, site issues, hours and expenses.")
    company_currency_id = fields.Many2one(related='company_id.currency_id', string="Company Currency")

    _code_company_uniq = models.Constraint('UNIQUE(company_id, code)', "This contract reference already exists.")
    _percent_range = models.Constraint(
        'CHECK(advance_percent >= 0 AND advance_percent <= 100 AND retention_percent >= 0 AND retention_percent <= 100)',
        "Percentages must be between 0 and 100.")

    @api.depends('item_ids.amount_original', 'item_ids.amount_revised', 'item_ids.budget_cost', 'advance_percent')
    def _compute_amounts(self):
        for contract in self:
            contract.amount_original = sum(contract.item_ids.mapped('amount_original'))
            contract.amount_revised = sum(contract.item_ids.mapped('amount_revised'))
            contract.budget_total = sum(contract.item_ids.mapped('budget_cost'))
            contract.advance_amount = contract.currency_id.round(
                contract.amount_original * contract.advance_percent / 100)

    @api.depends('claim_ids.state', 'claim_ids.amount_work', 'item_ids.opening_qty', 'item_ids.rate', 'amount_revised')
    def _compute_progress(self):
        for contract in self:
            claims = contract.claim_ids.filtered(lambda c: c.state in ('certified', 'invoiced'))
            opening = sum(item.opening_qty * item.rate for item in contract.item_ids)
            contract.amount_certified = opening + sum(claims.mapped('amount_work'))
            contract.progress = contract.amount_certified / contract.amount_revised if contract.amount_revised else 0
            contract.advance_recovered = sum(claims.mapped('amount_advance'))
            contract.retention_held = sum(claims.mapped('amount_retention'))

    def _compute_actual_cost(self):
        for contract in self:
            account = contract.project_id.account_id
            contract.actual_cost = -sum(self.env['account.analytic.line'].sudo().search([
                (account.plan_id._column_name(), '=', account.id), ('amount', '<', 0),
                ('company_id', '=', contract.company_id.id),
            ]).mapped('amount')) if account else 0

    def _compute_claim_count(self):
        for contract in self:
            contract.claim_count = len(contract.claim_ids)

    @api.constrains('company_id', 'project_id')
    def _check_project_company(self):
        for contract in self:
            if contract.project_id.company_id != contract.company_id:
                raise ValidationError(_("The project must belong to %s.", contract.company_id.name))

    def write(self, vals):
        locked = {'company_id', 'currency_id', 'contract_type', 'partner_id', 'project_id'} & vals.keys()
        if locked and any(contract.claim_ids or contract.advance_move_id for contract in self):
            raise UserError(_("The company, currency, type, partner and project cannot change once the contract has claims."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_only_draft(self):
        if any(c.state != 'draft' or c.claim_ids or c.advance_move_id for c in self):
            raise UserError(_("Only a draft contract without claims can be deleted."))

    def action_open(self):
        for contract in self:
            if not contract.item_ids:
                raise UserError(_("Add the BOQ items first."))
            if not contract.account_id:
                raise UserError(_("Set the work account first."))
            if contract.advance_percent and not contract.advance_account_id:
                raise UserError(_("Set the advance account first."))
            if contract.retention_percent and not contract.retention_account_id:
                raise UserError(_("Set the retention account first."))
        self.state = 'open'

    def action_close(self):
        if any(c.claim_ids.filtered(lambda cl: cl.state in ('draft', 'submitted', 'certified')) for c in self):
            raise UserError(_("Invoice or cancel the open claims first."))
        self.state = 'closed'

    def action_reopen(self):
        self.filtered(lambda c: c.state == 'closed').state = 'open'

    def _move_type(self):
        self.ensure_one()
        return 'out_invoice' if self.contract_type == 'customer' else 'in_invoice'

    def _analytic_distribution(self):
        self.ensure_one()
        distribution = self.project_id._get_analytic_distribution()
        if not distribution:
            raise UserError(_("Project %s has no analytic account, so its cost cannot be followed.", self.project_id.display_name))
        return distribution

    def _lock_for_billing(self):
        """Serialize billing of a contract, so two users cannot bill the same quantity at once."""
        self.env.cr.execute('SELECT id FROM i360_contract WHERE id IN %s FOR UPDATE', [tuple(self.ids)])
        self.invalidate_recordset()

    def _check_billing_rights(self):
        if not self.env.user.has_group('account.group_account_invoice'):
            raise UserError(_("Only the invoicing team can create the invoice."))

    def action_create_advance_invoice(self):
        self.ensure_one()
        self._check_billing_rights()
        self._lock_for_billing()
        if self.state != 'open' or not self.advance_amount:
            raise UserError(_("Open a contract that has an advance percentage first."))
        if self.advance_booked or self.advance_move_id.filtered(lambda m: not m._i360_is_void()):
            raise UserError(_("The advance of this contract is already recorded."))
        self.advance_move_id = self.env['account.move'].with_company(self.company_id).create({
            'move_type': self._move_type(),
            'company_id': self.company_id.id,
            'partner_id': self.partner_id.id,
            'currency_id': self.currency_id.id,
            'invoice_origin': self.code,
            'invoice_line_ids': [(0, 0, {
                'name': _("Advance %(percent)s%% - %(contract)s", percent=self.advance_percent, contract=self.name),
                'quantity': 1,
                'price_unit': self.advance_amount,
                'account_id': self.advance_account_id.id,
                'tax_ids': [(6, 0, self.tax_ids.ids if self.advance_taxed else [])],
            })],
        })
        return self.action_view_advance()

    def action_view_advance(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'account.move', 'view_mode': 'form',
                'res_id': self.advance_move_id.id}

    def action_new_claim(self):
        self.ensure_one()
        claim = self.env['i360.claim'].create({'contract_id': self.id})
        return {'type': 'ir.actions.act_window', 'res_model': 'i360.claim', 'view_mode': 'form', 'res_id': claim.id}

    def action_view_claims(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _("Claims"), 'res_model': 'i360.claim',
                'view_mode': 'list,form', 'domain': [('contract_id', '=', self.id)], 'context': {'create': False}}

    def action_view_costs(self):
        self.ensure_one()
        account = self.project_id.account_id
        return {'type': 'ir.actions.act_window', 'name': _("Project Costs"), 'res_model': 'account.analytic.line',
                'view_mode': 'list,pivot',
                'domain': [(account.plan_id._column_name(), '=', account.id), ('amount', '<', 0)] if account else [(0, '=', 1)]}


class ContractItem(models.Model):
    _name = 'i360.contract.item'
    _description = "BOQ Item"
    _order = 'contract_id, sequence, id'
    _rec_name = 'code'

    contract_id = fields.Many2one('i360.contract', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='contract_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='contract_id.currency_id')
    sequence = fields.Integer(default=10)
    code = fields.Char("Item No.", required=True)
    name = fields.Text("Description", required=True)
    uom_id = fields.Many2one('uom.uom', "Unit")
    quantity = fields.Float("Contract Qty", digits='Product Unit', required=True)
    rate = fields.Monetary(required=True)
    budget_cost = fields.Monetary("Cost Budget")
    opening_qty = fields.Float("Claimed Before", digits='Product Unit',
                               help="Quantity already claimed before the contract was entered here.")
    variation_ids = fields.One2many('i360.contract.variation', 'item_id')
    variation_qty = fields.Float("Variations", digits='Product Unit', compute='_compute_quantities', store=True)
    revised_qty = fields.Float("Revised Qty", digits='Product Unit', compute='_compute_quantities', store=True)
    amount_original = fields.Monetary("Original Value", compute='_compute_quantities', store=True)
    amount_revised = fields.Monetary("Value", compute='_compute_quantities', store=True)
    certified_qty = fields.Float("Certified to Date", digits='Product Unit', compute='_compute_certified')
    remaining_qty = fields.Float("Still to Certify", digits='Product Unit', compute='_compute_certified')
    claim_line_ids = fields.One2many('i360.claim.line', 'item_id')

    _code_uniq = models.Constraint('UNIQUE(contract_id, code)', "This item number is already in the BOQ.")
    _positive = models.Constraint('CHECK(quantity >= 0 AND rate >= 0 AND opening_qty >= 0 AND budget_cost >= 0)',
                                  "Quantities, rates and budgets cannot be negative.")

    @api.depends('quantity', 'rate', 'variation_ids.quantity', 'variation_ids.state')
    def _compute_quantities(self):
        for item in self:
            item.variation_qty = sum(item.variation_ids.filtered(lambda v: v.state == 'approved').mapped('quantity'))
            item.revised_qty = item.quantity + item.variation_qty
            item.amount_original = item.currency_id.round(item.quantity * item.rate) if item.currency_id else item.quantity * item.rate
            item.amount_revised = item.currency_id.round(item.revised_qty * item.rate) if item.currency_id else item.revised_qty * item.rate

    @api.depends('opening_qty', 'revised_qty', 'claim_line_ids.qty_due', 'claim_line_ids.claim_id.state')
    def _compute_certified(self):
        for item in self:
            lines = item.claim_line_ids.filtered(lambda line: line.claim_id.state in ('certified', 'invoiced'))
            item.certified_qty = item.opening_qty + sum(lines.mapped('qty_due'))
            item.remaining_qty = item.revised_qty - item.certified_qty

    @api.constrains('opening_qty', 'quantity')
    def _check_opening(self):
        for item in self:
            if item._compare(item.opening_qty, item.revised_qty) > 0:
                raise ValidationError(_("Item %s: the quantity claimed before is above the contract quantity.", item.code))

    def _compare(self, a, b):
        return float_compare(a, b, precision_digits=self.env['decimal.precision'].precision_get('Product Unit'))

    @api.model_create_multi
    def create(self, vals_list):
        items = super().create(vals_list)
        if any(item.contract_id.state == 'closed' for item in items):
            raise UserError(_("The contract is closed."))
        if any(item.contract_id.state == 'open' and item.quantity for item in items):
            raise UserError(_("The contract is in progress. Add the new item with a zero quantity, then approve a variation for it."))
        return items

    def write(self, vals):
        if {'quantity', 'rate', 'opening_qty', 'contract_id'} & vals.keys() and any(i.contract_id.state != 'draft' for i in self):
            raise UserError(_("The BOQ is fixed once the contract is in progress. Use a variation to change a quantity."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_only_draft(self):
        if any(item.contract_id.state != 'draft' for item in self):
            raise UserError(_("Items cannot be deleted once the contract is in progress."))


class ContractVariation(models.Model):
    _name = 'i360.contract.variation'
    _description = "Contract Variation"
    _order = 'date, id'

    name = fields.Char("Reference / Reason", required=True)
    contract_id = fields.Many2one('i360.contract', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='contract_id.company_id', store=True, index=True)
    item_id = fields.Many2one('i360.contract.item', "BOQ Item", required=True, ondelete='cascade',
                              domain="[('contract_id', '=', contract_id)]")
    date = fields.Date(default=fields.Date.context_today, required=True)
    quantity = fields.Float("Quantity (+/-)", digits='Product Unit', required=True)
    state = fields.Selection([('draft', "Waiting"), ('approved', "Approved")], default='draft', readonly=True, copy=False)
    approved_by_id = fields.Many2one('res.users', "Approved by", readonly=True, copy=False)
    approved_date = fields.Datetime(readonly=True, copy=False)

    @api.constrains('item_id', 'contract_id')
    def _check_item(self):
        if any(v.item_id.contract_id != v.contract_id for v in self):
            raise ValidationError(_("The item belongs to another contract."))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not self.env.su and vals.get('state', 'draft') != 'draft':
                raise UserError(_("A variation starts as waiting for approval."))
        return super().create(vals_list)

    def write(self, vals):
        if any(v.state == 'approved' for v in self):
            raise UserError(_("An approved variation cannot change. Record another one."))
        if 'state' in vals and not self.env.context.get('i360_approve'):
            raise UserError(_("Use the Approve button."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_not_approved(self):
        if any(v.state == 'approved' for v in self):
            raise UserError(_("An approved variation cannot be deleted."))

    def action_approve(self):
        if not self.env.user.has_group('i360_contracting.group_manager'):
            raise UserError(_("Only a contracting approver can approve a variation."))
        for variation in self.filtered(lambda v: v.state == 'draft'):
            item = variation.item_id
            variation.contract_id._lock_for_billing()
            if variation.contract_id.state != 'open':
                raise UserError(_("Variations apply to a contract in progress. Before that, edit the BOQ."))
            if item._compare(item.revised_qty + variation.quantity, item.certified_qty) < 0:
                raise UserError(_("Item %s: the revised quantity would be below what is already certified.", item.code))
            variation.with_context(i360_approve=True).write({
                'state': 'approved', 'approved_by_id': self.env.user.id, 'approved_date': fields.Datetime.now()})
            variation.contract_id.message_post(body=_(
                "Variation approved: %(name)s, item %(item)s, quantity %(qty)s",
                name=variation.name, item=item.code, qty=variation.quantity))
