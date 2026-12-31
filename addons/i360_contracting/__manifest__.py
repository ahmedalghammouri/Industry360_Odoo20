{
    "name": "Contracting: BOQ and Progress Claims",
    "version": "20.0.1.0.0",
    "category": "Services/Project",
    "summary": "Priced BOQ, certified quantities, retention, advance recovery and draft invoices",
    "author": "Industry360",
    "license": "LGPL-3",
    "depends": ["project_account", "project_stock_account"],
    "data": [
        "security/groups.xml",
        "security/ir.access.csv",
        "report/claim_report.xml",
        "views/contract_views.xml",
        "views/claim_views.xml",
        "views/other_views.xml",
    ],
    "application": True,
}
