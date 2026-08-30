from odoo import _, api, fields, models
from odoo.exceptions import UserError


class BosonPricelistBulkUpdateWizard(models.TransientModel):
    _name = "boson.pricelist.bulk.update.wizard"
    _description = "Actualización manual de precios en varias listas"

    @api.model
    def _default_pricelist_ids(self):
        stores = self.env["boson.sync.store"].search([("active", "=", True)])
        return stores.mapped("pricelist_id")

    pricelist_ids = fields.Many2many(
        "product.pricelist",
        string="Listas de precios",
        default=_default_pricelist_ids,
        help="Listas donde se aplicará el precio nuevo de cada línea. Por defecto, "
        "las listas realmente en uso por alguna sede activa.",
    )
    line_ids = fields.One2many(
        "boson.pricelist.bulk.update.wizard.line", "wizard_id", string="Productos"
    )

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        if (
            "line_ids" in fields_list
            and self.env.context.get("active_model") == "product.product"
            and self.env.context.get("active_ids")
        ):
            vals["line_ids"] = [
                (0, 0, {"product_id": product_id})
                for product_id in self.env.context["active_ids"]
            ]
        return vals

    def action_apply(self):
        self.ensure_one()
        if not self.pricelist_ids:
            raise UserError(_("Selecciona al menos una lista de precios."))
        if not self.line_ids:
            raise UserError(_("Agrega al menos un producto con su nuevo precio."))

        lines = [
            {
                "product_id": line.product_id.id,
                "pricelist_id": pricelist.id,
                "new_price": line.new_price,
            }
            for pricelist in self.pricelist_ids
            for line in self.line_ids
        ]
        result = self.env["product.pricelist.item"]._boson_bulk_apply_price_updates(lines)
        message = _(
            "Precios actualizados: %(updated)s modificado(s), %(created)s creado(s), "
            "%(removed)s eliminado(s) (coincidían con catálogo), %(unchanged)s sin cambio.",
            **result,
        )
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {"title": _("Actualización de precios"), "message": message, "type": "success"},
        }


class BosonPricelistBulkUpdateWizardLine(models.TransientModel):
    _name = "boson.pricelist.bulk.update.wizard.line"
    _description = "Línea de actualización manual de precios"

    wizard_id = fields.Many2one(
        "boson.pricelist.bulk.update.wizard", required=True, ondelete="cascade"
    )
    product_id = fields.Many2one("product.product", string="Producto", required=True)
    current_price = fields.Float(
        string="Precio actual (referencia)",
        compute="_compute_current_price",
        help="Precio en la primera lista seleccionada, solo como referencia — "
        "si hay varias listas con precios distintos, revisa cada una.",
    )
    new_price = fields.Float(string="Precio nuevo", required=True)

    @api.depends("product_id", "wizard_id.pricelist_ids")
    def _compute_current_price(self):
        for line in self:
            pricelist = line.wizard_id.pricelist_ids[:1]
            if pricelist and line.product_id:
                line.current_price = pricelist._get_product_price(line.product_id, 1.0)
            else:
                line.current_price = 0.0
