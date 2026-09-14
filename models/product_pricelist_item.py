from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.float_utils import float_compare


class ProductPricelistItem(models.Model):
    _inherit = "product.pricelist.item"

    # Default a 1 en vez del 0 estándar de Odoo: en este sistema una regla con
    # min_quantity=0 no siempre se aplica bien en las sedes (el 0 debería
    # significar "sin mínimo", pero el receptor de la sede parece tratarlo como
    # "sin regla"). No se expone en el wizard/Excel a propósito — se aplica solo
    # como valor por defecto, silencioso, para cualquier regla de precio fijo
    # que se cree (aquí o en la pricelist directamente).
    min_quantity = fields.Float(default=1.0)

    @api.constrains("compute_price", "fixed_price", "product_id", "product_tmpl_id", "applied_on")
    def _check_boson_fixed_price_not_redundant(self):
        """Una pricelist solo debe tener filas para las excepciones al precio de
        catálogo — si el precio fijo que se está guardando coincide con
        product_tmpl_id.list_price, no hace falta la regla (el motor de precios
        ya cae solo al catálogo cuando no hay excepción). Se bloquea aquí,
        a nivel de modelo, para que aplique sin importar por dónde se edite
        (la propia pricelist, la vista de búsqueda, el wizard o el Excel) — el
        wizard/Excel además evitan llegar a esto de entrada, saltando en
        silencio las líneas redundantes en _boson_bulk_apply_price_updates."""
        price_digits = self.env["decimal.precision"].precision_get("Product Price")
        for item in self:
            if item.compute_price != "fixed":
                continue
            if item.applied_on == "0_product_variant" and item.product_id:
                template = item.product_id.product_tmpl_id
            elif item.applied_on == "1_product" and item.product_tmpl_id:
                template = item.product_tmpl_id
            else:
                continue
            if float_compare(item.fixed_price, template.list_price, precision_digits=price_digits) == 0:
                raise ValidationError(_(
                    "El precio (%(price)s) coincide con el precio de catálogo de %(product)s. "
                    "No hace falta una regla para esto — sin excepción, ya se usa el precio "
                    "de catálogo en esta lista de precios.",
                    price=item.fixed_price,
                    product=template.display_name,
                ))

    @api.model
    def _boson_bulk_apply_price_updates(self, lines):
        """Aplica cambios de precio fijo por (producto, pricelist).

        `lines`: lista de dicts {product_id, pricelist_id, new_price}.
        Reutiliza un item existente (a nivel variante o plantilla) si lo
        encuentra; si no, crea uno nuevo a nivel plantilla (1_product).
        Los create()/write()/unlink() sobre product.pricelist.item ya
        disparan el sync hacia las sedes via boson_sync_receiver, no hace
        falta nada adicional aquí.

        Una pricelist solo debe tener filas para las excepciones al precio
        de catálogo (product_tmpl_id.list_price) — si no hay fila, el motor
        de precios de Odoo ya cae solo al precio de catálogo. Por eso, si el
        precio nuevo coincide con el de catálogo: no se crea fila si no
        existía, y se borra si ya existía (nunca se deja una regla fija
        redundante). Solo se toca así una regla de precio fijo simple — si
        alguien armó a mano una regla de porcentaje/fórmula que hoy coincide
        con el catálogo, se deja intacta.

        Toda regla creada o actualizada aquí queda con min_quantity=1 (ver
        el default del campo arriba) — nunca en 0.

        Devuelve {"created": n, "updated": n, "unchanged": n, "removed": n}.
        """
        price_digits = self.env["decimal.precision"].precision_get("Product Price")
        by_pricelist = {}
        for line in lines:
            by_pricelist.setdefault(line["pricelist_id"], []).append(line)

        created = updated = unchanged = removed = 0
        to_create = []
        to_remove = self.browse()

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
                matches_catalog = float_compare(
                    product.product_tmpl_id.list_price, new_price, precision_digits=price_digits
                ) == 0

                if matches_catalog:
                    if item and item.compute_price == "fixed":
                        to_remove |= item
                        removed += 1
                    else:
                        unchanged += 1
                    continue

                if item:
                    price_ok = item.compute_price == "fixed" and float_compare(
                        item.fixed_price, new_price, precision_digits=price_digits
                    ) == 0
                    qty_ok = float_compare(item.min_quantity, 1.0, precision_digits=price_digits) == 0
                    if price_ok and qty_ok:
                        unchanged += 1
                        continue
                    item.write({
                        "compute_price": "fixed",
                        "fixed_price": new_price,
                        "min_quantity": 1.0,
                    })
                    updated += 1
                else:
                    to_create.append({
                        "pricelist_id": pricelist_id,
                        "applied_on": "1_product",
                        "product_tmpl_id": product.product_tmpl_id.id,
                        "compute_price": "fixed",
                        "fixed_price": new_price,
                        "min_quantity": 1.0,
                    })

        if to_remove:
            to_remove.unlink()
        if to_create:
            self.create(to_create)
            created = len(to_create)

        return {"created": created, "updated": updated, "unchanged": unchanged, "removed": removed}
