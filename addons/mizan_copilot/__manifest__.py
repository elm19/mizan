{  # noqa: B018 (a manifest is one dictionary)
    "name": "Mizan — Copilote",
    "version": "20.0.1.0.0",
    "category": "Supply Chain/Purchase",
    "summary": "Interroger les données d'achat, de vente et de stock en langage naturel",
    "author": "Projet Mizan (ENSAM Meknès)",
    "license": "LGPL-3",
    "depends": ["base_setup", "purchase"],
    "data": [
        "security/mizan_security.xml",
        "views/res_config_settings_views.xml",
        "views/menus.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "mizan_copilot/static/src/copilot_panel/**/*",
            "mizan_copilot/static/src/settings/**/*",
        ],
    },
    "application": True,
}
