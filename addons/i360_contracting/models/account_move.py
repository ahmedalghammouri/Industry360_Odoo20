from odoo import _, api, fields, models
from odoo.exceptions import UserError


class AccountMove(models.Model):
    _inherit = 'account.move'

    i360_claim_ids = fields.One2many('i360.claim', 'move_id', "Progress Claims")

    def _i360_is_void(self):
        """A cancelled or fully credited invoice no longer bills its claim."""
        self.ensure_one()
        return self.state == 'cancel' or self.payment_state == 'reversed'

    @api.ondelete(at_uninstall=False)
    def _unlink_except_claim(self):
        claims = self.env['i360.claim'].sudo().search([('move_id', 'in', self.ids)])
        contracts = self.env['i360.contract'].sudo().search([('advance_move_id', 'in', self.ids)])
        if claims or contracts:
            raise UserError(_("This invoice belongs to %s. Cancel it instead of deleting it.",
                              ', '.join(claims.mapped('name') + contracts.mapped('code'))))
