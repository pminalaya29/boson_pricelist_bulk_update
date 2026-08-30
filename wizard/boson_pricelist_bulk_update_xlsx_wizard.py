import base64
import hashlib
import io
import math
import re
import zipfile
from decimal import Decimal, InvalidOperation

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils.exceptions import InvalidFileException

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


MAX_FILE_SIZE = 5 * 1024 * 1024
MAX_UNCOMPRESSED_SIZE = 50 * 1024 * 1024
MAX_ZIP_ENTRIES = 10000
MAX_DATA_ROWS = 5000
SKU_HEADER = "SKU"


class BosonPricelistBulkUpdateXlsxWizard(models.TransientModel):
    _name = "boson.pricelist.bulk.update.xlsx.wizard"
    _description = "Importación Excel de precios (SKU x lista de precios)"

    file_data = fields.Binary(string="Archivo Excel", attachment=False)
    filename = fields.Char(string="Nombre del archivo")
    template_file = fields.Binary(string="Plantilla", readonly=True, attachment=False)
    template_filename = fields.Char(readonly=True)
    validated_file_hash = fields.Char(readonly=True)
    state = fields.Selection(
        [("upload", "Cargar archivo"), ("preview", "Vista previa")],
        default="upload",
        required=True,
        readonly=True,
    )
    preview_line_ids = fields.One2many(
        "boson.pricelist.bulk.update.xlsx.preview", "wizard_id", string="Vista previa", readonly=True
    )
    preview_count = fields.Integer(compute="_compute_preview_count")

    @api.depends("preview_line_ids")
    def _compute_preview_count(self):
        for wizard in self:
            wizard.preview_count = len(wizard.preview_line_ids)

    @api.model
    def _operational_pricelists(self):
        stores = self.env["boson.sync.store"].search([("active", "=", True)])
        return stores.mapped("pricelist_id")

    def _decoded_file(self):
        self.ensure_one()
        if not self.file_data:
            raise ValidationError(_("Seleccione un archivo Excel."))
        try:
            content = base64.b64decode(self.file_data, validate=True)
        except (ValueError, TypeError):
            raise ValidationError(_("El archivo cargado no tiene un contenido válido.")) from None
        if not content:
            raise ValidationError(_("El archivo Excel está vacío."))
        if len(content) > MAX_FILE_SIZE:
            raise ValidationError(_("El archivo supera el tamaño máximo permitido de 5 MB."))
        if self.filename and not self.filename.lower().endswith(".xlsx"):
            raise ValidationError(_("El archivo debe tener extensión .xlsx."))
        return content

    @staticmethod
    def _normalize_header(value):
        return re.sub(r"\s+", " ", str(value or "").strip()).upper()

    def _normalize_sku(self, value, row_number):
        if isinstance(value, bool) or value in (None, ""):
            raise ValueError(_("Fila %s: SKU está vacío.") % row_number)
        if isinstance(value, float):
            if not math.isfinite(value) or not value.is_integer():
                raise ValueError(_("Fila %s: SKU debe contener únicamente dígitos enteros.") % row_number)
            text = str(int(value))
        elif isinstance(value, int):
            text = str(value)
        else:
            text = str(value).strip()
        if not re.fullmatch(r"[0-9]+", text):
            raise ValueError(_("Fila %s: SKU debe contener únicamente dígitos (0-9).") % row_number)
        digit_length = self.env["product.product"]._get_sku_digit_length()
        if len(text) > digit_length:
            raise ValueError(
                _("Fila %(row)s: SKU '%(sku)s' supera los %(digits)s dígitos configurados.",
                  row=row_number, sku=text, digits=digit_length)
            )
        return text.zfill(digit_length)

    @staticmethod
    def _decimal_value(value, label, row_number):
        if isinstance(value, bool) or value in (None, ""):
            raise ValueError(_("Fila %(row)s: %(field)s está vacío.", row=row_number, field=label))
        text = str(value).strip().replace(" ", "")
        if "," in text and "." not in text:
            text = text.replace(",", ".")
        try:
            number = Decimal(text)
        except (InvalidOperation, ValueError):
            raise ValueError(
                _("Fila %(row)s: %(field)s debe ser un número válido.", row=row_number, field=label)
            ) from None
        if not number.is_finite():
            raise ValueError(_("Fila %(row)s: %(field)s debe ser un número finito.", row=row_number, field=label))
        if number <= 0:
            raise ValueError(_("Fila %(row)s: %(field)s debe ser mayor que cero.", row=row_number, field=label))
        return number

    def _resolve_pricelist_columns(self, header_cells):
        """header_cells: celdas después de la columna SKU. Devuelve lista de
        (col_index, pricelist) o lanza ValidationError si algún encabezado no
        coincide con ninguna pricelist existente."""
        headers = [self._normalize_header(cell.value) for cell in header_cells]
        if not any(headers):
            raise ValidationError(_("El archivo no tiene columnas de listas de precios."))

        pricelists = self.env["product.pricelist"].with_context(active_test=False).search([])
        by_name = {}
        for pricelist in pricelists:
            by_name.setdefault(self._normalize_header(pricelist.name), pricelist)

        columns = []
        unknown = []
        for index, header in enumerate(headers):
            if not header:
                continue
            pricelist = by_name.get(header)
            if not pricelist:
                unknown.append(header)
                continue
            columns.append((index, pricelist))

        if unknown:
            raise ValidationError(
                _(
                    "No se encontró ninguna lista de precios con el nombre de columna: %s. "
                    "Verifique que el encabezado coincida exactamente con el nombre de la lista."
                ) % ", ".join(sorted(set(unknown)))
            )
        return columns

    def _parse_workbook(self, content):
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                entries = archive.infolist()
                if len(entries) > MAX_ZIP_ENTRIES:
                    raise ValidationError(_("El archivo XLSX contiene demasiados elementos internos."))
                if sum(entry.file_size for entry in entries) > MAX_UNCOMPRESSED_SIZE:
                    raise ValidationError(_("El contenido descomprimido del XLSX supera el límite de 50 MB."))
        except zipfile.BadZipFile:
            raise ValidationError(
                _("No se pudo leer el archivo. Verifique que sea un XLSX válido.")
            ) from None
        try:
            workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=False)
        except (InvalidFileException, OSError, ValueError, KeyError):
            raise ValidationError(_("No se pudo leer el archivo. Verifique que sea un XLSX válido.")) from None

        try:
            sheet = workbook.active
            header_row = next(sheet.iter_rows(min_row=1, max_row=1), ())
            if not header_row or self._normalize_header(header_row[0].value) != SKU_HEADER:
                raise ValidationError(
                    _("La primera celda de la primera fila debe ser '%s'.") % SKU_HEADER
                )
            pricelist_columns = self._resolve_pricelist_columns(header_row[1:])

            if sheet.max_row - 1 > MAX_DATA_ROWS:
                raise ValidationError(
                    _("El archivo supera el máximo permitido de %s filas de datos.") % MAX_DATA_ROWS
                )

            parsed_cells = []
            errors = []
            rows_seen = 0
            for row_number, cells in enumerate(sheet.iter_rows(min_row=2), start=2):
                if all(cell.value in (None, "") for cell in cells):
                    continue
                rows_seen += 1
                if rows_seen > MAX_DATA_ROWS:
                    errors.append(_("El archivo supera el máximo permitido de %s filas de datos.") % MAX_DATA_ROWS)
                    break
                if any(cell.data_type == "f" for cell in cells):
                    errors.append(_("Fila %s: no se permiten fórmulas; use valores fijos.") % row_number)
                    continue
                try:
                    sku = self._normalize_sku(cells[0].value, row_number)
                except ValueError as error:
                    errors.append(str(error))
                    continue

                for col_index, pricelist in pricelist_columns:
                    if col_index + 1 >= len(cells):
                        continue
                    cell_value = cells[col_index + 1].value
                    if cell_value in (None, ""):
                        continue
                    try:
                        price = self._decimal_value(cell_value, pricelist.display_name, row_number)
                    except ValueError as error:
                        errors.append(str(error))
                        continue
                    parsed_cells.append({
                        "row_number": row_number,
                        "sku": sku,
                        "pricelist_id": pricelist.id,
                        "pricelist_name": pricelist.display_name,
                        "new_price": float(price),
                    })
        finally:
            workbook.close()

        if not parsed_cells and not errors:
            errors.append(_("El archivo no contiene celdas de precio para actualizar."))
        return parsed_cells, errors

    def _validate_products(self, parsed_cells, errors):
        sku_values = list({cell["sku"] for cell in parsed_cells})
        products = self.env["product.product"].with_context(active_test=False).search([
            ("default_code", "in", sku_values),
        ])
        products_by_sku = {product.default_code: product for product in products}

        seen = {}
        valid_cells = []
        for cell in parsed_cells:
            product = products_by_sku.get(cell["sku"])
            if not product:
                errors.append(
                    _("Fila %(row)s: no existe un producto con SKU %(sku)s.",
                      row=cell["row_number"], sku=cell["sku"])
                )
                continue
            if not product.active:
                errors.append(
                    _("Fila %(row)s: el producto con SKU %(sku)s está archivado.",
                      row=cell["row_number"], sku=cell["sku"])
                )
                continue
            key = (product.id, cell["pricelist_id"])
            if key in seen:
                if seen[key]["new_price"] != cell["new_price"]:
                    errors.append(
                        _(
                            "Fila %(row)s: el SKU %(sku)s ya tiene un precio distinto para "
                            "%(pricelist)s más arriba en el archivo.",
                            row=cell["row_number"], sku=cell["sku"], pricelist=cell["pricelist_name"],
                        )
                    )
                continue
            cell["product"] = product
            seen[key] = cell
            valid_cells.append(cell)
        return valid_cells

    def action_validate_file(self):
        self.ensure_one()
        content = self._decoded_file()
        parsed_cells, errors = self._parse_workbook(content)
        valid_cells = self._validate_products(parsed_cells, errors)
        if errors:
            shown_errors = errors[:50]
            message = "\n".join("• %s" % error for error in shown_errors)
            if len(errors) > len(shown_errors):
                message += "\n" + _("… y %s error(es) adicional(es).") % (len(errors) - len(shown_errors))
            raise ValidationError(_("No se puede importar el archivo:\n%s") % message)

        commands = [(5, 0, 0)]
        for cell in valid_cells:
            product = cell["product"]
            pricelist = self.env["product.pricelist"].browse(cell["pricelist_id"])
            current_price = pricelist._get_product_price(product, 1.0)
            commands.append((0, 0, {
                "row_number": cell["row_number"],
                "sku": cell["sku"],
                "product_id": product.id,
                "pricelist_id": cell["pricelist_id"],
                "current_price": current_price,
                "new_price": cell["new_price"],
            }))
        self.write({
            "preview_line_ids": commands,
            "validated_file_hash": hashlib.sha256(content).hexdigest(),
            "state": "preview",
        })
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_back(self):
        self.ensure_one()
        self.write({
            "state": "upload",
            "validated_file_hash": False,
            "preview_line_ids": [(5, 0, 0)],
        })
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_import(self):
        self.ensure_one()
        content = self._decoded_file()
        if self.state != "preview" or not self.preview_line_ids:
            raise UserError(_("Valide el archivo antes de importarlo."))
        if hashlib.sha256(content).hexdigest() != self.validated_file_hash:
            raise ValidationError(
                _("El archivo cambió después de validarse. Vuelva a generar la vista previa.")
            )
        inactive = self.preview_line_ids.filtered(lambda line: not line.product_id.active)
        if inactive:
            raise ValidationError(
                _("Uno o más productos cambiaron después de validar el archivo. Vuelva a generar la vista previa.")
            )

        lines = [
            {
                "product_id": line.product_id.id,
                "pricelist_id": line.pricelist_id.id,
                "new_price": line.new_price,
            }
            for line in self.preview_line_ids
        ]
        result = self.env["product.pricelist.item"]._boson_bulk_apply_price_updates(lines)
        message = _(
            "Importación completada: %(updated)s modificado(s), %(created)s creado(s), "
            "%(removed)s eliminado(s) (coincidían con catálogo), %(unchanged)s sin cambio.",
            **result,
        )
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {"title": _("Importación de precios"), "message": message, "type": "success"},
        }

    def action_download_template(self):
        self.ensure_one()
        pricelists = self._operational_pricelists()
        headers = [SKU_HEADER] + pricelists.mapped("name")

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Precios"
        sheet.append(headers)
        sample_row = ["000001"] + ["" for _ in pricelists]
        sheet.append(sample_row)
        header_fill = PatternFill("solid", fgColor="6F2C5C")
        for cell in sheet[1]:
            cell.font = Font(color="FFFFFF", bold=True)
            cell.fill = header_fill
        sheet.column_dimensions["A"].width = 16
        for index in range(len(pricelists)):
            sheet.column_dimensions[chr(ord("B") + index)].width = 18
        sheet.freeze_panes = "A2"
        sheet["A2"].number_format = "@"
        stream = io.BytesIO()
        workbook.save(stream)
        workbook.close()
        self.write({
            "template_file": base64.b64encode(stream.getvalue()),
            "template_filename": "plantilla_precios.xlsx",
        })
        return {
            "type": "ir.actions.act_url",
            "url": (
                "/web/content?model=%s&id=%s&field=template_file"
                "&filename_field=template_filename&download=true"
            ) % (self._name, self.id),
            "target": "self",
        }


class BosonPricelistBulkUpdateXlsxPreview(models.TransientModel):
    _name = "boson.pricelist.bulk.update.xlsx.preview"
    _description = "Vista previa de importación Excel de precios"
    _order = "row_number, id"

    wizard_id = fields.Many2one(
        "boson.pricelist.bulk.update.xlsx.wizard", required=True, ondelete="cascade"
    )
    row_number = fields.Integer(string="Fila", readonly=True)
    sku = fields.Char(string="SKU", readonly=True)
    product_id = fields.Many2one("product.product", string="Producto", readonly=True)
    pricelist_id = fields.Many2one("product.pricelist", string="Lista de precios", readonly=True)
    current_price = fields.Float(string="Precio actual", digits=(16, 2), readonly=True)
    new_price = fields.Float(string="Precio nuevo", digits=(16, 2), readonly=True)
