"""Adds ICE next to Industry360 and prepares the apps of both companies.

Run it on a server environment (test first):   i360 test shell < setup/companies.py | cat
It can run again: anything already there is kept. It changes no journal entry, invoice, contact or
Industry360 account, and it stops without saving if the Industry360 books differ after the setup.
"""
from odoo.fields import Command

MODULES = ['l10n_eg', 'l10n_eg_reports', 'l10n_eg_hr_payroll_account', 'i360_contracting']


def books():
    """The Industry360 books: accounts, entries and balances."""
    env.flush_all()
    env.cr.execute("""
        SELECT (SELECT md5(string_agg(concat_ws('|', a.id, a.code_store->>'1', a.name::text, a.account_type, a.active, a.parent_id), ',' ORDER BY a.id))
                  FROM account_account a JOIN account_account_res_company_rel r ON r.account_account_id = a.id
                 WHERE r.res_company_id = 1),
               (SELECT md5(string_agg(concat_ws('|', l.id, l.move_id, l.account_id, l.balance, l.partner_id, l.date, l.parent_state), ',' ORDER BY l.id))
                  FROM account_move_line l WHERE l.company_id = 1),
               (SELECT md5(string_agg(concat_ws('|', m.id, m.name, m.ref, m.state, m.date, m.amount_total), ',' ORDER BY m.id))
                  FROM account_move m WHERE m.company_id = 1),
               (SELECT count(*) FROM account_move WHERE company_id = 1),
               (SELECT count(*) FROM account_move_line WHERE company_id = 1)
    """)
    return env.cr.fetchone()


def keep(xmlid, model, vals, company=None):
    """Return the record saved under this id; create it only the first time."""
    record = env.ref(f'__i360__.{xmlid}', raise_if_not_found=False)
    if not record:
        Model = env[model].with_company(company) if company else env[model]
        record = Model.create(vals)
        env['ir.model.data'].create({'module': '__i360__', 'name': xmlid, 'model': model, 'res_id': record.id, 'noupdate': True})
        print('  +', model, record.display_name)
    return record


def bilingual(record, arabic, field='name'):
    if env['res.lang']._lang_get('ar_001'):
        record.with_context(lang='ar_001')[field] = arabic
    return record


before = books()
env['ir.module.module'].update_list()
missing = env['ir.module.module'].search([('name', 'in', MODULES), ('state', '!=', 'installed')])
if missing:
    print('Installing', ', '.join(missing.mapped('name')))
    missing.button_immediate_install()
    env = env(context=dict(env.context))
    env.invalidate_all()

absent = set(MODULES) - set(env['ir.module.module'].search([('state', '=', 'installed')]).mapped('name'))
assert not absent, f'Not installed: {absent}'

i360 = env['res.company'].browse(1)
for group in ('analytic.group_analytic_accounting', 'project.group_project_milestone'):
    env.ref('base.group_user').implied_ids += env.ref(group)
# --- ICE: a company of its own. An Odoo branch would be forced onto the riyal and the Saudi chart and taxes.
ice = keep('company_ice', 'res.company', {
    'name': 'ICE', 'country_id': env.ref('base.eg').id, 'currency_id': env.ref('base.EGP').id})
env.flush_all()
env.cr.precommit.run()  # loads the Egyptian chart
assert ice.chart_template == 'eg' and ice.currency_id.name == 'EGP' and not ice.parent_id

# Accounts that contracting needs and the Egyptian chart does not have
ACCOUNTS = [
    ('150500', 'Retention held by customers', 'محتجزات ضمان لدى العملاء', 'asset_current', True),
    ('150600', 'Advances to subcontractors', 'دفعات مقدمة لمقاولي الباطن', 'asset_current', True),
    ('150700', 'Site custody', 'عهد المواقع', 'asset_current', True),
    ('220900', 'Retention of subcontractors', 'محتجزات ضمان لمقاولي الباطن', 'liability_current', True),
    ('230300', 'Customer advances on contracts', 'دفعات مقدمة من العملاء عن العقود', 'liability_current', True),
    ('400900', 'Contract cost - materials', 'تكلفة العقود - مواد', 'expense_direct_cost', False),
    ('401000', 'Contract cost - equipment', 'تكلفة العقود - معدات', 'expense_direct_cost', False),
    ('401100', 'Contract cost - site labour', 'تكلفة العقود - عمالة الموقع', 'expense_direct_cost', False),
    ('500800', 'Contract revenue', 'إيرادات عقود المقاولات', 'income', False),
]
account = {}
for code, name, arabic, kind, reconcile in ACCOUNTS:
    account[code] = bilingual(keep(f'ice_account_{code}', 'account.account', {
        'name': name, 'code': code, 'account_type': kind, 'reconcile': reconcile,
        'company_ids': [Command.set(ice.ids)]}, ice), arabic)

