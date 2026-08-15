from odoo import api, models
from odoo.tools.float_utils import float_compare


class ProductPricelistItem(models.Model):
    _inherit = "product.pricelist.item"

    @api.model
    def _boson_bulk_apply_price_updates(self, lines):
        """Aplica cambios de precio fijo por (producto, pricelist).

        `lines`: lista de dicts {product_id, pricelist_id, new_price}.
        Reutiliza un item existente (a nivel variante o plantilla) si lo
        encuentra; si no, crea uno nuevo a nivel plantilla (1_product).
        Los create()/write() sobre product.pricelist.item ya disparan el
        sync hacia las sedes via boson_sync_receiver, no hace falta nada
        adicional aquí.

        Devuelve {"created": n, "updated": n, "unchanged": n}.
        """
        price_digits = self.env["decimal.precision"].precision_get("Product Price")
        by_pricelist = {}
        for line in lines:
            by_pricelist.setdefault(line["pricelist_id"], []).append(line)

        created = updated = unchanged = 0
        to_create = []

        for pricelist_id, pl_lines in by_pricelist.items():
            products = self.env["product.product"].browse(
                [line["product_id"] for line in pl_lines]
            )
            product_by_id = {product.id: product for product in products}
            tmpl_ids = products.mapped("product_tmpl_id").ids

            existing_items = self.search([
                ("pricelist_id", "=", pricelist_id),
                "|",
                ("product_id", "in", products.ids),
                ("product_tmpl_id", "in", tmpl_ids),
            ])
            item_by_product = {
                item.product_id.id: item
                for item in existing_items
                if item.applied_on == "0_product_variant" and item.product_id
            }
            item_by_tmpl = {
                item.product_tmpl_id.id: item
                for item in existing_items
                if item.applied_on == "1_product" and item.product_tmpl_id
            }

            for line in pl_lines:
                product = product_by_id[line["product_id"]]
                new_price = line["new_price"]
                item = item_by_product.get(product.id) or item_by_tmpl.get(
                    product.product_tmpl_id.id
                )
                if item:
                    if item.compute_price == "fixed" and float_compare(
                        item.fixed_price, new_price, precision_digits=price_digits
                    ) == 0:
                        unchanged += 1
                        continue
                    item.write({"compute_price": "fixed", "fixed_price": new_price})
                    updated += 1
                else:
                    to_create.append({
                        "pricelist_id": pricelist_id,
                        "applied_on": "1_product",
                        "product_tmpl_id": product.product_tmpl_id.id,
                        "compute_price": "fixed",
                        "fixed_price": new_price,
                    })

        if to_create:
            self.create(to_create)
            created = len(to_create)

        return {"created": created, "updated": updated, "unchanged": unchanged}
