"""Schedpatch v2: patching table (patching.PatchingServer) enriched with inventory fields.

One row per patching server (SERVERNAME), expandable into its inventory rows (one per application).
Fields flagged "model_extra": "inventory" in field_labels.json are read from inventory.Server,
joined on SERVERNAME = SERVER_ID (both uppercase).
"""
import datetime
import json
import os
import socket
from collections import defaultdict
from threading import Lock

from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db import connection
from django.db.models import Count, F, Max, Min, Q
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from accessrights.helpers import has_perm
from inventory.models import Server
from inventory.views import (
    _apply_char_date_filter, build_filters_from_request, construct_query, create_page_wrapper,
)
from patching.models import PatchingImportStatus, PatchingServer
from .campaigns import CAMPAIGN_PERMISSION, get_campaigns_config, year_choices

app_name = __package__.split('.')[-1]

KEY_FIELD = 'SERVERNAME'
INVENTORY_EXTRA = 'inventory'  # value of model_extra for fields living on inventory.Server
LISTBOX_CACHE_PREFIX = f'{app_name}_listbox_'
VARIABLE_PREVIEW_MAX = 5  # same rule as the inventory ServerGroupSummary


# Field labels (reloaded when the file changes)

_field_labels_cache = None
_field_labels_mtime = 0
_field_labels_lock = Lock()


def get_field_labels():
    """Return field_labels.json, cached until the file is modified."""
    global _field_labels_cache, _field_labels_mtime
    path = os.path.join(os.path.dirname(__file__), 'field_labels.json')
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return _field_labels_cache
    if _field_labels_cache is not None and mtime == _field_labels_mtime:
        return _field_labels_cache
    with _field_labels_lock:
        if _field_labels_cache is None or mtime != _field_labels_mtime:
            with open(path, encoding='utf-8') as f:
                _field_labels_cache = json.load(f)
            _field_labels_mtime = mtime
    return _field_labels_cache


def split_fields(json_data):
    """Return (patching_fields, inventory_fields) as lists, in field_labels.json order."""
    patch_fields, inv_fields = [], []
    for name, info in json_data.get('fields', {}).items():
        (inv_fields if info.get('model_extra') == INVENTORY_EXTRA else patch_fields).append(name)
    return patch_fields, inv_fields


# Listboxes

def distinct_values(field, inv_fields):
    """Distinct non-empty values of a field, from the patching or the inventory table (cached 1h)."""
    cache_key = LISTBOX_CACHE_PREFIX + field
    values = cache.get(cache_key)
    if values is None:
        model = Server if field in inv_fields else PatchingServer
        table = connection.ops.quote_name(model._meta.db_table)
        column = connection.ops.quote_name(model._meta.get_field(field).column)
        with connection.cursor() as cursor:
            cursor.execute(
                f'SELECT DISTINCT {column} FROM {table} '
                f"WHERE {column} IS NOT NULL AND {column} != '' ORDER BY {column}"
            )
            values = [row[0] for row in cursor.fetchall()]
        # EMPTY at the end, like the inventory
        if any(v.upper() == 'EMPTY' for v in values):
            values = [v for v in values if v.upper() != 'EMPTY'] + ['EMPTY']
        cache.set(cache_key, values, 3600)
    return values


def load_listbox_values(json_data, inv_fields):
    """Distinct values of every listbox field."""
    return {field: distinct_values(field, inv_fields)
            for field, info in json_data.get('fields', {}).items() if info.get('listbox')}


def campaign_form_options(json_data, inv_fields):
    """Scopes, criteria (with their values) and years offered by the campaign modal."""
    config = get_campaigns_config()
    fields = json_data.get('fields', {})

    def field_label(name):
        return fields.get(name, {}).get('displayname', name)

    def term_label(term):
        # construct_query syntax: @ = exact, ! = exclusion
        if term.startswith(('!@', '@!')):
            return f'not {term[2:]}'
        if term.startswith('!'):
            return f'not *{term[1:]}*'
        return term[1:] if term.startswith('@') else f'*{term}*'

    scopes = []
    for key, scope in config.get('scopes', {}).items():
        imposed = [f"{field_label(f)}: {', '.join(term_label(v) for v in values)}"
                   for f, values in scope.get('filters', {}).items()]
        scopes.append({'key': key, 'label': scope.get('label', key), 'color': scope.get('color', '#888'),
                       'imposed': ' | '.join(imposed)})
    criteria = [{'field': f, 'label': info.get('label', field_label(f)), 'values': distinct_values(f, inv_fields)}
                for f, info in config.get('criteria', {}).items()]
    return {'scopes': scopes, 'criteria': criteria, 'years': year_choices(config),
            'calendar': config.get('calendar', {})}


# Filtering

