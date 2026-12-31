from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class Claim(models.Model):
    _name = 'i360.claim'
    _description = "Progress Claim"
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'contract_id, number desc'

    name = fields.Char(readonly=True, copy=False)
    number = fields.Integer(readonly=True, copy=False)
    contract_id = fields.Many2one('i360.contract', required=True, ondelete='restrict', index=True,
                                  domain="[('state', '=', 'open')]")
    contract_type = fields.Selection(related='contract_id.contract_type', store=True)
    company_id = fields.Many2one(related='contract_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='contract_id.currency_id')
    partner_id = fields.Many2one(related='contract_id.partner_id', store=True)
    project_id = fields.Many2one(related='contract_id.project_id', store=True)
    date = fields.Date("Claim Date", required=True, default=fields.Date.context_today, tracking=True)
    period_from = fields.Date()
    period_to = fields.Date()
    state = fields.Selection([
        ('draft', "Draft"), ('submitted', "Submitted"), ('certified', "Certified"),
        ('invoiced', "Invoiced"), ('cancel', "Cancelled"),
    ], default='draft', required=True, readonly=True, copy=False, tracking=True)
    line_ids = fields.One2many('i360.claim.line', 'claim_id', "Quantities")
    certified_by_id = fields.Many2one('res.users', "Certified by", readonly=True, copy=False)
    certified_date = fields.Datetime(readonly=True, copy=False)
    move_id = fields.Many2one('account.move', "Invoice", readonly=True, copy=False, ondelete='restrict')

    amount_work = fields.Monetary("Work Value", compute='_compute_amounts', store=True, tracking=True)
    amount_advance = fields.Monetary("Advance Recovery", compute='_compute_amounts', store=True)
    amount_retention = fields.Monetary("Retention", compute='_compute_amounts', store=True)
    amount_net = fields.Monetary("Net Claim (before tax)", compute='_compute_amounts', store=True)

    _number_uniq = models.Constraint('UNIQUE(contract_id, number)', "This claim number already exists.")
    _period = models.Constraint('CHECK(period_to IS NULL OR period_from IS NULL OR period_to >= period_from)',
                                "The period ends before it starts.")

    @api.depends('line_ids.amount', 'contract_id')
    def _compute_amounts(self):
        # The contract percentages are frozen on the claim: they are read when quantities change or on certification.
        for claim in self:
            contract = claim.contract_id
            others = contract.claim_ids.filtered(lambda c: c.state in ('certified', 'invoiced') and c != claim)
            work = sum(claim.line_ids.mapped('amount'))
            advance_left = contract.advance_amount - sum(others.mapped('amount_advance'))
            advance = min(contract.currency_id.round(work * contract.advance_percent / 100), max(advance_left, 0)) if contract else 0
            retention = contract.currency_id.round(work * contract.retention_percent / 100) if contract else 0
            claim.amount_work = work
            claim.amount_advance = advance
            claim.amount_retention = retention
            claim.amount_net = work - advance - retention

    @api.model_create_multi
    def create(self, vals_list):
        claims = self.browse()
        for vals in vals_list:
            if vals.get('state', 'draft') != 'draft' or vals.get('move_id'):
                raise UserError(_("A claim starts as a draft."))
            contract = self.env['i360.contract'].browse(vals['contract_id'])
            contract.check_access('read')
            contract.sudo()._lock_for_billing()
            if contract.state != 'open':
                raise UserError(_("Claims need a contract in progress."))
            if contract.claim_ids.filtered(lambda c: c.state in ('draft', 'submitted')):
                raise UserError(_("Contract %s already has an open claim. Certify or cancel it first.", contract.code))
            number = max(contract.with_context(active_test=False).claim_ids.mapped('number') or [0]) + 1
            vals = dict(vals, number=number, name=f"{contract.code}/{number:03d}")
            if not vals.get('line_ids'):
                vals['line_ids'] = [(0, 0, {'item_id': item.id, 'qty_to_date': item.certified_qty})
                                    for item in contract.item_ids]
            claims |= super().create([vals])
        return claims

    def write(self, vals):
        if {'state', 'move_id', 'number', 'name', 'contract_id', 'certified_by_id', 'certified_date'} & vals.keys() \
                and not self.env.context.get('i360_flow'):
            raise UserError(_("Use the buttons of the claim to change its status."))
        if {'line_ids', 'date', 'period_from', 'period_to'} & vals.keys() and any(c.state not in ('draft', 'submitted') for c in self):
            raise UserError(_("A certified claim cannot be edited."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_only_draft(self):
        if any(claim.state != 'draft' for claim in self):
            raise UserError(_("Only a draft claim can be deleted. Cancel it instead."))

    def _flow(self, vals):
        self.with_context(i360_flow=True).write(vals)

    def _require_manager(self):
        if not self.env.user.has_group('i360_contracting.group_manager'):
            raise UserError(_("Only a contracting approver can do this."))

    def _check_quantities(self):
        for claim in self:
            for line in claim.line_ids:
                item = line.item_id
                if item._compare(line.qty_to_date, line.qty_previous) < 0:
                    raise UserError(_("Item %(item)s: certified to date (%(now)s) is below what was certified before (%(before)s).",
                                      item=item.code, now=line.qty_to_date, before=line.qty_previous))
                if item._compare(line.qty_to_date, item.revised_qty) > 0:
                    raise UserError(_("Item %(item)s: certified to date (%(now)s) is above the revised contract quantity (%(max)s).",
                                      item=item.code, now=line.qty_to_date, max=item.revised_qty))
            if claim.currency_id.compare_amounts(claim.amount_work, 0) <= 0:
                raise UserError(_("Nothing is due in this claim."))

    def action_submit(self):
        for claim in self.filtered(lambda c: c.state == 'draft'):
            claim._check_quantities()
            claim._flow({'state': 'submitted'})

    def action_reset(self):
        self.filtered(lambda c: c.state == 'submitted')._flow({'state': 'draft'})

    def action_certify(self):
        self._require_manager()
        for claim in self:
            claim.contract_id._lock_for_billing()
            claim.invalidate_recordset(['state'])
            if claim.state != 'submitted':
                raise UserError(_("Submit the claim first."))
            claim._compute_amounts()
            claim._check_quantities()
            contract = claim.contract_id
            advance_ok = contract.advance_booked or (contract.advance_move_id and not contract.advance_move_id._i360_is_void())
            if claim.amount_advance and not advance_ok:
                raise UserError(_("Create the advance invoice first, or tick 'Advance Recorded Earlier' on the contract."))
            claim._flow({'state': 'certified', 'certified_by_id': self.env.user.id, 'certified_date': fields.Datetime.now()})

    def action_cancel(self):
        for claim in self:
            if claim.state in ('certified', 'invoiced'):
                self._require_manager()
                claim.contract_id._lock_for_billing()
                if claim.move_id and not claim.move_id._i360_is_void():
                    raise UserError(_("Cancel or credit invoice %s first.", claim.move_id.display_name))
                if claim.contract_id.claim_ids.filtered(lambda c: c.number > claim.number and c.state != 'cancel'):
                    raise UserError(_("A later claim depends on this one. Cancel the later claim first."))
            claim._flow({'state': 'cancel'})

    def _prepare_invoice(self):
        self.ensure_one()
        contract = self.contract_id
        distribution = contract._analytic_distribution()
        taxes = [(6, 0, contract.tax_ids.ids)]
        lines = [(0, 0, {
            'name': f"[{line.item_id.code}] {line.item_id.name}",
            'quantity': line.qty_due,
            'product_uom_id': line.item_id.uom_id.id,
            'price_unit': line.item_id.rate,
            'account_id': contract.account_id.id,
            'tax_ids': taxes,
            'analytic_distribution': distribution,
        }) for line in self.line_ids if line.item_id._compare(line.qty_due, 0)]
        if self.amount_advance:
            lines.append((0, 0, {
                'name': _("Advance recovery"), 'quantity': 1, 'price_unit': -self.amount_advance,
                'account_id': contract.advance_account_id.id,
                'tax_ids': taxes if contract.advance_taxed else [(5,)],
            }))
        if self.amount_retention:
            lines.append((0, 0, {
                'name': _("Retention %s%%", contract.retention_percent), 'quantity': 1, 'price_unit': -self.amount_retention,
                'account_id': contract.retention_account_id.id,
                'tax_ids': taxes if contract.retention_taxed else [(5,)],
            }))
        return {
            'move_type': contract._move_type(),
            'company_id': self.company_id.id,
            'partner_id': self.partner_id.id,
            'currency_id': self.currency_id.id,
            'invoice_origin': self.name,
            'ref': self.name,
            'invoice_line_ids': lines,
        }

    def action_create_invoice(self):
        self.ensure_one()
        self.contract_id._check_billing_rights()
        self.contract_id._lock_for_billing()
        self.invalidate_recordset()
        if self.move_id and not self.move_id._i360_is_void():
            raise UserError(_("Claim %(claim)s is already billed on %(invoice)s.",
                              claim=self.name, invoice=self.move_id.display_name))
        if self.state not in ('certified', 'invoiced'):
            raise UserError(_("Only a certified claim can be billed."))
        move = self.env['account.move'].with_company(self.company_id).create(self._prepare_invoice())
        if move.currency_id.compare_amounts(move.amount_untaxed, self.amount_net):
            raise UserError(_("The invoice total does not match the net claim."))
        self._flow({'state': 'invoiced', 'move_id': move.id})
        return self.action_view_invoice()

    def action_view_invoice(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'account.move', 'view_mode': 'form', 'res_id': self.move_id.id}


class ClaimLine(models.Model):
    _name = 'i360.claim.line'
    _description = "Claim Quantity"
    _order = 'claim_id, item_id'

    claim_id = fields.Many2one('i360.claim', required=True, ondelete='cascade', index=True)
    contract_id = fields.Many2one(related='claim_id.contract_id', store=True)
    company_id = fields.Many2one(related='claim_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='claim_id.currency_id')
    item_id = fields.Many2one('i360.contract.item', "BOQ Item", required=True, ondelete='restrict', index=True,
                              domain="[('contract_id', '=', contract_id)]")
    name = fields.Text(related='item_id.name')
    uom_id = fields.Many2one(related='item_id.uom_id')
    rate = fields.Monetary(related='item_id.rate')
    revised_qty = fields.Float(related='item_id.revised_qty')
    qty_previous = fields.Float("Previously Certified", digits='Product Unit', compute='_compute_due', store=True)
    qty_to_date = fields.Float("Certified to Date", digits='Product Unit', required=True)
    qty_due = fields.Float("Due Now", digits='Product Unit', compute='_compute_due', store=True)
    amount = fields.Monetary(compute='_compute_due', store=True)

    _item_uniq = models.Constraint('UNIQUE(claim_id, item_id)', "This item is already in the claim.")

    @api.depends('item_id', 'qty_to_date', 'claim_id')
    def _compute_due(self):
        # Only one claim per contract is open at a time, so 'previous' is fixed while the claim is prepared.
        for line in self:
            earlier = line.item_id.claim_line_ids.filtered(
                lambda other: other.claim_id != line.claim_id and other.claim_id.state in ('certified', 'invoiced')
                and (not line.claim_id.number or other.claim_id.number < line.claim_id.number))
            line.qty_previous = line.item_id.opening_qty + sum(earlier.mapped('qty_due'))
            line.qty_due = line.qty_to_date - line.qty_previous
            line.amount = line.currency_id.round(line.qty_due * line.item_id.rate) if line.currency_id else 0

    @api.constrains('item_id', 'claim_id')
    def _check_item(self):
        if any(line.item_id.contract_id != line.claim_id.contract_id for line in self):
            raise ValidationError(_("The item belongs to another contract."))

    def _check_editable(self):
        if any(line.claim_id.state not in ('draft', 'submitted') for line in self):
            raise UserError(_("A certified claim cannot be edited."))

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        lines._check_editable()
        return lines

    def write(self, vals):
        if {'item_id', 'qty_to_date', 'claim_id'} & vals.keys():
            self._check_editable()
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_editable(self):
        self._check_editable()
