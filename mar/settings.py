

SPECTACULAR_SETTINGS = {
    'TITLE': 'Chimera API',
    'DESCRIPTION': 'Server properties query API (inventory, businesscontinuity, discrepancies)',
    'VERSION': '1.0.0',
    'SERVE_INCLUDE_SCHEMA': False,
    'SECURITY': [{'tokenAuth': []}],
    'COMPONENT_SPLIT_REQUEST': True,
    'POSTPROCESSING_HOOKS': [
        'drf_spectacular.hooks.postprocess_schema_enums',
        'api.schema_hooks.remove_cookie_auth',
        'api.schema_hooks.add_inventory_annotations_api',
    ],
    'APPEND_COMPONENTS': {
        'securitySchemes': {
            'tokenAuth': {
                'type': 'apiKey',
                'in': 'header',
                'name': 'Authorization',
                'description': 'Token-based authentication. Enter: **Token &lt;your_token&gt;**',
            }
        }
    },
}