def apply_filters(queryset, filters, inv_fields):
    """
    Filter PatchingServer rows. Filters on inventory fields apply to inventory rows (all of them
    on the same row, like the inventory page) and keep the servers having at least one matching row.
    Return (queryset, inventory_rows): inventory_rows is the filtered Server queryset, None without inventory filter.
    """
    inv_set = set(inv_fields)
    patch_q = Q()
    inv_qs = None

    for key, values in filters.items():
        if not values:
            continue
        if key.endswith(('__gte', '__lte')):
            field_name, lookup = key.rsplit('__', 1)
        else:
            field_name, lookup = key, None
        is_inv = field_name in inv_set
        if is_inv and inv_qs is None:
            inv_qs = Server.objects.all()

        if lookup:
            try:
                iso = datetime.datetime.strptime(values[0], '%Y-%m-%d').date().isoformat()
            except (ValueError, TypeError):
                # Non-date value: exact match on the raw field (same as the inventory)
                q = Q(**{field_name: values[0]})
                if is_inv:
                    inv_qs = inv_qs.filter(q)
                else:
                    patch_q &= q
                continue
            if is_inv:
                inv_qs = _apply_char_date_filter(inv_qs, field_name, lookup, iso)
            else:
                queryset = _apply_char_date_filter(queryset, field_name, lookup, iso)
        else:
            q = construct_query(field_name, values)
            if is_inv:
                inv_qs = inv_qs.filter(q)
            else:
                patch_q &= q

    if patch_q:
        queryset = queryset.filter(patch_q)
    if inv_qs is not None:
        queryset = queryset.filter(SERVERNAME__in=inv_qs.values('SERVER_ID'))
    return queryset, inv_qs


def paginate_sorted(queryset, sort_field, sort_order, inv_fields, page_size, page_number):
    """
    Return (page, patch_rows) for the requested sort.
    Patching field: sorted in SQL. Inventory field: min/max value over the server's rows, computed with
    one GROUP BY and sorted in Python (inventory_server.SERVER_ID has no index: a correlated subquery
    per patching row is far too slow).
    """
    asc = sort_order == 'asc'
    if sort_field not in inv_fields:
        expr = F(sort_field).asc(nulls_last=True) if asc else F(sort_field).desc(nulls_last=True)
        page = Paginator(queryset.order_by(expr, KEY_FIELD), page_size).get_page(page_number)
        return page, list(page)

    agg = Min if asc else Max
    names = list(queryset.values_list(KEY_FIELD, flat=True))
    sort_values = dict(
        Server.objects.filter(SERVER_ID__in=queryset.values(KEY_FIELD))
        .values('SERVER_ID').annotate(v=agg(sort_field)).values_list('SERVER_ID', 'v')
    )
    names.sort()  # tie-break on the server name (sorts are stable)
    with_value = [n for n in names if sort_values.get(n) not in (None, '')]
    without_value = [n for n in names if sort_values.get(n) in (None, '')]  # always last
    with_value.sort(key=lambda n: str(sort_values[n]), reverse=not asc)
    page = Paginator(with_value + without_value, page_size).get_page(page_number)
    rows = {p.SERVERNAME: p for p in PatchingServer.objects.filter(SERVERNAME__in=list(page))}
    return page, [rows[n] for n in page if n in rows]


# Grouping

def _str(value):
    return '' if value is None else str(value)


def build_groups(patch_rows, inv_qs, patch_fields, inv_fields):
    """
    Attach its inventory rows to each patching row. Constant/variable inventory fields are computed
    on the visible (filtered) rows, so the summary matches what the expanded rows show.
    """
    names = [p.SERVERNAME for p in patch_rows]
    if not names:
        return []

    rows_qs = (inv_qs if inv_qs is not None else Server.objects.all()).filter(SERVER_ID__in=names)
    rows_qs = rows_qs.order_by('SERVER_ID', 'APP_NAME_VALUE', 'id').values('SERVER_ID', *inv_fields)
    inv_rows = defaultdict(list)
    for row in rows_qs:
        inv_rows[row['SERVER_ID']].append(row)

    # Total inventory rows per server: only differs from the visible count with an inventory filter
    totals = {}
    if inv_qs is not None:
        totals = dict(Server.objects.filter(SERVER_ID__in=names)
                      .values_list('SERVER_ID').annotate(n=Count('id')).values_list('SERVER_ID', 'n'))

    groups = []
    for patch in patch_rows:
        name = patch.SERVERNAME
        patch_values = {f: _str(getattr(patch, f, None)) for f in patch_fields}
        rows = inv_rows.get(name, [])
        count = len(rows)
        total = totals.get(name, count)

        constant = {f: v for f, v in patch_values.items() if v}
        variable = {}
        for f in inv_fields:
            values = []
            for row in rows:
                v = row.get(f)
                if v is not None and str(v) not in values:
                    values.append(str(v))
            if len(values) == 1:
                if values[0]:
                    constant[f] = values[0]
            elif len(values) > 1:
                variable[f] = {
                    'count': len(values),
                    'preview': f'{len(values)} values (>{VARIABLE_PREVIEW_MAX})'
                    if len(values) > VARIABLE_PREVIEW_MAX else ' | '.join(values),
                }

        instances = [{**{f: _str(row.get(f)) for f in inv_fields}, **patch_values} for row in rows]

        groups.append({
            'hostname': name,
            'count': count,  # 0 = server unknown in the inventory
            'total_count': total,
            'hidden_count': max(0, total - count),
            'has_hidden': total > count,
            'constant_fields': constant,
            'variable_fields': variable,
            'all_instances': instances,
        })
    return groups


