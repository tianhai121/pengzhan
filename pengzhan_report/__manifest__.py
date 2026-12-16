{
    "name": "Pengzhan Invoices and Quotations",
    "version": "17.0.1.1.1",
    "license": "LGPL-3",
    "category": "Accounting",
    "depends": ["agt_fe_integration", "sale"],
    "external_dependencies": {"python": ["qrcode", "num2words"]},
    "data": ["data/banks.xml", "views/bank.xml", "views/journal.xml", "report/document.xml"],
    "installable": True,
}
