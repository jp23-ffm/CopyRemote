def remove_cookie_auth(result, generator, request, public):
    """Remove cookieAuth (SessionAuthentication) from the OpenAPI schema.
    Session auth works automatically via browser cookies and does not need
    to appear in the Swagger UI 'Available Authorizations' dialog.
    """
    schemes = result.get('components', {}).get('securitySchemes', {})
    schemes.pop('cookieAuth', None)

    for path in result.get('paths', {}).values():
        for operation in path.values():
            if isinstance(operation, dict) and 'security' in operation:
                operation['security'] = [
                    s for s in operation['security'] if 'cookieAuth' not in s
                ]

    return result


# --- Inventory annotations API (plain Django view, invisible to drf-spectacular) ---

_ANNOTATION_ENTRY_SCHEMA = {
    'type': 'object',
    'properties': {
        'id': {'type': 'integer'},
        'text': {'type': 'string'},
        'type': {'type': 'string', 'example': 'OBSO'},
        'servicenow': {'type': 'string'},
        'status': {'type': 'string', 'enum': ['open', 'resolved']},
        'user': {'type': 'string', 'description': 'Creator'},
        'date': {'type': 'string', 'format': 'date-time'},
        'resolved_by': {'type': 'string'},
        'resolved_at': {'type': 'string', 'description': 'ISO date-time, empty if open'},
        'resolution_note': {'type': 'string'},
        'edited_by': {'type': 'string'},
        'edited_at': {'type': 'string', 'description': 'ISO date-time, empty if never edited'},
        'obso': {'$ref': '#/components/schemas/AnnotationObso'},
        'text_is_auto': {'type': 'boolean', 'description': 'OBSO only: text generated from the OBSO details'},
    },
}

_ANNOTATION_COMPONENTS = {
    'AnnotationObso': {
        'type': 'object',
        'description': 'Only for type OBSO',
        'required': ['product'],
        'properties': {
            'category': {'type': 'string', 'enum': ['OS', 'SOFTWARE', 'DATABASE', 'MIDDLEWARE', 'HARDWARE', 'FIRMWARE']},
            'product': {'type': 'string', 'example': 'Windows Server'},
            'version': {'type': 'string', 'example': '2012 R2'},
            'eol_date': {'type': 'string', 'format': 'date', 'example': '2023-10-10'},
            'target': {'type': 'string', 'example': 'Upgrade to Windows Server 2022'},
        },
    },
    'AnnotationCreate': {
        'type': 'object',
        'required': ['SERVER_ID'],
        'properties': {
            'SERVER_ID': {'type': 'string', 'description': 'Case-insensitive, resolved to the inventory SERVER_ID'},
            'notes': {'type': 'string', 'description': 'Text; optional for OBSO (generated from the details)'},
            'type': {'type': 'string', 'enum': ['ERROR', 'INFO', 'WARNING', 'OBSO', 'OTHER', ''],
                     'description': 'Any other value is stored as OTHER, the value being kept as a [prefix] of the text'},
            'servicenow': {'type': 'string', 'example': 'RITM0012345'},
            'obso': {'$ref': '#/components/schemas/AnnotationObso'},
        },
    },
    'AnnotationEntry': _ANNOTATION_ENTRY_SCHEMA,
}

_ERROR_RESPONSE = {
    'content': {'application/json': {'schema': {'type': 'object', 'properties': {
        'success': {'type': 'boolean', 'example': False}, 'error': {'type': 'string'}}}}},
}


def add_inventory_annotations_api(result, generator, request, public):
    """Document /inventory/api/annotations/ (PUT = add annotations, POST = read them) in the OpenAPI schema."""
    result.setdefault('components', {}).setdefault('schemas', {}).update(_ANNOTATION_COMPONENTS)
    common = {
        'tags': ['Annotations'],
        'security': [{'tokenAuth': []}],
    }
    result.setdefault('paths', {})['/inventory/api/annotations/'] = {
        'put': {
            **common,
            'operationId': 'inventory_annotations_create',
            'summary': 'Add annotations to servers',
            'description': (
                'Appends one annotation per item (existing annotations are never modified). '
                'The same server can appear several times. Items in error are skipped and listed in `errors`.'
            ),
            'requestBody': {'required': True, 'content': {'application/json': {
                'schema': {'type': 'array', 'items': {'$ref': '#/components/schemas/AnnotationCreate'}},
                'examples': {
                    'info': {'summary': 'Simple annotation', 'value': [
                        {'SERVER_ID': 'SRV001', 'type': 'INFO', 'notes': 'Migration planned', 'servicenow': 'RITM0012345'}]},
                    'obso': {'summary': 'OBSO annotation', 'value': [
                        {'SERVER_ID': 'SRV001', 'type': 'OBSO', 'obso': {
                            'category': 'OS', 'product': 'Windows Server', 'version': '2012 R2',
                            'eol_date': '2023-10-10', 'target': 'Upgrade to Windows Server 2022'}}]},
                },
            }}},
            'responses': {
                '200': {'description': 'Annotations added', 'content': {'application/json': {'schema': {
                    'type': 'object', 'properties': {
                        'success': {'type': 'boolean'},
                        'created': {'type': 'integer', 'description': 'Servers that had no annotation yet'},
                        'updated': {'type': 'integer', 'description': 'Servers that already had annotations'},
                        'errors': {'type': 'array', 'items': {'type': 'object', 'properties': {
                            'SERVER_ID': {'type': 'string'}, 'error': {'type': 'string'}}}},
                    }}}}},
                '400': {'description': 'Invalid JSON, not an array, or empty list', **_ERROR_RESPONSE},
                '401': {'description': 'Missing or invalid token', **_ERROR_RESPONSE},
            },
        },
        'post': {
            **common,
            'operationId': 'inventory_annotations_read',
            'summary': 'Read the annotations of servers',
            'description': 'Returns every annotation (open and resolved) of the given servers, most recent first.',
            'requestBody': {'required': True, 'content': {'application/json': {
                'schema': {'type': 'array', 'items': {'type': 'string'}, 'description': 'SERVER_IDs'},
                'example': ['SRV001', 'SRV002'],
            }}},
            'responses': {
                '200': {'description': 'Annotations by SERVER_ID', 'content': {'application/json': {'schema': {
                    'type': 'object', 'properties': {
                        'success': {'type': 'boolean'},
                        'annotations': {'type': 'object', 'additionalProperties': {
                            'type': 'array', 'items': {'$ref': '#/components/schemas/AnnotationEntry'}}},
                        'not_found': {'type': 'array', 'items': {'type': 'string'},
                                      'description': 'SERVER_IDs unknown in the inventory'},
                    }}}}},
                '400': {'description': 'Invalid JSON, not an array, or empty list', **_ERROR_RESPONSE},
                '401': {'description': 'Missing or invalid token', **_ERROR_RESPONSE},
            },
        },
    }
    return result
