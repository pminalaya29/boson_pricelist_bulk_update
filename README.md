# Boson Pricelist Bulk Update

Actualiza precios fijos de varios SKU en varias listas de precios a la vez,
sin entrar lista por lista. Pensado para el flujo diario de 10-50 SKU en
oferta (p. ej. promociones de TikTok) sobre un catálogo de miles de SKU
repartido en una `product.pricelist` por sede, donde el precio de un mismo
SKU puede ser igual o distinto entre sedes.

No agrega ningún mecanismo de sincronización propio: reutiliza los hooks de
`create()`/`write()` sobre `product.pricelist.item` que ya expone
`boson_sync_receiver` para difundir el precio a las sedes correspondientes.

## Entradas

**Wizard manual** — para 1-2 SKU sueltos. Accesible desde Productos
(selección múltiple) o desde Ventas → Productos → *Actualización masiva de
precios*. Por defecto propone las listas de precios realmente en uso por
alguna sede activa (`boson.sync.store.pricelist_id`).

**Importación Excel** — para el lote diario. Ventas → Productos → *Importar
precios desde Excel*.

1. Descargar la plantilla (columnas generadas dinámicamente: `SKU` + una por
   cada lista de precios operativa vigente).
2. Llenar precio por SKU y lista; una celda vacía significa "no tocar esa
   combinación".
3. Cargar el archivo y generar la vista previa.
4. Revisar y confirmar en una sola operación.

## Reglas principales

- Solo archivos `.xlsx`, máximo 5 MB y 5000 filas de datos.
- El primer encabezado debe ser exactamente `SKU`; el resto deben coincidir
  con el nombre de una `product.pricelist` existente, si no la importación se
  bloquea antes de procesar ninguna fila.
- SKU numéricos se normalizan con la longitud configurada por
  `boson_product_sku_config`.
- No se admiten fórmulas.
- Mismo SKU repetido en el archivo para la misma lista con precios distintos
  bloquea el archivo.
- Cualquier error bloquea el archivo completo; no hay importaciones
  parciales.
- Reimportar el mismo archivo es idempotente: si el precio no cambió, no se
  reescribe ni se genera un evento de sync nuevo.

## Motor común

`product.pricelist.item._boson_bulk_apply_price_updates(lines)` — recibe una
lista de `{product_id, pricelist_id, new_price}`. Por cada combinación busca
un item existente (a nivel variante o a nivel plantilla) y lo actualiza; si
no existe, lo crea a nivel plantilla (`1_product`). La usan tanto el wizard
manual como el de Excel, para no duplicar la lógica de búsqueda/creación.
