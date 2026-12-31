from odoo import _, fields, models


class ProjectProject(models.Model):
    _inherit = 'project.project'

    i360_contract_ids = fields.One2many('i360.contract', 'project_id', "Contracts")
    i360_contract_count = fields.Integer(compute='_compute_i360_contract_count', groups='i360_contracting.group_user')

    def _compute_i360_contract_count(self):
        for project in self:
            project.i360_contract_count = len(project.i360_contract_ids)

    def action_view_i360_contracts(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _("Contracts"), 'res_model': 'i360.contract',
                'view_mode': 'list,form', 'domain': [('project_id', '=', self.id)],
                'context': {'default_project_id': self.id, 'default_company_id': self.company_id.id}}
