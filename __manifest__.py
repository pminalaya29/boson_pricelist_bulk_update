{
    "name": "Boson Pricelist Bulk Update",
    "version": "18.0.1.0.0",
    "summary": "Actualización masiva de precios entre varias listas de precios "
    "(wizard manual e importación Excel)",
    "category": "Sales/Product",
    "author": "Boson",
    "license": "LGPL-3",
    "depends": ["product", "boson_sync_receiver"],
    "data": [
        "security/ir.model.access.csv",
        "wizard/boson_pricelist_bulk_update_wizard_views.xml",
        "wizard/boson_pricelist_bulk_update_xlsx_wizard_views.xml",
        "views/product_pricelist_item_search_views.xml",
    ],
    "installable": True,
    "application": False,
}
