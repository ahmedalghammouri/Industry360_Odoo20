import ast

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Command
from odoo.tests import new_test_user, tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged('post_install', '-at_install')
class TestClaims(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids += cls.env.ref('i360_contracting.group_manager') + cls.env.ref('project.group_project_manager')
        cls.company = cls.env.company
        cls.advance_account = cls.env['account.account'].create({
            'name': 'Customer advances', 'code': '239901', 'account_type': 'liability_current', 'reconcile': True})
        cls.retention_account = cls.env['account.account'].create({
            'name': 'Retention', 'code': '159901', 'account_type': 'asset_current', 'reconcile': True})
        cls.project = cls._make_project(cls.company)
        cls.contract = cls._make_contract()

    @classmethod
    def _make_project(cls, company):
        plan = cls.env['account.analytic.plan'].search([], limit=1)
        account = cls.env['account.analytic.account'].create({'name': 'Site', 'plan_id': plan.id, 'company_id': company.id})
        return cls.env['project.project'].create({'name': 'Site', 'company_id': company.id, 'account_id': account.id})

    @classmethod
    def _make_contract(cls, **vals):
        contract = cls.env['i360.contract'].create({
            'name': 'Test', 'code': 'C1', 'partner_id': cls.partner_a.id, 'project_id': cls.project.id,
            'account_id': cls.company_data['default_account_revenue'].id,
            'tax_ids': [Command.set(cls.company_data['default_tax_sale'].ids)],
            'advance_percent': 10, 'advance_account_id': cls.advance_account.id, 'advance_booked': True,
            'retention_percent': 5, 'retention_account_id': cls.retention_account.id,
            'item_ids': [Command.create({'code': '1', 'name': 'Work', 'quantity': 100, 'rate': 1000})],
            **vals})
        contract.action_open()
        return contract

    def _claim(self, qty, certify=True, contract=None):
        claim = self.env['i360.claim'].create({'contract_id': (contract or self.contract).id})
        claim.line_ids.qty_to_date = qty
        claim.action_submit()
        if certify:
            claim.action_certify()
        return claim

    def test_15_due_not_25(self):
        """The case in the proposal: 100 units, 25 claimed, 40 certified to date, 15 due."""
        self._claim(25).action_create_invoice()
        claim = self._claim(40)
        self.assertEqual(claim.line_ids.qty_previous, 25)
        self.assertEqual(claim.line_ids.qty_due, 15)
        self.assertEqual(self.contract.item_ids.remaining_qty, 60)
        self.assertEqual((claim.amount_work, claim.amount_advance, claim.amount_retention, claim.amount_net),
                         (15000, 1500, 750, 12750))
        claim.action_create_invoice()
        move = claim.move_id
        self.assertEqual((move.state, move.move_type, move.amount_untaxed, move.ref), ('draft', 'out_invoice', 12750, 'C1/002'))
        work = move.invoice_line_ids.filtered(lambda l: l.quantity == 15)
        self.assertEqual(work.price_subtotal, 15000)
        self.assertTrue(work.analytic_distribution)
        # tax on 15000 less the taxed advance 1500; retention does not reduce it
        self.assertAlmostEqual(move.amount_tax, 13500 * self.company_data['default_tax_sale'].amount / 100)

    def test_no_second_invoice(self):
        claim = self._claim(25)
        claim.action_create_invoice()
        with self.assertRaises(UserError):
            claim.action_create_invoice()
        with self.assertRaises(UserError):
            claim.move_id.unlink()
        self.assertEqual(self.env['account.move'].search_count([('ref', '=', claim.name)]), 1)
        # the same quantity again has nothing due
        with self.assertRaises(UserError):
            self._claim(25)

    def test_rebill_after_cancel(self):
        claim = self._claim(25)
        claim.action_create_invoice()
        first = claim.move_id
        first.button_cancel()
        claim.action_create_invoice()
        self.assertNotEqual(claim.move_id, first)

    def test_quantity_limits(self):
        with self.assertRaises(UserError):
            self._claim(101)
        self.contract.claim_ids.action_cancel()
        self._claim(40)
        with self.assertRaises(UserError):
            self._claim(39)

    def test_variation_raises_limit(self):
        variation = self.env['i360.contract.variation'].create({
            'name': 'VO1', 'contract_id': self.contract.id, 'item_id': self.contract.item_ids.id, 'quantity': 20})
        with self.assertRaises(UserError):
            self._claim(110)
        self.contract.claim_ids.action_cancel()
        variation.action_approve()
        self.assertEqual(variation.approved_by_id, self.env.user)
        self.assertEqual(self.contract.amount_revised, 120000)
        self.assertEqual(self._claim(110).line_ids.qty_due, 110)
        with self.assertRaises(UserError):
            variation.quantity = 50

    def test_locked_after_certify(self):
        claim = self._claim(25)
        with self.assertRaises(UserError):
            claim.line_ids.qty_to_date = 30
        with self.assertRaises(UserError):
            claim.state = 'draft'
        with self.assertRaises(UserError):
            self.contract.item_ids.rate = 5
        with self.assertRaises(UserError):
            self.contract.item_ids.quantity = 500

    def test_one_open_claim(self):
        self._claim(10, certify=False)
        with self.assertRaises(UserError):
            self.env['i360.claim'].create({'contract_id': self.contract.id})

    def test_cancel_order(self):
        first, second = self._claim(10), self._claim(20)
        with self.assertRaises(UserError):
            first.action_cancel()
        second.action_cancel()
        first.action_cancel()
        self.assertEqual(self.contract.item_ids.certified_qty, 0)
        self.assertEqual(self._claim(10).number, 3)

    def test_advance_recovery_stops_at_total(self):
        contract = self._make_contract(code='C2', advance_percent=10)
        self._claim(60, contract=contract)
        self._claim(100, contract=contract)
        self.assertEqual(contract.advance_recovered, 10000)
        self.assertEqual(contract.advance_amount, 10000)
        self.assertEqual(contract.retention_held, 5000)

    def test_advance_invoice(self):
        contract = self._make_contract(code='C3', advance_booked=False)
        claim = self._claim(10, certify=False, contract=contract)
        with self.assertRaises(UserError):
            claim.action_certify()
        contract.action_create_advance_invoice()
        self.assertEqual(contract.advance_move_id.amount_untaxed, 10000)
        self.assertEqual(contract.advance_move_id.invoice_line_ids.account_id, self.advance_account)
        with self.assertRaises(UserError):
            contract.action_create_advance_invoice()
        claim.action_certify()
        self.assertEqual(claim.state, 'certified')

    def test_opening_quantity(self):
        contract = self._make_contract(code='C4', item_ids=[
            Command.create({'code': '1', 'name': 'W', 'quantity': 100, 'rate': 1000, 'opening_qty': 25})])
        self.assertEqual(self._claim(40, contract=contract).line_ids.qty_due, 15)

    def test_subcontract_bill(self):
        contract = self._make_contract(
            code='S1', contract_type='subcontract', account_id=self.company_data['default_account_expense'].id,
            tax_ids=[Command.set(self.company_data['default_tax_purchase'].ids)], advance_percent=0)
        claim = self._claim(10, contract=contract)
        claim.action_create_invoice()
        self.assertEqual((claim.move_id.move_type, claim.move_id.amount_untaxed), ('in_invoice', 9500))

    def test_roles(self):
        engineer = new_test_user(self.env, 'i360_engineer', 'i360_contracting.group_user', company_id=self.company.id)
        claim = self.env['i360.claim'].with_user(engineer).create({'contract_id': self.contract.id})
        claim.line_ids.qty_to_date = 10
        claim.action_submit()
        with self.assertRaises(UserError):
            claim.action_certify()
        with self.assertRaises(UserError):
            claim.with_user(engineer).write({'state': 'certified'})
        claim.sudo(False).with_user(self.env.user).action_certify()
        with self.assertRaises(UserError):
            claim.with_user(engineer).action_create_invoice()

    def test_other_company_blocked(self):
        other = self.env['res.company'].create({'name': 'Other'})
        outsider = new_test_user(self.env, 'i360_other', 'i360_contracting.group_manager,account.group_account_invoice',
                                 company_id=other.id, company_ids=[Command.set(other.ids)])
        claim = self._claim(10)
        for record in (self.contract, self.contract.item_ids, claim, claim.line_ids):
            with self.assertRaises(AccessError):
                record.with_user(outsider).read(['display_name'])
            self.assertFalse(record.with_user(outsider).search([('id', 'in', record.ids)]))
        with self.assertRaises(AccessError):
            self.env['i360.claim'].with_user(outsider).create({'contract_id': self.contract.id})

    def test_project_of_other_company(self):
        other = self.env['res.company'].create({'name': 'Other'})
        project = self.env['project.project'].create({'name': 'X', 'company_id': other.id})
        with self.assertRaises((UserError, ValidationError)):
            self.contract.copy({'code': 'C9', 'project_id': project.id})

    def test_printed_claim(self):
        claim = self._claim(25)
        html = self.env['ir.actions.report']._render_qweb_html('i360_contracting.report_claim', claim.ids)[0].decode()
        self.assertIn('C1/001', html)
        self.assertIn('21,250.00', html)

    def test_costs_without_project_opens(self):
        action = self.env.ref('i360_contracting.action_cost_without_project')
        self.env['account.move.line'].search_count(ast.literal_eval(action.domain))