# Stock: bills go to the stock account, and issuing to a site moves the cost to the project
if not env['stock.move'].search_count([('company_id', '=', ice.id)], limit=1):
    ice.inventory_valuation = 'real_time'
    ice.cost_method = 'average'
warehouse = env['stock.warehouse'].search([('company_id', '=', ice.id)], limit=1) or env['stock.warehouse'].with_company(ice).create({
    'name': 'ICE Main Store', 'code': 'ICE', 'company_id': ice.id, 'partner_id': ice.partner_id.id})
site = keep('ice_location_site', 'stock.location', {
    'name': 'Used on Sites', 'usage': 'inventory', 'company_id': ice.id, 'valuation_account_id': account['400900'].id})
bilingual(site, 'مستخدم في المواقع')
site_issue = keep('ice_picking_site', 'stock.picking.type', {
    'name': 'Site Issue', 'code': 'outgoing', 'sequence_code': 'SITE', 'company_id': ice.id, 'warehouse_id': warehouse.id,
    'default_location_src_id': warehouse.lot_stock_id.id, 'default_location_dest_id': site.id, 'analytic_costs': True}, ice)
bilingual(site_issue, 'صرف مواد للموقع')

# --- Projects: one template per business
STAGES = {
    'i360': [('Kick-off', 'بدء المشروع'), ('Analysis', 'التحليل'), ('Build', 'التنفيذ'), ('Customer Test', 'اختبار العميل'), ('Done', 'منتهي')],
    'ice': [('Site Preparation', 'تجهيز الموقع'), ('In Execution', 'قيد التنفيذ'), ('Inspection', 'فحص واستلام'), ('Snags', 'ملاحظات'), ('Done', 'منتهي')],
}
template = {}
for key, company, name, arabic in [('i360', i360, 'Technology Project', 'مشروع تقني'), ('ice', ice, 'Contracting Project', 'مشروع مقاولات')]:
    stages = env['project.task.type']
    for n, (stage, stage_ar) in enumerate(STAGES[key]):
        stages |= bilingual(keep(f'{key}_stage_{n}', 'project.task.type', {
            'name': stage, 'sequence': n + 1, 'fold': stage == 'Done', 'user_id': False}), stage_ar)
    template[key] = bilingual(keep(f'{key}_project_template', 'project.project', {
        'name': name, 'company_id': company.id, 'is_template': True, 'allow_milestones': True, 'allow_timesheets': True,
        'type_ids': [Command.set(stages.ids)]}, company), arabic)

# --- Industry360: a service sold in stages. The seven existing services stay as they are.
bilingual(keep('i360_product_milestone', 'product.template', {
    'name': 'Project Milestone', 'default_code': 'SVC-MILESTONE', 'type': 'service', 'company_id': i360.id,
    'service_policy': 'delivered_milestones', 'service_tracking': 'task_in_project',
    'project_template_id': template['i360'].id, 'list_price': 0}, i360), 'مرحلة مشروع')

# --- CRM: one team per company; tender stages show only for ICE
teams = {
    'i360': bilingual(keep('i360_team', 'crm.team', {'name': 'Industry360 Technology', 'company_id': i360.id}, i360), 'مبيعات التكنولوجيا'),
    'ice': bilingual(keep('ice_team', 'crm.team', {'name': 'ICE Tenders', 'company_id': ice.id}, ice), 'مناقصات ICE'),
}
for n, (stage, arabic) in enumerate([('Tender Received', 'استلام المناقصة'), ('Site Visit', 'معاينة الموقع'),
                                     ('BOQ Pricing', 'تسعير جدول الكميات'), ('Offer Submitted', 'تقديم العرض'), ('Negotiation', 'تفاوض')]):
    bilingual(keep(f'ice_crm_stage_{n}', 'crm.stage', {'name': stage, 'sequence': n + 1, 'team_ids': [Command.set(teams['ice'].ids)]}), arabic)
if not env['crm.lead'].with_context(active_test=False).search_count([], limit=1):
    for n in (1, 2, 3):  # New, Qualified, Proposition
        stage = env.ref(f'crm.stage_lead{n}', raise_if_not_found=False)
        if stage and not stage.team_ids:
            stage.team_ids = env['crm.team'].search([('id', '!=', teams['ice'].id)])

after = books()
if before != after:
    env.cr.rollback()
    raise SystemExit(f'STOPPED, nothing saved in this step: the Industry360 books changed.\n{before}\n{after}')
env.cr.commit()
print(f'DONE. Industry360 books unchanged: {after[3]} entries, {after[4]} lines. ICE: {ice.currency_id.name}, '
      f"{env['account.account'].with_context(active_test=False).search_count([('company_ids', 'in', ice.id)])} accounts.")