# Views

@login_required
def server_view(request):
    """Grouped patching table, same layout as the inventory page."""
    json_data = get_field_labels()
    json_fields = json_data.get('fields', {})
    patch_fields, inv_fields = split_fields(json_data)

    filters = build_filters_from_request(request, json_data)
    queryset, inv_qs = apply_filters(PatchingServer.objects.all(), filters, inv_fields)

    sort_field = request.GET.get('sort', KEY_FIELD)
    sort_order = 'desc' if request.GET.get('order') == 'desc' else 'asc'
    if sort_field not in json_fields:
        sort_field = KEY_FIELD
    try:
        page_size = int(request.GET.get('page_size', 50))
    except ValueError:
        page_size = 50
    page, patch_rows = paginate_sorted(queryset, sort_field, sort_order, inv_fields,
                                       page_size, request.GET.get('page'))

    groups = build_groups(patch_rows, inv_qs, patch_fields, inv_fields)
    page_obj = create_page_wrapper(groups, page)

    visible_columns = request.GET.get('visible_columns', '')

    model_fields = [{
        'name': name,
        'is_hostname': name == KEY_FIELD,
    } for name in json_fields]

    listbox_values = load_listbox_values(json_data, inv_fields)
    table_fields = [{
        'name': key,
        'displayname': val.get('displayname', key),
        'inputname': val.get('inputname', key),
        'listbox': listbox_values.get(key, '') if val.get('listbox') else '',
        'listboxmsg': val.get('listboxmsg', 'Select an option'),
        'listid': val.get('listid', 'missingid'),
        'fieldtype': val.get('fieldtype', ''),
    } for key, val in json_fields.items()]

    categories = json_data.get('categories', {})
    grouped = defaultdict(list)
    for key, val in json_fields.items():
        section = val.get('selectionsection', '').strip()
        if section in categories:
            grouped[section].append({
                'key': key,
                'displayname': val.get('displayname', '').strip() or key,
                'ischecked': val.get('ischecked') == 'True',
                'ischeckeddisabled': val.get('ischeckeddisabled') == 'True',
            })
    category_fields = [{'category': cat, 'title': title, 'fields': grouped[cat]}
                       for cat, title in categories.items() if cat in grouped]

    # Data for the details modal (double click on the server name)
    servers_data = {}
    instances_data = {}
    for g in groups:
        servers_data[g['hostname']] = {
            name: g['constant_fields'].get(name) or g['variable_fields'].get(name) or None
            for name in json_fields
        }
        if g['count'] > 1:
            for i, inst in enumerate(g['all_instances'], start=1):
                instances_data[f"{g['hostname']}_instance_{i}"] = inst

    context = {
        'page_obj': page_obj,
        'table_fields': table_fields,
        'category_fields': category_fields,
        'model_fields': model_fields,
        'key_field': KEY_FIELD,
        'appname': app_name,
        'page_size': page_size,
        'json_data': json.dumps(json_data),
        'servers_data': servers_data,
        'instances_data': instances_data,
        'last_status': PatchingImportStatus.objects.order_by('-date_import').first(),
        'localhostname': socket.gethostname(),
        'visible_columns': visible_columns,
        'sort_field': sort_field,
        'sort_order': sort_order,
        'can_edit_campaigns': has_perm(request.user, CAMPAIGN_PERMISSION),
        'campaign_options': campaign_form_options(json_data, inv_fields),
    }
    return render(request, f'{app_name}/servers.html', context)


@login_required
@require_http_methods(['GET'])
def api_column_data(request):
    """Lazy loading of columns for the servers of the current page (same JSON shape as the inventory)."""
    columns = [c.strip() for c in request.GET.get('columns', '').split(',') if c.strip()]
    if not columns:
        return JsonResponse({'error': 'No columns specified'}, status=400)

    json_data = get_field_labels()
    invalid = [c for c in columns if c not in json_data.get('fields', {})]
    if invalid:
        return JsonResponse({'error': f'Invalid columns: {invalid}'}, status=400)

    hostnames = [h.strip() for h in request.GET.get('hostnames', '').split(',') if h.strip()]
    if not hostnames:
        return JsonResponse({'data': {}})

    patch_fields, inv_fields = split_fields(json_data)
    # Same inventory filters as the page, so the instances match the detail rows
    _, inv_qs = apply_filters(PatchingServer.objects.none(), build_filters_from_request(request, json_data), inv_fields)

    patch_rows = list(PatchingServer.objects.filter(SERVERNAME__in=hostnames))
    data = {}
    for g in build_groups(patch_rows, inv_qs, patch_fields, inv_fields):
        data[g['hostname']] = {
            'instances': [{c: inst.get(c, '') for c in columns} for inst in g['all_instances']],
            'constant_fields': {c: g['constant_fields'][c] for c in columns if c in g['constant_fields']},
            'variable_fields': {c: g['variable_fields'][c] for c in columns if c in g['variable_fields']},
        }
    return JsonResponse({'data': data, 'columns': columns, 'hostnames': hostnames})
