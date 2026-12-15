import csv
import datetime
import django
import io
import json
import logging
import os
import time
import threading
import uuid
import socket
from functools import lru_cache

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.core.cache import cache
from django.db import models, transaction, connection, close_old_connections
from django.db.models import Q, F, Case, When, Count, OuterRef, Subquery, Min, Max
from django.db.models.functions import Upper
from django.http import FileResponse, JsonResponse, HttpResponse, HttpResponseRedirect, StreamingHttpResponse, QueryDict
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from django.views.decorators.csrf import csrf_exempt

from accessrights.helpers import has_perm
from businesscontinuity.models import ServerUnique
from common.views import generate_charts
from userapp.models import UserProfile, SavedSearch, SavedOptions, UserPermissions, SavedChart, SavedHistoryQuery
from .exports import generate_csv, generate_csv_grouped, generate_excel, generate_excel_grouped, clean_value, EXPORT_DIR
from .models import Server, ServerGroupSummary, ServerAnnotation, AnnotationEntry, AnnotationBulkLog, sync_annotation_cache, ImportStatus, FieldSnapshot, FieldSnapshotFiltered, SnapshotStatus, ServerHistory
from .forms import AnnotationForm, CsvUploadForm
from .annotation_bulk import parse_changes, run_bulk_action
from .polling_job import start_job, update_job, finish_job, fail_job, get_job_response

from collections import defaultdict
from urllib.parse import urlencode, parse_qs, unquote
from threading import Lock


app_name = __package__.split('.')[-1]
logger = logging.getLogger('inventory')

# Keep IN(...) clauses well under SQLite's bound-variable limit (32766 on
# SQLite >= 3.32, which Django 6 / modern Python bundle). Too small a chunk
# turns one query into hundreds of sequential round-trips and becomes the
# actual bottleneck — 5000 stays safely under the limit while keeping the
# round-trip count low even for very large exports.
QUERY_CHUNK_SIZE = 5000

# Caps how many exports can stream their file at once, per gunicorn worker
# process, so concurrent big exports don't stack their memory usage.
_EXPORT_SEMAPHORE = threading.Semaphore(2)


def _chunked(seq, size):
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


# Global cache for field labels with thread-safe access
_field_labels_cache = None
_field_labels_file_mtime = 0
_cache_lock = Lock()


def get_field_labels():
    # Cache field_labels.json with update when the file changes, Thread-safe for Gunicorn

    global _field_labels_cache, _field_labels_file_mtime
    
    json_path = os.path.join(os.path.dirname(__file__), 'field_labels.json')
    
    try:
        current_file_mtime = os.path.getmtime(json_path)
    except OSError:
        return _field_labels_cache

    if _field_labels_cache is not None and current_file_mtime == _field_labels_file_mtime:
        return _field_labels_cache
    
    with _cache_lock:
        try:
            current_file_mtime = os.path.getmtime(json_path)
        except OSError:
            return _field_labels_cache
        
        if _field_labels_cache is not None and current_file_mtime == _field_labels_file_mtime:
            return _field_labels_cache
        
        try:
            with open(json_path, 'r', encoding="utf-8") as f:
                _field_labels_cache = json.load(f)
            
            _field_labels_file_mtime = current_file_mtime
            
        except (OSError, json.JSONDecodeError) as e:
            return _field_labels_cache
    
    return _field_labels_cache


def invalidate_field_labels_cache():
    # Call this when field_labels.json is modified
    global _field_labels_cache, _field_labels_file_mtime
    with _cache_lock:
        _field_labels_cache = None
        _field_labels_file_mtime = 0


# Listbox caching

def get_all_listbox_fields(json_data):
    # Extract all fields that need listbox values
    listbox_fields = []
    for key, val in json_data.get('fields', {}).items():
        if val.get('listbox'):
            listbox_fields.append(key)
    return listbox_fields


def get_serverunique_fields(json_data=None):
    if json_data is None:
        json_data = get_field_labels()
    return {k for k, v in json_data.get('fields', {}).items() if v.get('model_extra') == 'serverunique'}


def batch_load_listbox_values(listbox_fields, su_fields=None, force_refresh=False):
    # Load all listbox values in a single optimized query batch

    su_fields = su_fields or set()
    cache_key_prefix = 'listbox_'
    result = {}
    fields_to_query = []

    # Check cache first
    for field in listbox_fields:
        cache_key = f'{cache_key_prefix}{field}'
        if not force_refresh:
            cached = cache.get(cache_key)
            if cached is not None:
                result[field] = cached
                continue
        fields_to_query.append(field)

    if not fields_to_query:
        return result

    # Batch query for all uncached fields using raw SQL for efficiency
    with connection.cursor() as cursor:
        for field in fields_to_query:
            # Use the correct table based on whether this is a BC field
            table = 'businesscontinuity_serverunique' if field in su_fields else 'inventory_server'
            cursor.execute(f'''
                SELECT DISTINCT "{field}"
                FROM {table}
                WHERE "{field}" IS NOT NULL AND "{field}" != ''
                ORDER BY "{field}"
            ''')
            values = [row[0] for row in cursor.fetchall()]

            # Sort with EMPTY at end
            if any(v and v.upper() == "EMPTY" for v in values):
                values = [v for v in values if v and v.upper() != "EMPTY"]
                values.sort()
                values.append("EMPTY")

            result[field] = values

            # Cache for 1 hour
            cache.set(f'{cache_key_prefix}{field}', values, 3600)

    return result


def construct_query(key, terms):
    """
    Build the Q object of one filtered column.
    Values (plain = contains, @ = exact) are alternatives: OR. Exclusions (! = contains,
    !@ or @! = exact) apply to all of them: AND. The order of the terms does not matter.
    """
    include = Q()
    exclude = Q()
    for term in terms:
        if not term:  # "A,,B" in a URL or saved search: an empty term would match every row
            continue
        if term.startswith(('!@', '@!')):
            exclude &= ~Q(**{f'{key}__iexact': term[2:]})
        elif term.startswith('@'):
            include |= Q(**{f'{key}__iexact': term[1:]})
        elif term.startswith('!'):
            exclude &= ~Q(**{f'{key}__icontains': term[1:]})
        else:
            include |= Q(**{f'{key}__icontains': term})
    return include & exclude


def create_permanent_filter_query(json_data, selected_option):
    # Create a permanent filter query based on predefined filters in JSON configuration

    permanent_filters = json_data.get("permanentfilters", {})
    permanent_filter_attributes = permanent_filters.get(selected_option) if selected_option else None

    overall_query = Q()

    if permanent_filter_attributes:
        for key, value in permanent_filter_attributes.items():
            terms = [value] if isinstance(value, str) else value
            query = construct_query(key, terms)
            overall_query &= query

    return overall_query, permanent_filters, permanent_filter_attributes


def build_filters_from_request(request, json_data):
    # Build filters dictionary from request parameters

    filters = {}

    for field_key, field_info in json_data['fields'].items():
        input_name = field_info.get('inputname')
        if not input_name:
            continue
        if field_info.get('fieldtype') == 'date':
            date_from = request.GET.get(f'{input_name}_from', '').strip()
            date_to = request.GET.get(f'{input_name}_to', '').strip()
            if date_from:
                filters[f'{field_key}__gte'] = [date_from]
            if date_to:
                filters[f'{field_key}__lte'] = [date_to]
        else:
            filter_value = request.GET.get(input_name, '').split(',')
            filters[field_key] = [v for v in filter_value if v]                

    return filters


def _apply_char_date_filter(queryset, field_name, lookup, iso_value):
    """Add a WHERE clause comparing a dd.mm.yyyy or yyyy-mm-ddT... CharField against an ISO date string."""
    op = '>=' if lookup == 'gte' else '<='
    if connection.vendor == 'sqlite':
        sql = (
            f'(CASE '
            f'WHEN "{field_name}" GLOB \'??.??.????\' THEN '
            f'SUBSTR("{field_name}", 7, 4) || \'-\' || SUBSTR("{field_name}", 4, 2) || \'-\' || SUBSTR("{field_name}", 1, 2) '
            f'WHEN "{field_name}" GLOB \'????-??-??T*\' THEN SUBSTR("{field_name}", 1, 10) '
            f'ELSE NULL END) {op} %s'
        )
    else:
        sql = (
            f'(CASE '
            f'WHEN "{field_name}" ~ \'^\\d{{2}}\\.\\d{{2}}\\.\\d{{4}}$\' THEN '
            f'SUBSTR("{field_name}", 7, 4) || \'-\' || SUBSTR("{field_name}", 4, 2) || \'-\' || SUBSTR("{field_name}", 1, 2) '
            f'WHEN "{field_name}" ~ \'^\\d{{4}}-\\d{{2}}-\\d{{2}}T\' THEN SUBSTR("{field_name}", 1, 10) '
            f'ELSE NULL END) {op} %s'
        )
    return queryset.extra(where=[sql], params=[iso_value])


# Annotation status filter of the inventory (listbox in the Annotation column header, GET param below).
ANNOTATION_STATUS_PARAM = 'annotationstatus'
ANNOTATION_STATUS_FILTERS = [
    ('OPEN', 'Any open annotation'),
    ('RESOLVED', 'Any resolved annotation'),
    ('OBSO_OPEN', 'Open OBSO'),
    ('OBSO_PASSED', 'OBSO EOL passed'),
    ('OBSO_RESOLVED', 'Resolved OBSO'),
]


def apply_annotation_text_filter(queryset, raw_value):
    """Text filter of the Annotation column: matches the latest annotation text (ServerAnnotation.notes)."""
    terms = [t for t in (raw_value or '').split(',') if t]
    if not terms:
        return queryset
    server_ids = ServerAnnotation.objects.filter(construct_query("notes", terms)).values_list('SERVER_ID', flat=True)
    return queryset.filter(SERVER_ID__in=server_ids)


def apply_annotation_status_filter(queryset, raw_value):
    """Keep the servers having at least one annotation entry matching one of the selected values (OR)."""
    keys = {v.strip().lstrip('@').upper() for v in (raw_value or '').split(',') if v.strip()}
    if not keys:
        return queryset

    conditions = {
        'OPEN': Q(status=AnnotationEntry.STATUS_OPEN),
        'RESOLVED': Q(status=AnnotationEntry.STATUS_RESOLVED),
        'OBSO_OPEN': Q(type=AnnotationEntry.TYPE_OBSO, status=AnnotationEntry.STATUS_OPEN),
        'OBSO_PASSED': Q(type=AnnotationEntry.TYPE_OBSO, status=AnnotationEntry.STATUS_OPEN,
                         obso_eol_date__lt=timezone.localdate()),
        'OBSO_RESOLVED': Q(type=AnnotationEntry.TYPE_OBSO, status=AnnotationEntry.STATUS_RESOLVED),
    }
    query = Q()
    for key in keys & conditions.keys():
        query |= conditions[key]
    if not query:
        return queryset.none()  # only unknown values: match nothing rather than silently ignore the filter

    server_ids = AnnotationEntry.objects.filter(query).values('SERVER_ID')
    return queryset.filter(SERVER_ID__in=server_ids)


def apply_filters_to_queryset(queryset, filters, su_fields=None):
    # Apply filters to a queryset

    su_fields = su_fields or set()
    combined_filter_query = Q()
    su_filter_query = Q()

    for key, values in filters.items():
        if not values or key == "ANNOTATION":
            continue

        if key.endswith('__gte') or key.endswith('__lte'):
            field_name, lookup = key.rsplit('__', 1)
            try:
                d = datetime.datetime.strptime(values[0], '%Y-%m-%d').date()
            except (ValueError, TypeError):
                # Non-date value (e.g. "0.0"): exact string match on the raw field
                combined_filter_query &= Q(**{field_name: values[0]})
                continue
            queryset = _apply_char_date_filter(queryset, field_name, lookup, d.isoformat())
        else:
            query = construct_query(key, values)
            if key in su_fields:
                su_filter_query &= query
            else:
                combined_filter_query &= query

    if combined_filter_query:
        queryset = queryset.filter(combined_filter_query)
    if su_filter_query:
        matching_hostnames = ServerUnique.objects.filter(su_filter_query).values_list('hostname', flat=True)
        queryset = queryset.filter(SERVER_ID__in=matching_hostnames)

    return queryset


#  MAIN VIEW

@login_required
def server_view(request):
    
    start_time = time.time()
    localhostname = socket.gethostname()

    # Get user profile (create if needed)
    profile, _ = UserProfile.objects.get_or_create(user=request.user)

    # Access rights
    can_continuity = has_perm(request.user, 'inventory.continuity')
    can_annotation = has_perm(request.user, 'inventory.annotations')

    # Check edit permissions
    try:
        user_permissions = UserPermissions.objects.get(user_profile=profile)
        edit_mode_user_permissions = user_permissions.inventory_allowedit
    except UserPermissions.DoesNotExist:
        edit_mode_user_permissions = False
    edit_mode = edit_mode_user_permissions or can_annotation

    # Load cached JSON configuration
    json_data = get_field_labels()

    # Get permanent filter selection
    json_data_permanentfilters = json_data.get("permanentfilters", {})
    try:
        user_options = SavedOptions.objects.get(user_profile=profile)
        permanent_filter_selection = user_options.inventory_permanentfilter
    except SavedOptions.DoesNotExist:
        permanent_filter_selection = "All Servers"

    if permanent_filter_selection != "All Servers" and permanent_filter_selection not in json_data_permanentfilters:
        permanent_filter_selection = "All Servers"

    # Build permanent filter query
    permanent_filter_query, permanent_filter_names, permanent_filter_attributes = \
        create_permanent_filter_query(json_data, permanent_filter_selection)

    # Build filters from request
    filters = build_filters_from_request(request, json_data)

    # Get visible columns from request (for lazy loading optimization)
    visible_columns_param = request.GET.get('visible_columns', '')
    visible_columns = set(visible_columns_param.split(',')) if visible_columns_param else None

    # Base queryset - only order once
    base_queryset = Server.objects.all()

    # Apply permanent filter
    if permanent_filter_query:
        base_queryset = base_queryset.filter(permanent_filter_query)

    # Apply user filters
    su_fields = get_serverunique_fields(json_data)
    base_queryset = apply_filters_to_queryset(base_queryset, filters, su_fields=su_fields)

    # Annotation filters: not Server fields, applied through ServerAnnotation / AnnotationEntry
    base_queryset = apply_annotation_text_filter(base_queryset, request.GET.get("annotation"))

    base_queryset = apply_annotation_status_filter(base_queryset, request.GET.get(ANNOTATION_STATUS_PARAM))

    # Sort handling
    sort_field = request.GET.get('sort', 'SERVER_ID')
    sort_order = request.GET.get('order', 'asc')
    unsortable = su_fields | {'ANNOTATION'}
    valid_sort_fields = {f_key for f_key in json_data.get('fields', {}).keys()} - unsortable
    if sort_field not in valid_sort_fields:
        sort_field = 'SERVER_ID'
    order_expr = F(sort_field).asc(nulls_last=True) if sort_order == 'asc' else F(sort_field).desc(nulls_last=True)

    # Final ordering: default = SERVER_ID + APP_NAME_VALUE, explicit sort = field + SERVER_ID only
    explicit_sort = 'sort' in request.GET
    if explicit_sort:
        filtered_servers = base_queryset.order_by(order_expr, 'SERVER_ID')
    else:
        filtered_servers = base_queryset.order_by('SERVER_ID', 'APP_NAME_VALUE')

    # Pagination settings
    page_size = int(request.GET.get('page_size', 50))
    page_number = request.GET.get("page")

    # Prepare model fields info
    json_data_fields = json_data.get("fields", {})
    if 'ANNOTATION' in json_data_fields and not edit_mode:
        json_data_fields = {k: v for k, v in json_data_fields.items() if k != 'ANNOTATION'}
    if not can_continuity:
        json_data_fields = {k: v for k, v in json_data_fields.items() if k not in su_fields}

    model_fields = []
    for field_name, field_info in json_data_fields.items():
        model_fields.append({
            'name': field_name,
            'verbose_name': field_info.get('displayname', field_name.replace('_', ' ').title()),
            'is_hostname': field_name == 'SERVER_ID'
        })

    #  Data fetching

    display_servers = []
    cacheset = False

    # Query 1: Get distinct hostnames for pagination
    # For explicit sort on a non-SERVER_ID field, aggregate per hostname
    if explicit_sort and sort_field != 'SERVER_ID':
        agg_func = Min if sort_order == 'asc' else Max
        sort_expr = F('sort_val').asc(nulls_last=True) if sort_order == 'asc' else F('sort_val').desc(nulls_last=True)
        filtered_hostnames_qs = (
            filtered_servers
            .values('SERVER_ID')
            .annotate(sort_val=agg_func(sort_field))
            .order_by(sort_expr, 'SERVER_ID')
        )
    else:
        filtered_hostnames_qs = (
            filtered_servers
            .values('SERVER_ID')
            .distinct()
            .order_by(order_expr)
        )

    hostnames_paginator = Paginator(filtered_hostnames_qs, page_size)
    hostnames_page = hostnames_paginator.get_page(page_number)
    hostnames_in_page = [item['SERVER_ID'] for item in hostnames_page]

    if hostnames_in_page:
        # Query 2: Get all data in ONE query - servers, summaries, and annotations
        servers_for_page = filtered_servers.filter(SERVER_ID__in=hostnames_in_page)
        servers_list = list(servers_for_page)

        # Query 3: Summaries (uses only() for efficiency)
        summaries_queryset = ServerGroupSummary.objects.filter(
            SERVER_ID__in=hostnames_in_page
        ).only('SERVER_ID', 'total_instances', 'constant_fields', 'variable_fields')
        summaries_dict = {s.SERVER_ID: s for s in summaries_queryset}

        # Query 4: Annotations (only if edit mode)
        annotations_dict = {}
        if edit_mode:
            annotations = ServerAnnotation.objects.filter(SERVER_ID__in=hostnames_in_page)
            annotations_dict = {ann.SERVER_ID: ann for ann in annotations}

        # Group servers by hostname
        server_groups = defaultdict(list)
        for server in servers_list:
            server_groups[server.SERVER_ID].append(server)

        # Build display data maintaining page order
        for SERVER_ID in hostnames_in_page:
            server_list = server_groups.get(SERVER_ID, [])
            if not server_list:
                continue

            summary = summaries_dict.get(SERVER_ID)

            if summary:
                visible_count = len(server_list)
                total_count = summary.total_instances
                hidden_count = max(0, total_count - visible_count)

                if visible_count == 1:
                    # Single instance - show real data
                    single_server = server_list[0]
                    constant_fields = {}
                    for field in single_server._meta.fields:
                        if field.name not in ['id', 'created_at', 'updated_at']:
                            value = getattr(single_server, field.name)
                            if value:
                                constant_fields[field.name] = str(value)

                    display_servers.append({
                        'hostname': SERVER_ID,
                        'count': visible_count,
                        'total_count': total_count,
                        'hidden_count': hidden_count,
                        'has_hidden': hidden_count > 0,
                        'constant_fields': constant_fields,
                        'variable_fields': {},
                        'all_instances': server_list,
                        'annotation': annotations_dict.get(SERVER_ID)
                    })
                else:
                    # Multiple instances - use summary
                    display_servers.append({
                        'hostname': SERVER_ID,
                        'count': visible_count,
                        'total_count': total_count,
                        'hidden_count': hidden_count,
                        'has_hidden': hidden_count > 0,
                        'constant_fields': summary.constant_fields,
                        'variable_fields': summary.variable_fields,
                        'all_instances': server_list,
                        'annotation': annotations_dict.get(SERVER_ID),
                        'instances_json': json.dumps([{
                            'constant_fields': {fn: str(getattr(s, fn, '')) for fn in summary.constant_fields.keys()},
                            'variable_fields': {fn: str(getattr(s, fn, '')) for fn in summary.variable_fields.keys()},
                        } for s in server_list], ensure_ascii=False),
                    })
            else:
                display_servers.append({
                    'hostname': SERVER_ID,
                    'count': len(server_list),
                    'total_count': len(server_list),
                    'hidden_count': 0,
                    'has_hidden': False,
                    'constant_fields': {'status': 'Summary missing - please rebuild'},
                    'variable_fields': {},
                    'all_instances': server_list,
                    'annotation': annotations_dict.get(SERVER_ID)
                })

    # Enrich with ServerUnique data for BC fields
    needs_su = visible_columns and any(f in visible_columns for f in su_fields)
    if needs_su and hostnames_in_page:
        su_dict = {su.hostname: su for su in ServerUnique.objects.filter(hostname__in=hostnames_in_page)}

        for server_group in display_servers:
            server_group['serverunique'] = su_dict.get(server_group['hostname'])

    page_obj = create_page_wrapper(display_servers, hostnames_page)

    # Statistics
    total_servers_stat = hostnames_paginator.count


    # Get all listbox fields
    listbox_fields = get_all_listbox_fields(json_data)

    # Batch load all listbox values
    listbox_values = batch_load_listbox_values(listbox_fields, su_fields=su_fields)
    cacheset = bool(listbox_values)

    # Build table_fields with listbox values
    table_fields = []
    for key, val in json_data_fields.items():
        listbox_value = val.get("listbox", '')
        if listbox_value and key in listbox_values:
            listbox_evaluated = listbox_values[key]
        else:
            listbox_evaluated = ''

        table_fields.append({
            "name": key,
            "displayname": val.get("displayname", key),
            "inputname": val.get("inputname", key),
            "listbox": listbox_evaluated,
            "listboxmsg": val.get("listboxmsg", 'Select an option'),
            "listid": val.get("listid", 'missingid'),
            "fieldtype": val.get("fieldtype", '')
        })

    # Build category fields
    json_data_categories = json_data.get("categories", {})
    grouped = defaultdict(list)
    for key, value in json_data_fields.items():
        if isinstance(value, dict):
            section = value.get('selectionsection', '').strip()
            displayname = value.get('displayname', '').strip() or key
            ischecked = value.get('ischecked') == "True"
            ischeckeddisabled = value.get('ischeckeddisabled') == "True"

            if section in json_data_categories:
                grouped[section].append({
                    'key': key,
                    'displayname': displayname,
                    'ischecked': ischecked,
                    'ischeckeddisabled': ischeckeddisabled
                })

    category_fields = [
        {
            'category': cat,
            'title': json_data_categories[cat],
            'fields': grouped[cat]
        }
        for cat in json_data_categories
        if cat in grouped
    ]

    # Other context data
    saved_searches = profile.savedsearch_set.filter(view=app_name)
    last_status = ImportStatus.objects.order_by('-date_import').first()

    fields_labels = json_data.get('fields', {})
    permanent_filters_tooltip = {}
    for fname, conditions in permanent_filter_names.items():
        parts = []
        for field, values in conditions.items():
            display = fields_labels.get(field, {}).get('displayname', field)
            parts.append(f"{display}: {', '.join(values)}")
        permanent_filters_tooltip[fname] = ' | '.join(parts)


    context = {
        'page_obj': page_obj,
        'table_fields': table_fields,
        'category_fields': category_fields,
        'permanent_filters_fields': permanent_filter_names,
        'permanent_filters_tooltip': permanent_filters_tooltip,        
        'appname': app_name,
        'page_size': page_size,
        'saved_searches': saved_searches,
        'last_status': last_status,
        'current_filters': filters,
        'json_data': json.dumps(json_data),
        'loggedonuser': request.user,
        'permanent_filter_selection': permanent_filter_selection,
        'model_fields': model_fields,
        'total_servers': total_servers_stat,

        'flat_view': False,
        'edit_mode': edit_mode,
        'obso_categories': AnnotationEntry.OBSO_CATEGORIES,
        'annotation_status_filters': ANNOTATION_STATUS_FILTERS,
        'cacheset': cacheset,
        'localhostname': localhostname,
        'visible_columns': visible_columns_param,
        'sort_field': sort_field,
        'sort_order': sort_order,
        'can_continuity': can_continuity,
    }

    return render(request, f'{app_name}/servers.html', context)


def create_page_wrapper(object_list, source_page):
    # Create a unified page object wrapper for both modes"%
    class UnifiedPageObj:
        def __init__(self, objects, source):
            self.object_list = objects
            self.number = source.number
            self.paginator = source.paginator

        def __iter__(self):
            return iter(self.object_list)

        def has_previous(self):
            return self.number > 1

        def has_next(self):
            return self.number < self.paginator.num_pages

        def previous_page_number(self):
            return self.number - 1 if self.has_previous() else None

        def next_page_number(self):
            return self.number + 1 if self.has_next() else None

        def has_other_pages(self):
            return self.paginator.num_pages > 1

    return UnifiedPageObj(object_list, source_page)


def _load_relation_config():
    config_path = os.path.join(os.path.dirname(__file__), 'relation_config.json')
    with open(config_path, 'r', encoding='utf-8') as f:
        return json.load(f)


@login_required
@require_http_methods(["GET"])
def server_relations(request, hostname):
    """
    Build a structured relation graph for a server.

    Rules:
    - type=server  : direct link from center (hypervisor); deduplicated
    - type=property, no parent:
        * single distinct value  -> direct link center -> value node
        * multiple distinct values -> group node center -> [Group] -> value nodes
    - type=property, parent=FIELD:
        * values attach to the corresponding parent-value node, determined
          per-instance (App1->DEV, App2->PROD, not App1/App2->DEV+PROD)
    """
    config = _load_relation_config()

    servers = Server.objects.filter(SERVER_ID=hostname)
    if not servers.exists():
        return JsonResponse({'error': 'Server not found'}, status=404)

    server_count = servers.count()

    # Load all instances as plain dicts once
    rel_fields = [r['field'] for r in config.get('relations', [])]
    instances  = list(servers.values(*rel_fields))

    # Pre-compute per-field: distinct values + {value -> set(instance indices)}
    field_meta = {}   # field -> {'values': [...], 'idx_map': {value: {0,1,…}}}
    for rel in config.get('relations', []):
        if rel['type'] != 'property':
            continue
        field   = rel['field']
        idx_map = {}
        for i, inst in enumerate(instances):
            v = (inst.get(field) or '').strip()
            if v:
                idx_map.setdefault(v, set()).add(i)
        field_meta[field] = {
            'values':  list(idx_map.keys()),
            'idx_map': idx_map,
        }

    nodes         = [{'id': hostname, 'label': hostname, 'type': 'center', 'count': server_count}]
    links         = []
    seen_node_ids = {hostname}
    seen_servers  = {}   # server value -> node_id  (dedup VPIC_HOST / HYPERVISOR)

    def add_node(n):
        if n['id'] not in seen_node_ids:
            nodes.append(n)
            seen_node_ids.add(n['id'])

    def add_link(src, tgt):
        links.append({'source': src, 'target': tgt})

    # Server-type relations (hypervisors)
    for rel in config.get('relations', []):
        if rel['type'] != 'server':
            continue
        field = rel['field']
        for inst in instances:
            value = (inst.get(field) or '').strip()
            if not value or value in seen_servers:
                continue
            pivot_count = Server.objects.filter(SERVER_ID=value).count()
            node_id = f'server__{value}'
            seen_servers[value] = node_id
            add_node({
                'id':          node_id,
                'label':       value,
                'field_label': rel['label'],
                'type':        'server',
                'color':       rel.get('color', 'hypervisor'),
                'pivot_id':    value if pivot_count > 0 else None,
                'count':       pivot_count,
            })
            add_link(hostname, node_id)

    # Property relations (all flat — direct link from center)
    # All property fields connect directly to the server node (star topology).
    # parent config is ignored in this view; each field gets its own direct edge.
    for rel in config.get('relations', []):
        if rel['type'] != 'property':
            continue
        field  = rel['field']
        meta   = field_meta.get(field, {})
        values = meta.get('values', [])
        if not values:
            continue

        if len(values) == 1:
            # Single value -> direct link to center
            v           = values[0]
            node_id     = f'prop__{field}__{v}'
            child_count = Server.objects.filter(**{field: v}).values('SERVER_ID').distinct().count()
            add_node({'id': node_id, 'label': v, 'field_label': rel['label'],
                      'type': 'property', 'color': rel.get('color', 'property'),
                      'field': field, 'value': v, 'child_count': child_count})
            add_link(hostname, node_id)
        else:
            # Multiple values -> group node directly on center, values under group
            group_id    = f'group__{field}'
            group_label = rel.get('group_label', rel['label'] + 's')
            add_node({'id': group_id, 'label': group_label, 'field_label': rel['label'],
                      'type': 'group', 'color': rel.get('color', 'property'),
                      'field': field})
            add_link(hostname, group_id)
            for v in values:
                node_id     = f'prop__{field}__{v}'
                child_count = Server.objects.filter(**{field: v}).values('SERVER_ID').distinct().count()
                add_node({'id': node_id, 'label': v, 'field_label': rel['label'],
                          'type': 'property', 'color': rel.get('color', 'property'),
                          'field': field, 'value': v, 'child_count': child_count})
                add_link(group_id, node_id)

    # Hosted VMs aggregate
    hv_cfg = config.get('hosted_vms')
    if hv_cfg:
        query_field = hv_cfg['query_field']
        max_list    = hv_cfg.get('max_list', 10)
        vms_qs      = Server.objects.filter(**{query_field: hostname}).values('SERVER_ID').distinct()
        vm_count    = vms_qs.count()
        if vm_count > 0:
            add_node({
                'id':          f'vms__{hostname}',
                'label':       f'{vm_count} VM{"s" if vm_count > 1 else ""}',
                'field_label': hv_cfg.get('label', 'VMs hosted'),
                'type':        'vms', 'color': 'vms',
                'total':       vm_count,
                'vm_list':     [v['SERVER_ID'] for v in vms_qs[:max_list]],
                'has_more':    vm_count > max_list,
                'field':       query_field,
                'value':       hostname,                
            })
            add_link(hostname, f'vms__{hostname}')

    return JsonResponse({'nodes': nodes, 'links': links, 'center': hostname})


@login_required
@require_http_methods(["GET"])
def property_relations(request):
    """Return servers that share a given field=value (property-centric view)."""
    MAX_SERVERS = 15
    config = _load_relation_config()

    field = request.GET.get('field', '').strip()
    value = request.GET.get('value', '').strip()
    if not field or not value:
        return JsonResponse({'error': 'Missing field or value'}, status=400)

    # Resolve human label from config
    field_label = field
    for rel in config.get('relations', []):
        if rel['field'] == field:
            field_label = rel['label']
            break

    center_id = f'prop__{field}__{value}'
    qs        = Server.objects.filter(**{field: value}).values('SERVER_ID').distinct()
    total     = qs.count()

    nodes = [{
        'id':          center_id,
        'label':       value,
        'field_label': field_label,
        'type':        'property_center',
        'color':       next((r.get('color', 'property') for r in config.get('relations', []) if r['field'] == field), 'property'),
        'field':       field,
        'value':       value,
        'total':       total,
    }]
    links = []

    for row in qs[:MAX_SERVERS]:
        sid   = row['SERVER_ID']
        count = Server.objects.filter(SERVER_ID=sid).count()
        nodes.append({
            'id':       sid,
            'label':    sid,
            'type':     'server_satellite',
            'color':    'center',
            'count':    count,
            'pivot_id': sid,
        })
        links.append({'source': center_id, 'target': sid})

    return JsonResponse({
        'nodes':    nodes,
        'links':    links,
        'center':   center_id,
        'total':    total,
        'has_more': total > MAX_SERVERS,
    })
    
    
@login_required
@require_http_methods(["GET"])
def api_column_data(request):
    """
    API endpoint for lazy loading column data

    Parameters:
        - columns: comma-separated list of column names to fetch
        - hostnames: comma-separated list of SERVER_IDs (optional, for current page)
        - page: page number (if hostnames not provided)
        - page_size: items per page
        - filters: JSON-encoded filters
        - permanentfilter: permanent filter name
        - view: 'flat' or 'grouped'

    Returns:
        JSON with column data for requested servers
    """
    columns = request.GET.get('columns', '').split(',')
    columns = [c.strip() for c in columns if c.strip()]

    if not columns:
        return JsonResponse({'error': 'No columns specified'}, status=400)

    # Validate columns against allowed fields
    json_data = get_field_labels()
    valid_fields = set(json_data.get('fields', {}).keys())
    invalid_columns = [c for c in columns if c not in valid_fields]
    if invalid_columns:
        return JsonResponse({'error': f'Invalid columns: {invalid_columns}'}, status=400)

    # Get hostnames (either directly or via pagination)
    hostnames = request.GET.get('hostnames', '').split(',')
    hostnames = [h.strip() for h in hostnames if h.strip()]

    if not hostnames:
        # Need to compute from filters and pagination
        filters_json = request.GET.get('filters', '{}')
        try:
            filters = json.loads(filters_json)
        except json.JSONDecodeError:
            filters = {}

        permanent_filter_selection = request.GET.get('permanentfilter', 'All Servers')
        page = int(request.GET.get('page', 1))
        page_size = int(request.GET.get('page_size', 50))
        flat_view = request.GET.get('view', '').lower() == 'flat'

        # Build queryset
        permanent_filter_query, _, _ = create_permanent_filter_query(json_data, permanent_filter_selection)
        queryset = Server.objects.all()

        if permanent_filter_query:
            queryset = queryset.filter(permanent_filter_query)

        # Apply filters
        su_fields = get_serverunique_fields(json_data)
        for key, values in filters.items():
            if values and key != 'ANNOTATION':
                if isinstance(values, str):
                    values = values.split(',')
                query = construct_query(key, values)
                if key in su_fields:
                    matching = ServerUnique.objects.filter(query).values_list('hostname', flat=True)
                    queryset = queryset.filter(SERVER_ID__in=matching)
                else:
                    queryset = queryset.filter(query)

        queryset = queryset.order_by('SERVER_ID', 'APP_NAME_VALUE')
        hostnames_qs = queryset.values('SERVER_ID').distinct().order_by('SERVER_ID')
        paginator = Paginator(hostnames_qs, page_size)
        page_obj = paginator.get_page(page)
        hostnames = [item['SERVER_ID'] for item in page_obj]

    if not hostnames:
        return JsonResponse({'data': {}})

    # Determine which columns are BC fields vs inventory fields
    su_fields = get_serverunique_fields(json_data)
    su_columns = [c for c in columns if c in su_fields]
    inventory_columns = [c for c in columns if c not in su_fields]

    # Fetch only the requested inventory columns
    fields_to_fetch = ['SERVER_ID'] + inventory_columns

    # Use values() for efficient column selection
    servers_data = Server.objects.filter(
        SERVER_ID__in=hostnames
    ).values(*fields_to_fetch)

    # Group by hostname
    result = defaultdict(lambda: {'instances': []})

    for server in servers_data:
        hostname = server['SERVER_ID']
        instance_data = {col: server.get(col, '') or '' for col in inventory_columns}
        result[hostname]['instances'].append(instance_data)

    # Enrich with ServerUnique data for BC columns
    if su_columns:
        su_dict = {su.hostname: su for su in ServerUnique.objects.filter(hostname__in=hostnames)}
        for hostname, data in result.items():
            su = su_dict.get(hostname)
            su_values = {col: getattr(su, col, '') or '' for col in su_columns} if su else {col: '' for col in su_columns}
            for inst in data['instances']:
                inst.update(su_values)
            data.setdefault('constant_fields', {}).update(su_values)

    # Add summary info
    summaries = ServerGroupSummary.objects.filter(
        SERVER_ID__in=hostnames
    ).only('SERVER_ID', 'constant_fields', 'variable_fields')

    for summary in summaries:
        hostname = summary.SERVER_ID
        if hostname in result:
            result[hostname]['constant_fields'] = {
                col: summary.constant_fields.get(col, '')
                for col in columns if col in summary.constant_fields
            }
            result[hostname]['variable_fields'] = {
                col: summary.variable_fields.get(col, {})
                for col in columns if col in summary.variable_fields
            }

    return JsonResponse({
        'data': dict(result),
        'columns': columns,
        'hostnames': hostnames
    })


@login_required
@require_http_methods(["GET"])
def api_listbox_values(request):
    # API endpoint to get listbox values for specific column for lazy loading dropdown options
    columns = request.GET.get('columns', '').split(',')
    columns = [c.strip() for c in columns if c.strip()]

    if not columns:
        return JsonResponse({'error': 'No columns specified'}, status=400)

    # Validate columns
    json_data = get_field_labels()
    valid_fields = set(json_data.get('fields', {}).keys())
    columns = [c for c in columns if c in valid_fields]

    # Batch load listbox values
    su_fields = get_serverunique_fields(json_data)
    listbox_values = batch_load_listbox_values(columns, su_fields=su_fields)

    return JsonResponse({'data': listbox_values})


def get_filter_mapping():
    """
    Optimized version - uses cached JSON config
    """
    json_data = get_field_labels()
    return {field_name: field_name for field_name in json_data['fields'].keys()}


@login_required
@require_http_methods(["GET"])
def api_server_count(request):
    """
    API endpoint to get server count without loading data
    Used for quick statistics display

    Returns:
        {
            "total_instances": 15000,
            "unique_servers": 12500
        }
    """
    json_data = get_field_labels()

    # Get permanent filter
    permanent_filter_selection = request.GET.get('permanentfilter', 'All Servers')

    # Base queryset
    queryset = Server.objects.all()

    # Apply permanent filter
    permanent_filter_query, _, _ = create_permanent_filter_query(json_data, permanent_filter_selection)
    if permanent_filter_query:
        queryset = queryset.filter(permanent_filter_query)

    # Apply user filters
    for field_key, field_info in json_data.get('fields', {}).items():
        input_name = field_info.get('inputname')
        if input_name:
            filter_value = request.GET.get(input_name, '')
            if filter_value:
                values = [v.strip() for v in filter_value.split(',') if v.strip()]
                if values:
                    query = construct_query(field_key, values)
                    queryset = queryset.filter(query)

    # Count (optimized)
    total_instances = queryset.count()
    unique_servers = queryset.values('SERVER_ID').distinct().count()

    return JsonResponse({
        'total_instances': total_instances,
        'unique_servers': unique_servers
    })


@login_required
def chart_view(request):
    json_data = get_field_labels()
    
    selected_fields = request.GET.getlist('fields')
    chart_types = request.GET.getlist('types')
    permanent_filter_selection = request.GET.get('permanentfilter')
    
    requestfilters = {}
    for key, value in request.GET.items():
        requestfilters[key] = value
    
    servers = get_filtered_servers(requestfilters, permanent_filter_selection)

    su_fields = get_serverunique_fields(json_data)
    su_selected = [f for f in selected_fields if f in su_fields]
    non_su_selected = [f for f in selected_fields if f not in su_fields and f != 'ANNOTATION']
    
    if "ANNOTATION" in selected_fields:
        server_ids = list(servers.values_list('SERVER_ID', flat=True).distinct())
        annotations = ServerAnnotation.objects.filter(SERVER_ID__in=server_ids)
        annotation_map = {
            ann.SERVER_ID: ann.notes or ''
            for ann in annotations
        }
        
        fields_to_extract = ['SERVER_ID'] + non_su_selected

        server_data = list(servers.values(*fields_to_extract).distinct())
        
        for server in server_data:
            server['ANNOTATION'] = annotation_map.get(server['SERVER_ID'], '')
    else:
        fields_to_extract = ['SERVER_ID'] + non_su_selected
        server_data = list(servers.values(*fields_to_extract).distinct())

    # Enrich with ServerUnique data for BC fields
    if su_selected:
        all_hostnames = list(set(s['SERVER_ID'] for s in server_data))
        su_dict = {su.hostname: su for su in ServerUnique.objects.filter(hostname__in=all_hostnames)}
        for server in server_data:
            su = su_dict.get(server['SERVER_ID'])
            for f in su_selected:
                server[f] = getattr(su, f, '') or '' if su else ''
    
    # Pre-calculate the fields total here
    field_totals = {}
    for field in selected_fields:
       
        # Count the unique combos (SERVER_ID, valeur)
        unique_combos = set()
        for server in server_data:
            server_id = server.get('SERVER_ID')
            value = server.get(field, 'Unknown')
            if value is None or value == '':
                value = 'Unknown'
            unique_combos.add((server_id, str(value)))
        
        field_totals[field] = len(unique_combos)
    
    return generate_charts(request, server_data, json_data, selected_fields, chart_types, field_totals)

# View to load a saved search and redirect to the search results page
@login_required        
def load_search(request, search_id):

    # Retrieve the saved search object for the given search_id and user
    saved_search = SavedSearch.objects.get(id=search_id, user_profile__user=request.user)
    
    # Get the filters from the saved search
    filters = saved_search.filters
    
    # Convert the filters dictionary to a query string
    query_string = urlencode(filters, doseq=True)

    return redirect(f"/{app_name}/?{query_string}")


# View to save a user's search criteria
@login_required
def save_search(request):

    # filters, tags, referrer, query and search_name are passed through saveSearchForm
    if request.method == 'POST':
    
        search_name = request.POST['search_name']  # Retrieve the search name from the POST data
        if len(search_name) > 25:  # Validate the name length
            return JsonResponse({'success': False, 'message': 'Search name must be 25 characters or fewer.'})

        profile = UserProfile.objects.get(user=request.user)  # Get the user's profile
        # Check if a search with the same name already exists for the user
        if SavedSearch.objects.filter(user_profile=profile, name=search_name).exists():
            return JsonResponse({'success': False, 'message': 'A search with this name already exists.'})

        # Retrieve the filters from the POST data        
        filters = request.POST.get('filters', None)
        if not filters:
            return JsonResponse({'success': False, 'message': 'Filters cannot be empty.'})

        try:
            search_params = json.loads(filters)  # Parse the filters data, passed as JSON
        except json.JSONDecodeError:
            return JsonResponse({'success': False, 'message': 'Invalid filter data.'})

        tags = json.loads(request.POST.get('tags', '[]'))  # Retrieve the tags from the POST data, if any
        # Create a new SavedSearch entry with the provided data        
        saved_search = SavedSearch.objects.create(user_profile=profile, name=search_name, filters=search_params, tags=tags, view=app_name)

        # Redirect back to the previous page after saving the search
        return redirect(request.META.get('HTTP_REFERER', '/'))
        
    return JsonResponse({'success': False, 'message': 'Invalid request method.'})


# View to delete a saved search
@login_required
def delete_search(request, search_id):

    # Retrieve the saved search object for the given search_id and user
    saved_search = SavedSearch.objects.get(id=search_id, user_profile__user=request.user)

    # Delete the saved search object
    saved_search.delete()

    # Redirect back to the previous page after deleting the search
    return redirect(request.META.get('HTTP_REFERER', '/'))


@login_required
def log_snapshot_status(request):
    if not has_perm(request.user, 'inventory.view'):
        return redirect('login')
    logs = SnapshotStatus.objects.order_by('-date_import')[:100]
    return render(request, 'inventory/logs_snapshot.html', {'logs': logs})


# Display the logs_imports.html with the last 100 logs entries
def log_imports(request):

    # Get and sort the last entries of the table inventory_importstatus
    logs = ImportStatus.objects.order_by('-date_import')[:100]

    return render(request, f"{app_name}/logs_imports.html", {
        "logs": logs
    })
    

# Filters servers based on the provided criteria and applies a permanent filter if selected
def get_filtered_servers(requestfilters, permanent_filter_selection):

    json_data = get_field_labels()
    su_fields = get_serverunique_fields(json_data)

    filters = {}

    for field_name, field_properties in json_data['fields'].items():
        input_name = field_properties.get('inputname')
        if not input_name:
            continue
        if field_properties.get('fieldtype') == 'date':
            date_from = (requestfilters.get(f'{input_name}_from') or '').strip()
            date_to = (requestfilters.get(f'{input_name}_to') or '').strip()
            if date_from:
                filters[f'{field_name}__gte'] = [date_from]
            if date_to:
                filters[f'{field_name}__lte'] = [date_to]
        elif field_name != 'ANNOTATION':  # not a Server field, applied below
            value = requestfilters.get(input_name, None)
            if value not in ('', None):
                filters[field_name] = value

    servers = Server.objects.all()
    su_filter_query = Q()
    combined_filter_query = Q()

    for key, value in filters.items():
        if key.endswith('__gte') or key.endswith('__lte'):
            field_name, lookup = key.rsplit('__', 1)
            try:
                d = datetime.datetime.strptime(value[0], '%Y-%m-%d').date()
            except (ValueError, TypeError):
                combined_filter_query &= Q(**{field_name: value[0]})
                continue
            servers = _apply_char_date_filter(servers, field_name, lookup, d.isoformat())
        else:
            terms = value.split(',') if isinstance(value, str) and ',' in value else [value]
            query = construct_query(key, terms)
            if key in su_fields:
                su_filter_query &= query
            else:
                combined_filter_query &= query

    if combined_filter_query:
        servers = servers.filter(combined_filter_query)
    if su_filter_query:
        matching_hostnames = ServerUnique.objects.filter(su_filter_query).values_list('hostname', flat=True)
        servers = servers.filter(SERVER_ID__in=matching_hostnames)

    permanent_filter_query, permanent_filter_names, permanent_filter_attributes = create_permanent_filter_query(json_data, permanent_filter_selection)
    if permanent_filter_query:
        servers = servers.filter(permanent_filter_query)

    servers = apply_annotation_text_filter(servers, requestfilters.get('annotation'))
    servers = apply_annotation_status_filter(servers, requestfilters.get(ANNOTATION_STATUS_PARAM))

    # Apply sort from filters (used by exports; views use request.GET directly)
    sort_field = requestfilters.get('sort', 'SERVER_ID')
    sort_order = requestfilters.get('order', 'asc')
    valid_sort_fields = {f for f in json_data.get('fields', {}).keys()} - su_fields - {'ANNOTATION'}
    if sort_field not in valid_sort_fields:
        sort_field = 'SERVER_ID'
    order_expr = F(sort_field).asc(nulls_last=True) if sort_order == 'asc' else F(sort_field).desc(nulls_last=True)
    servers = servers.order_by(order_expr, 'SERVER_ID')

    return servers


# Handles the export of server data to a specified file format (CSV or XLSX)
def export_to_file(request, filetype):

    # filters, columns and permanentfilterselection are passed as data content
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not authorized'}, status=405)
        
    # Verify that the file type is allowed
    filetype = filetype.lower()
    if filetype not in ['xlsx', 'csv']:
        return JsonResponse({'error': 'Invalid format type'}, status=400)

    # Get the data passed as content
    data = json.loads(request.body)
    requestfilters = data['filters']
    columns = data['columns']
    permanent_filter_selection = data['permanentfilterselection']
    exportnotes = 'ANNOTATION' in columns
    
    # Build the (lazy, unevaluated) filtered queryset only — every DB read,
    # including the metadata lookups below, happens inside background_export()
    # so the request returns job_id immediately instead of blocking on them.
    servers = get_filtered_servers(requestfilters, permanent_filter_selection)

    job_id = str(uuid.uuid4())  # Generate a unique identifier
    filepath = os.path.join(EXPORT_DIR, f"{job_id}.{filetype}")

    logger.info(
        f"[Export] {request.user.username or 'anonymous'} — flat {filetype} — "
        f"path={request.path} — job_id={job_id} — columns={columns} — filters={requestfilters}"
    )

    # Generate the export file using generate_excel from the exports.py module
    def background_export():
        try:
            with _EXPORT_SEMAPHORE:
                hostname_list = list(servers.values_list('SERVER_ID', flat=True).distinct())

                annotations_dict = {}
                if exportnotes and hostname_list:
                    annotations_dict = {
                        ann.SERVER_ID: ann.notes or ''
                        for chunk in _chunked(hostname_list, QUERY_CHUNK_SIZE)
                        for ann in ServerAnnotation.objects.filter(SERVER_ID__in=chunk)
                    }

                # Build ServerUnique lookup for BC fields in export
                json_data = get_field_labels()
                su_fields = get_serverunique_fields(json_data)
                su_columns = [c for c in columns if c in su_fields]
                su_dict = {}
                if su_columns and hostname_list:
                    su_dict = {
                        su.hostname: su
                        for chunk in _chunked(hostname_list, QUERY_CHUNK_SIZE)
                        for su in ServerUnique.objects.filter(hostname__in=chunk)
                    }

                FILTER_MAPPING = get_filter_mapping()

                if filetype == 'xlsx':
                    generate_excel(filepath, servers, annotations_dict, columns, FILTER_MAPPING, su_dict=su_dict, su_fields=su_fields)
                else:
                    generate_csv(filepath, servers, annotations_dict, columns, FILTER_MAPPING, su_dict=su_dict, su_fields=su_fields)
        except Exception as e:
            print(f"Error during the export : {e}")
        finally:
            close_old_connections()

    # Execute the fucntion background_export as a separated thread
    threading.Thread(target=background_export).start()

    # Return the job id back in order for the js function startExport to wait for its completion
    return JsonResponse({'job_id': job_id})


# Handles the export of grouped server data to a specified file format (CSV or XLSX)
def export_to_file_grouped(request, filetype):

    # filters, columns and permanentfilterselection are passed as data content
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not authorized'}, status=405)
        
    # Verify that the file type is allowed
    filetype = filetype.lower()
    if filetype not in ['xlsx', 'csv']:
        return JsonResponse({'error': 'Invalid format type'}, status=400)

    # Get the data passed as content
    data = json.loads(request.body)
    requestfilters = data['filters']
    columns = data['columns']
    permanent_filter_selection = data['permanentfilterselection']
    exportnotes = 'ANNOTATION' in columns
    
    # Build the (lazy, unevaluated) filtered queryset only — every DB read
    # happens inside background_export() so the request returns job_id
    # immediately. Ordered by SERVER_ID so rows for the same server are
    # contiguous — the grouped export streams this ordering instead of
    # loading every Server row into a dict upfront.
    servers = get_filtered_servers(requestfilters, permanent_filter_selection).order_by('SERVER_ID')

    job_id = str(uuid.uuid4())  # Generate a unique identifier
    filepath = os.path.join(EXPORT_DIR, f"{job_id}.{filetype}")

    logger.info(
        f"[Export] {request.user.username or 'anonymous'} — grouped {filetype} — "
        f"path={request.path} — job_id={job_id} — columns={columns} — filters={requestfilters}"
    )

    # Generate the export file using generate_excel from the exports.py module
    def background_export():
        try:
            with _EXPORT_SEMAPHORE:
                hostname_list = list(servers.values_list('SERVER_ID', flat=True).distinct())

                summaries_dict = {}
                if hostname_list:
                    summaries_dict = {
                        s.SERVER_ID: s
                        for chunk in _chunked(hostname_list, QUERY_CHUNK_SIZE)
                        for s in ServerGroupSummary.objects.filter(SERVER_ID__in=chunk)
                    }

                annotations_dict = {}
                if exportnotes and hostname_list:
                    annotations_dict = {
                        ann.SERVER_ID: ann.notes or ''
                        for chunk in _chunked(hostname_list, QUERY_CHUNK_SIZE)
                        for ann in ServerAnnotation.objects.filter(SERVER_ID__in=chunk)
                    }

                # Build ServerUnique lookup for BC fields in export
                json_data = get_field_labels()
                su_fields = get_serverunique_fields(json_data)
                su_columns = [c for c in columns if c in su_fields]
                su_dict = {}
                if su_columns and hostname_list:
                    su_dict = {
                        su.hostname: su
                        for chunk in _chunked(hostname_list, QUERY_CHUNK_SIZE)
                        for su in ServerUnique.objects.filter(hostname__in=chunk)
                    }

                if filetype == 'xlsx':
                    generate_excel_grouped(filepath, servers, summaries_dict, annotations_dict, columns, su_dict=su_dict, su_fields=su_fields)
                else:
                    generate_csv_grouped(filepath, servers, summaries_dict, annotations_dict, columns, su_dict=su_dict, su_fields=su_fields)
        except Exception as e:
            print(f"Error during the export : {e}")
        finally:
            close_old_connections()

    # Execute the fucntion background_export as a separated thread
    threading.Thread(target=background_export).start()

    # Return the job id back in order for the js function startExport to wait for its completion
    return JsonResponse({'job_id': job_id})


# Check the state of the file to export 
def export_status(request, job_id, filetype):

    extension = filetype.lower()
    if extension not in ['xlsx', 'csv']:
        return JsonResponse({'Error': 'Invalid filetype'}, status=400)

    # Create the full file name based on the job_id and extension passed in the URL from the s function startExport
    filename=f'{job_id}.{extension}'
    filepath = os.path.join(EXPORT_DIR, filename)
    
    # Return "ready" id the file is present, and "pending" if not. During its creation, the file as an additional .tmp extension to not trigger a "ready" too early
    if os.path.exists(filepath):
        return JsonResponse({'status': 'ready'})
    return JsonResponse({'status': 'pending'})


# Trigger the automatic downlaod when the export file is fully created
def download_export(request, job_id, filetype):

    extension = filetype.lower()
    if extension not in ['xlsx', 'csv']:
        return JsonResponse({'Error': 'Invalid filetype'}, status=400)
        
    # Create the full file name based on the job_id and extension passed in the URL from the s function startExport
    filename=f'{job_id}.{extension}'
    filepath = os.path.join(EXPORT_DIR, filename)
    
    # Raise an error if the file doesn't exist
    if not os.path.exists(filepath):
        raise Http404("File not found")

    # Initiate the automatic download
    response = FileResponse(open(filepath, 'rb'), as_attachment=True, filename=f'export_{app_name}.{extension}')

    def delete_file_after_close(resp):
        try:
            os.remove(filepath)
        except Exception as e:
            print(f"Error during the removing of the file : {e}")

    # Close and delete the generated file once downloaded
    response.close = lambda *args, **kwargs: delete_file_after_close(response)
    return response
        


# Update and save the permanent filter field for the authenticated user
def update_permanentfilter_field(request):
    if request.method == "POST":
        
        # Get the permanent filter choice from the POST data, passed as input permanentfilter_choice
        permanentfilter_choice = request.POST.get("permanentfilter_choice")

        if request.user.is_authenticated:
            # Get the user's profile
            profile = UserProfile.objects.get(user=request.user)

            # Update or create the SavedOptions entry for the user
            permanentfilter, created = SavedOptions.objects.update_or_create(  # Update or create the SavedOptions entry for the user
                user_profile=profile,
                defaults={f'{app_name}_permanentfilter': permanentfilter_choice}
            )
            # Redirect back to the referring page after submission
            return redirect(request.META.get('HTTP_REFERER', '/'))  # Redirect back to the same page after submission
        else:
            # The user is not authenticated
            return JsonResponse({"status": "error", "message": "User is not authenticated."}, status=401)

    # Return an error message if the request method is invalid
    return JsonResponse({"status": "error", "message": "Invalid request method."}, status=400)
    
    
def _can_annotate(user):
    """Same rule as the edit_mode of server_view: annotation permission or inventory_allowedit."""
    if has_perm(user, 'inventory.annotations'):
        return True
    return UserPermissions.objects.filter(user_profile__user=user, inventory_allowedit=True).exists()


def _parse_obso(params, prefix='obso_'):
    """Read and validate the OBSO fields from a QueryDict/dict. Returns (obso_dict, error)."""
    obso = {f: (params.get(prefix + f) or '').strip() for f in AnnotationEntry.OBSO_FIELDS}
    if obso['category'] and obso['category'] not in dict(AnnotationEntry.OBSO_CATEGORIES):
        return None, 'Invalid obsolescence category'
    if not obso['product']:
        return None, 'The product is required for an OBSO annotation'
    if obso['eol_date']:
        try:
            obso['eol_date'] = datetime.date.fromisoformat(obso['eol_date'])
        except ValueError:
            return None, 'Invalid end of support date (expected YYYY-MM-DD)'
    else:
        obso['eol_date'] = None
    return obso, None


@login_required
@require_http_methods(["GET", "POST"])
def edit_annotation(request, hostname):
    annotation = ServerAnnotation.objects.filter(SERVER_ID=hostname).first()

    if request.method == 'GET':
        form = AnnotationForm(instance=annotation)

        return JsonResponse({
            'hostname': hostname,
            'notes': annotation.notes if annotation else '',
            'type': annotation.type if annotation else '',
            'servicenow': annotation.servicenow if annotation else '',
            'history': annotation.get_history_display() if annotation else [],
            'form_html': form.as_p()
        })

    elif request.method == 'POST':
        action = request.POST.get('action', 'add')

        if action in ('resolve', 'reopen'):
            entry_id = request.POST.get('entry_id', '')
            entry = AnnotationEntry.objects.filter(
                id=entry_id if entry_id.isdigit() else 0, SERVER_ID=hostname).first()
            if entry is None:
                return JsonResponse({'success': False, 'message': 'Annotation entry not found'}, status=404)

            target = AnnotationEntry.STATUS_RESOLVED if action == 'resolve' else AnnotationEntry.STATUS_OPEN
            entry.set_status(target, request.user, request.POST.get('note', ''))  # no-op if already in that status
            annotation = ServerAnnotation.objects.get(SERVER_ID=hostname)

            return JsonResponse({
                'success': True,
                'history': annotation.get_history_display(),
            })

        # Adding a new entry, or editing an existing one (action=edit + entry_id)
        entry = None
        if action == 'edit':
            if not _can_annotate(request.user):
                return JsonResponse({'success': False, 'message': 'Permission denied'}, status=403)
            entry_id = request.POST.get('entry_id', '')
            entry = AnnotationEntry.objects.filter(
                id=entry_id if entry_id.isdigit() else 0, SERVER_ID=hostname).first()
            if entry is None:
                return JsonResponse({'success': False, 'message': 'Annotation entry not found'}, status=404)

        form = AnnotationForm(request.POST, instance=annotation)

        if form.is_valid():
            notes_text = form.cleaned_data['notes'].strip()
            annotation_type = form.cleaned_data['type']
            servicenow = form.cleaned_data['servicenow'].strip()

            if annotation_type not in AnnotationEntry.PREDEFINED_TYPES:
                return JsonResponse({'success': False, 'message': 'Select an annotation type'}, status=400)

            obso = None
            if annotation_type == AnnotationEntry.TYPE_OBSO:
                obso, error = _parse_obso(request.POST)
                if error:
                    return JsonResponse({'success': False, 'message': error}, status=400)
            elif not notes_text:
                return JsonResponse({'success': False, 'message': 'The annotation text is empty'}, status=400)

            if entry is not None:
                entry.apply_edit(notes_text, request.user, annotation_type, servicenow, obso,
                                 resolution_note=request.POST.get('resolution_note'))
                annotation = ServerAnnotation.objects.get(SERVER_ID=hostname)
            else:
                if not annotation:
                    annotation = ServerAnnotation(SERVER_ID=hostname)
                annotation.add_entry(notes_text, request.user, annotation_type, servicenow, obso)

            return JsonResponse({
                'success': True,
                'message': 'Annotation saved successfully',
                'notes': annotation.notes,
                'type': annotation.type,
                'servicenow': annotation.servicenow,
                'history': annotation.get_history_display(),
                'updated_by': request.user.username,
                'updated_at': annotation.updated_at.strftime('%d/%m/%Y %H:%M')
            })
        
        
# Handles the bulk import of server annotations from a CSV file
@require_http_methods(["GET", "POST"])
def bulk_import_csv(request):
    if request.method == 'GET':
        form = CsvUploadForm()
        return render(request, f"{app_name}/bulk_import.html", {'form': form})

    form = CsvUploadForm(request.POST, request.FILES)
    if not form.is_valid():
        return JsonResponse({'error': 'Form validation failed or file is incorrect.'}, status=400)

    csv_file = request.FILES['csv_file']
    if not csv_file.name.endswith('.csv'):
        return JsonResponse({'error': "This file must be a CSV."}, status=400)

    decoded_file = csv_file.read().decode('utf-8').splitlines()
    reader = csv.DictReader(decoded_file, delimiter=';')

    base_headers = ['hostname', 'type', 'servicenow', 'notes']

    if reader.fieldnames != base_headers:
        errors = [
            f"The Header is incorrect. Fields expected: {', '.join(base_headers)}. "
            f"Received: {', '.join(reader.fieldnames or [])}"
        ]
        return JsonResponse({'error': 'Header incorrect.', 'detailed_errors': errors}, status=400)

    header_len = len(reader.fieldnames)
    errors = []
    for idx, line in enumerate(decoded_file[1:], start=2):
        if not line.strip():
            continue
        if line.count(';') + 1 != header_len:
            errors.append(
                f"Line {idx}: number of columns is incorrect "
                f"(Found: {line.count(';') + 1}, expected: {header_len})."
            )
    if errors:
        return JsonResponse({'error': f"{len(errors)} errors detected.", 'detailed_errors': errors[:50]}, status=400)

    # Snapshot rows before the thread starts (request file handle will be closed)
    rows_data = list(reader)
    total_lines = len(rows_data)
    username = request.user.username

    job_id = start_job(meta={'total_lines': total_lines})

    def run():
        try:
            update_job(job_id, 0, 'Reading CSV file...')

            # Servers can be typed with any casing — resolve everything against
            # the canonical SERVER_ID casing stored in the inventory (one bulk query).
            hostnames_upper = {
                (row.get('hostname') or '').strip().upper()
                for row in rows_data
                if (row.get('hostname') or '').strip()
            }

            update_job(job_id, 10, 'Loading servers from inventory...')
            server_map = {}  # hostname upper -> canonical SERVER_ID casing
            for sid_upper, sid in (
                Server.objects
                    .annotate(sid_upper=Upper('SERVER_ID'))
                    .filter(sid_upper__in=hostnames_upper)
                    .values_list('sid_upper', 'SERVER_ID')
                    .distinct()
            ):
                server_map.setdefault(sid_upper, sid)

            update_job(job_id, 20, 'Loading existing annotations...')
            existing_ids = set(
                ServerAnnotation.objects.filter(SERVER_ID__in=set(server_map.values()))
                .values_list('SERVER_ID', flat=True)
            )

            entries = []  # AnnotationEntry rows to create
            touched = set()  # canonical SERVER_IDs that received an entry
            ignored_count = 0
            errors = []
            last_progress_update = time.monotonic()

            for i, row in enumerate(rows_data):
                hostname = (row.get('hostname') or '').strip()

                if not hostname:
                    ignored_count += 1
                    errors.append(f"Line ignored: 'hostname' is missing. Line content: {row}")
                    continue

                upper = hostname.upper()
                canonical = server_map.get(upper)
                if canonical is None:
                    ignored_count += 1
                    errors.append(f"Line ignored: 'hostname'={hostname} does not exist as a server.")
                    continue

                notes = row.get('notes', "") or ''
                xtype = (row.get('type', "") or "").upper()
                servicenow = row.get('servicenow', "") or ''

                entries.append(AnnotationEntry.build(canonical, notes, username, xtype, servicenow))
                touched.add(canonical)

                now = time.monotonic()
                if now - last_progress_update >= 0.5 or i == total_lines - 1:
                    progress = 20 + ((i + 1) / total_lines) * 50  # 20% -> 70%
                    update_job(job_id, progress, f'Reading CSV… {i + 1}/{total_lines}')
                    last_progress_update = now

            new_count = len(touched - existing_ids)

            update_job(job_id, 70, f'Creating {len(entries)} annotation entries...')
            AnnotationEntry.objects.bulk_create(entries, batch_size=200)

            # By chunks, so that the page sees the import moving forward
            touched_ids = sorted(touched)
            for i in range(0, len(touched_ids), 500):
                update_job(job_id, 85 + i / len(touched_ids) * 15, f'Refreshing servers… {i}/{len(touched_ids)}')
                sync_annotation_cache(touched_ids[i:i + 500])

            updated_count = len(touched)
            finish_job(job_id, stats={
                'updated': updated_count,
                'ignored': ignored_count,
                'errors': errors[:50],
                'has_warnings': bool(errors),
                'message': (
                    f"Import successful: {updated_count} servers updated "
                    f"({new_count} new), {ignored_count} ignored."
                    + (f" {len(errors)} warnings." if errors else "")
                ),
            })

        except Exception as exc:
            fail_job(job_id, error=f'Unexpected error: {exc}')

    threading.Thread(target=run, daemon=True).start()
    return JsonResponse({'job_id': job_id, 'total_lines': total_lines})


def import_csv_status(request, job_id):
    """Polling endpoint for bulk_import_csv progress."""
    return get_job_response(job_id)



def _has_inventory_filter(requestfilters, json_data):
    """True if a column or annotation filter is set; the permanent filter alone does not count."""
    names = {ANNOTATION_STATUS_PARAM}
    for info in json_data.get('fields', {}).values():
        name = info.get('inputname')
        if name:
            names |= {name, f'{name}_from', f'{name}_to'}
    return any((requestfilters.get(name) or '').replace(',', '').strip() for name in names)


# View to handle bulk update of servers and providing progress updates
def servers_bulk_update(request):
    if request.method == "POST":
        try:
            # Retrieve the filters from the POST data
            query_param = request.POST.get('query')

            # Check if the query_param exists
            if not query_param:
                return JsonResponse({'status': 'error', 'message': 'Query string not provided'}, status=400)

            # Decode and parse the query string
            query_param = unquote(query_param)
            parsed_query = parse_qs(query_param)

            # Get the user's profile
            profile = UserProfile.objects.get(user=request.user)

            # Same selection as the page and the exports: column filters (dates, businesscontinuity fields,
            # annotation filters included) and the user's saved permanent filter.
            requestfilters = {key: values[0] for key, values in parsed_query.items() if values}
            if not _has_inventory_filter(requestfilters, get_field_labels()):
                return JsonResponse({'status': 'error', 'message': 'Bulk edit refused: no filter is set. '
                                     'Filter the servers first.'}, status=400)
            try:
                permanent_filter_selection = SavedOptions.objects.get(user_profile=profile).inventory_permanentfilter
            except SavedOptions.DoesNotExist:
                permanent_filter_selection = 'All Servers'
            servers_to_bulkedit = get_filtered_servers(requestfilters, permanent_filter_selection)

            # Retrieve the servers to update: get the unique server hostnames on the objects filtered with filters
            total_updates = servers_to_bulkedit.count()

            if total_updates == 0:
                return JsonResponse({'status': 'warning', 'message': 'No servers to update with the given filters'}, status=200)

            # Collect input data for updates and convert to uppercase if needed
            bulk_type = request.POST.get('bulk_type', '')
            bulk_servicenow = request.POST.get('bulk_servicenow', '')
            bulk_notes = request.POST.get('bulk_notes', '')
            if bulk_type and bulk_type not in AnnotationEntry.PREDEFINED_TYPES:
                return JsonResponse({'status': 'error', 'message': 'Invalid annotation type'}, status=400)

            bulk_obso = None
            if bulk_type == AnnotationEntry.TYPE_OBSO:
                bulk_obso, error = _parse_obso(request.POST, prefix='bulk_obso_')
                if error:
                    return JsonResponse({'status': 'error', 'message': error}, status=400)

            username = request.user.username

            # Function to handle the bulk update of server records in a way that provides progress updates
            def update_with_progress():
                # One entry per server: a SERVER_ID can appear on several inventory rows
                all_server_ids = list(dict.fromkeys(servers_to_bulkedit.values_list('SERVER_ID', flat=True)))
                batch_size = 50
                total_batches = (len(all_server_ids) + batch_size - 1) // batch_size

                # Iterate over each batch
                for i in range(total_batches):
                    server_ids = all_server_ids[i * batch_size:(i + 1) * batch_size]
                    AnnotationEntry.objects.bulk_create([
                        AnnotationEntry.build(sid, bulk_notes, username, bulk_type, bulk_servicenow, bulk_obso)
                        for sid in server_ids
                    ])
                    sync_annotation_cache(server_ids)

                    progress = ((i + 1) / total_batches) * 100
                    yield f"data: progress:{progress}|batch:{i + 1}\n\n"

            response = StreamingHttpResponse(update_with_progress(), content_type='text/event-stream')
            response['Cache-Control'] = 'no-cache'
            return response

        except Exception as e:
            # Log unexpected errors and return a meaningful message
            return JsonResponse({'status': 'error', 'message': f"An unexpected error occurred: {e}"}, status=500)

    return JsonResponse({'status': 'error', 'message': 'Invalid Request Method'}, status=400)


def _resolve_canonical_server_ids(raw_ids):
    """Case-insensitive resolution of SERVER_IDs against real inventory rows."""
    from django.db.models.functions import Lower
    input_lowers = {(rid or '').strip().lower() for rid in raw_ids if (rid or '').strip()}
    return {
        sid.lower(): sid
        for sid in Server.objects
            .annotate(_lower=Lower('SERVER_ID'))
            .filter(_lower__in=input_lowers)
            .values_list('SERVER_ID', flat=True)
            .distinct()
    }


@csrf_exempt
@require_http_methods(["PUT", "POST"])
def api_bulk_annotation(request):
    """
    Bulk annotation API.

    PUT  /inventory/api/annotations/  -> upsert (append) annotations for multiple servers
    POST /inventory/api/annotations/  -> fetch full annotation history for multiple servers

    Authorization: Token <token>
    Content-Type: application/json

    PUT body: JSON array
      [{"SERVER_ID": "...", "notes": "...", "type": "...", "servicenow": "..."}, ...]
    SERVER_ID is required. Other fields default to ''.
    For "type": "OBSO", add "obso": {"category": "OS|SOFTWARE|DATABASE|MIDDLEWARE|HARDWARE|FIRMWARE",
    "product": "..." (required), "version": "...", "eol_date": "YYYY-MM-DD", "target": "..."}.
    PUT response: { "success": true, "created": N, "updated": N, "errors": [...] }

    POST body: JSON array of SERVER_IDs
      ["SERVER_A", "SERVER_B"]
    POST response:
      {
        "success": true,
        "annotations": {"SERVER_A": [{"text": ..., "type": ..., "servicenow": ..., "status": "open"|"resolved", "date": ..., "user": ...}, ...], ...},
        "not_found": ["SERVER_C"]
      }
    """
    from rest_framework.authtoken.models import Token

    auth_header = request.META.get('HTTP_AUTHORIZATION', '')
    if not auth_header.startswith('Token '):
        return JsonResponse({'success': False, 'error': 'Authentication required'}, status=401)

    token_key = auth_header[6:]
    try:
        token = Token.objects.select_related('user').get(key=token_key)
    except Token.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'Invalid token'}, status=401)

    user = token.user
    if not user.is_active:
        return JsonResponse({'success': False, 'error': 'User inactive'}, status=401)

    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({'success': False, 'error': 'Invalid JSON body'}, status=400)

    if not isinstance(data, list):
        return JsonResponse({'success': False, 'error': 'Expected a JSON array'}, status=400)

    if not data:
        return JsonResponse({'success': False, 'error': 'Empty list'}, status=400)

    if request.method == 'POST':
        server_ids = [(sid or '').strip() for sid in data if (sid or '').strip()]
        canonical_map = _resolve_canonical_server_ids(server_ids)
        not_found = [sid for sid in server_ids if sid.lower() not in canonical_map]

        annotations = ServerAnnotation.objects.filter(SERVER_ID__in=set(canonical_map.values()))
        result = {
            ann.SERVER_ID: ann.get_history_display()
            for ann in annotations
        }

        return JsonResponse({
            'success': True,
            'annotations': result,
            'not_found': not_found,
        })

    errors = []
    now = timezone.now()

    canonical_map = _resolve_canonical_server_ids(item.get('SERVER_ID') or '' for item in data)

    # Group by canonical SERVER_ID first: the payload can list the same server
    # more than once, and every one of those entries must be kept.
    entries_by_server = {}
    for item in data:
        server_id = (item.get('SERVER_ID') or '').strip()
        if not server_id:
            errors.append({'SERVER_ID': '', 'error': 'SERVER_ID is required'})
            continue

        canonical_id = canonical_map.get(server_id.lower())
        if canonical_id is None:
            errors.append({'SERVER_ID': server_id, 'error': 'Server not found in inventory'})
            continue

        annotation_type = (item.get('type') or '').strip()
        obso = None
        if annotation_type == AnnotationEntry.TYPE_OBSO:
            obso, error = _parse_obso(item.get('obso') if isinstance(item.get('obso'), dict) else {}, prefix='')
            if error:
                errors.append({'SERVER_ID': server_id, 'error': error})
                continue

        entries_by_server.setdefault(canonical_id, []).append(AnnotationEntry.build(
            canonical_id, item.get('notes'), user.username, annotation_type, item.get('servicenow'), obso,
            created_at=now,
        ))

    existing_ids = set(
        ServerAnnotation.objects.filter(SERVER_ID__in=entries_by_server.keys()).values_list('SERVER_ID', flat=True)
    )
    created_count = len(set(entries_by_server) - existing_ids)
    updated_count = len(entries_by_server) - created_count

    AnnotationEntry.objects.bulk_create(
        [entry for entries in entries_by_server.values() for entry in entries], batch_size=200)
    sync_annotation_cache(entries_by_server.keys())

    return JsonResponse({
        'success': True,
        'created': created_count,
        'updated': updated_count,
        'errors': errors,
    })


# ------- Annotations summary page -------

ANNOTATIONS_PAGE_SIZE = 50
ANNOTATION_STATUSES = [AnnotationEntry.STATUS_OPEN, AnnotationEntry.STATUS_RESOLVED]
EOL_FILTERS = [('passed', 'Passed'), ('6m', 'Within 6 months'), ('12m', 'Within 12 months'), ('none', 'No date')]
ANNOTATION_SORTS = {'newest': ('-created_at', '-id'), 'oldest': ('created_at', 'id'),
                    'eol': (F('obso_eol_date').asc(nulls_last=True), '-created_at')}


def _get_date_param(params, name):
    try:
        return datetime.date.fromisoformat(params.get(name, '') or '')
    except ValueError:
        return None


def _annotations_summary_queryset(request, params=None):
    """Annotation entries filtered by the summary page GET params (except status)."""
    qs = AnnotationEntry.objects.all()
    params = request.GET if params is None else params

    annotation_type = params.get('type', '')
    if annotation_type:
        qs = qs.filter(type=annotation_type)
    if params.get('user'):
        qs = qs.filter(created_by=params['user'])

    server = params.get('server', '').strip()
    if server.startswith('@'):
        qs = qs.filter(SERVER_ID__iexact=server[1:])  # exact, used by the link in the annotation modal
    elif server:
        qs = qs.filter(SERVER_ID__icontains=server)

    text = params.get('q', '').strip()
    if text:
        qs = qs.filter(Q(text__icontains=text) | Q(servicenow__icontains=text) | Q(obso_product__icontains=text)
                       | Q(resolution_note__icontains=text))

    day_from, day_to = _get_date_param(params, 'date_from'), _get_date_param(params, 'date_to')
    if day_from:
        qs = qs.filter(created_at__date__gte=day_from)
    if day_to:
        qs = qs.filter(created_at__date__lte=day_to)

    if annotation_type != AnnotationEntry.TYPE_OBSO:
        return qs  # OBSO filters are only shown, and applied, when the OBSO type is selected

    if params.get('category') in dict(AnnotationEntry.OBSO_CATEGORIES):
        qs = qs.filter(obso_category=params['category'])
    product = params.get('product', '').strip()
    if product:
        qs = qs.filter(obso_product__icontains=product)
    version = params.get('version', '').strip()
    if version:
        qs = qs.filter(obso_version__icontains=version)
    eol = params.get('eol', '')
    today = timezone.localdate()
    if eol == 'passed':
        qs = qs.filter(obso_eol_date__lt=today)
    elif eol in ('6m', '12m'):
        horizon = today + datetime.timedelta(days=183 if eol == '6m' else 365)
        qs = qs.filter(obso_eol_date__gte=today, obso_eol_date__lte=horizon)
    elif eol == 'none':
        qs = qs.filter(type=AnnotationEntry.TYPE_OBSO, obso_eol_date__isnull=True)
    return qs


def _with_annotation_status(qs, params):
    status = params.get('status', '')
    qs = qs.filter(status=status) if status in ANNOTATION_STATUSES else qs
    return qs.order_by(*ANNOTATION_SORTS.get(params.get('sort'), ANNOTATION_SORTS['newest']))


def _active_annotation_filters(params):
    """Filters of the summary page that are set (the OBSO ones only count with the OBSO type)."""
    names = ['type', 'status', 'user', 'server', 'q', 'date_from', 'date_to']
    if params.get('type') == AnnotationEntry.TYPE_OBSO:
        names += ['category', 'product', 'version', 'eol']
    return {name: params[name].strip() for name in names if params.get(name, '').strip()}


def _can_delete_annotations(user):
    return _can_annotate(user) and has_perm(user, 'inventory.annotations_delete')


@login_required
def annotations_summary(request):
    if not _can_annotate(request.user):
        return HttpResponse('Permission denied', status=403)

    base_qs = _annotations_summary_queryset(request)
    counts = {s: 0 for s in ANNOTATION_STATUSES}
    for row in base_qs.values('status').annotate(n=Count('id')):
        counts[row['status']] = row['n']
    # OBSO counters keep the other filters but not the type/status/EOL ones, so they never drop to 0
    # just because another type is selected or the OBSO entries were resolved.
    obso_params = request.GET.copy()
    for key in ('status', 'eol', 'page'):
        obso_params.pop(key, None)
    obso_params['type'] = AnnotationEntry.TYPE_OBSO
    obso_qs = _annotations_summary_queryset(request, obso_params)
    obso_counts = {s: 0 for s in ANNOTATION_STATUSES}
    for row in obso_qs.values('status').annotate(n=Count('id')):
        obso_counts[row['status']] = row['n']
    obso_counts['passed'] = obso_qs.filter(
        status=AnnotationEntry.STATUS_OPEN, obso_eol_date__lt=timezone.localdate()).count()
    obso_query = obso_params.copy()
    obso_query.pop('sort', None)

    page_obj = Paginator(_with_annotation_status(base_qs, request.GET), ANNOTATIONS_PAGE_SIZE).get_page(request.GET.get('page'))

    users = list(AnnotationEntry.objects.exclude(created_by='')
                 .values_list('created_by', flat=True).distinct().order_by('created_by'))

    query = request.GET.copy()
    query.pop('page', None)
    query_no_status = query.copy()
    query_no_status.pop('status', None)
    return render(request, f'{app_name}/annotations_summary.html', {
        'page_obj': page_obj,
        'counts': counts,
        'total': sum(counts.values()),
        'obso_counts': obso_counts,
        'filters': request.GET,
        'users': users,
        'predefined_types': AnnotationEntry.PREDEFINED_TYPES,
        'statuses': ANNOTATION_STATUSES,
        'obso_categories': AnnotationEntry.OBSO_CATEGORIES,
        'eol_filters': EOL_FILTERS,
        'today': timezone.localdate(),
        'query_string': query.urlencode(),
        'query_no_status': query_no_status.urlencode(),
        'obso_query': obso_query.urlencode(),
        'has_filter': bool(_active_annotation_filters(request.GET)),
        'can_delete': _can_delete_annotations(request.user),
    })


@login_required
@require_http_methods(["POST"])
def annotations_bulk_action(request):
    """Edit, resolve, reopen or delete several entries: the ticked ones, or every entry matching the page filters."""
    def refuse(message, status=400):
        return JsonResponse({'success': False, 'message': message}, status=status)

    action = request.POST.get('action', '')
    if action not in dict(AnnotationBulkLog.ACTIONS):
        return refuse('Unknown action')
    allowed = _can_delete_annotations if action == AnnotationBulkLog.ACTION_DELETE else _can_annotate
    if not allowed(request.user):
        return refuse('Permission denied', 403)

    changes, note, details = None, '', {}
    if action == AnnotationBulkLog.ACTION_EDIT:
        changes, error = parse_changes(request.POST)
        if error:
            return refuse(error)
        details = {k: v.isoformat() if isinstance(v, datetime.date) else (v or '') for k, v in changes.items()}
    elif action == AnnotationBulkLog.ACTION_RESOLVE:
        note = request.POST.get('note', '').strip()
        details = {'comment': note} if note else {}

    filters = {}
    if request.POST.get('scope') == 'all':
        params = QueryDict(request.POST.get('query', ''))
        filters = _active_annotation_filters(params)
        if not filters:
            return refuse('Refused: no filter is set. Filter the annotations first.')
        qs = _with_annotation_status(_annotations_summary_queryset(request, params), params)
    else:
        ids = [int(i) for i in request.POST.get('ids', '').split(',') if i.isdigit()]
        if len(ids) > QUERY_CHUNK_SIZE:
            return refuse('Too many annotations selected')
        qs = AnnotationEntry.objects.filter(id__in=ids)

    # Ids are frozen now: the filters may no longer match once the entries are modified
    entry_ids = list(qs.order_by('SERVER_ID', 'id').values_list('id', flat=True))
    if not entry_ids:
        return refuse('No annotation selected')
    if str(len(entry_ids)) != request.POST.get('count', ''):
        return refuse('The list changed since the page was loaded. Reload it and try again.', 409)

    log = AnnotationBulkLog.objects.create(
        action=action, username=request.user.username, requested=len(entry_ids), filters=filters, details=details)

    def run():
        try:
            run_bulk_action(log, entry_ids, changes, note)
        except Exception as exc:
            logger.exception('Bulk annotation action %s failed (log %s)', action, log.pk)
            AnnotationBulkLog.objects.filter(pk=log.pk).update(error=str(exc) or type(exc).__name__)
        finally:
            connection.close()

    threading.Thread(target=run, daemon=True).start()
    return JsonResponse({'success': True, 'log_id': log.pk})


@login_required
def annotations_bulk_status(request, log_id):
    """Polling endpoint for annotations_bulk_action: progress read from the log row."""
    if not _can_annotate(request.user):
        return JsonResponse({'success': False, 'message': 'Permission denied'}, status=403)
    log = get_object_or_404(AnnotationBulkLog, pk=log_id)
    return JsonResponse({
        'processed': log.processed,
        'requested': log.requested,
        'changed': log.count,
        'done': bool(log.error) or log.processed >= log.requested,
        'error': log.error,
    })


@login_required
def annotations_log(request, log_id=None):
    """Log of the bulk actions; with log_id, content of the annotations removed by a bulk delete."""
    if not _can_annotate(request.user):
        return HttpResponse('Permission denied', status=403)

    log, server = None, ''
    if log_id is None:
        rows = AnnotationBulkLog.objects.all()
    else:
        log = get_object_or_404(AnnotationBulkLog, pk=log_id, action=AnnotationBulkLog.ACTION_DELETE)
        rows = log.deleted_entries.all()
        server = request.GET.get('server', '').strip()
        if server:
            rows = rows.filter(SERVER_ID__icontains=server)
    return render(request, f'{app_name}/annotations_log.html', {
        'log': log,
        'server': server,
        'page_obj': Paginator(rows, ANNOTATIONS_PAGE_SIZE).get_page(request.GET.get('page')),
    })


@login_required
def annotations_summary_export(request):
    """CSV export of the summary page with the same filters."""
    if not _can_annotate(request.user):
        return HttpResponse('Permission denied', status=403)

    qs = _with_annotation_status(_annotations_summary_queryset(request), request.GET)
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="inventory_annotations_{timezone.now():%Y-%m-%d}.csv"'
    writer = csv.writer(response, delimiter=';')
    writer.writerow(['Date', 'Server', 'Type', 'Annotation', 'ServiceNow', 'User', 'Status', 'Resolved by', 'Resolved at',
                     'Resolution comment', 'OBSO category', 'OBSO product', 'OBSO version', 'End of support', 'OBSO target'])
    for e in qs.iterator():
        writer.writerow([clean_value(v) for v in (
            timezone.localtime(e.created_at).strftime('%Y-%m-%d %H:%M'),
            e.SERVER_ID,
            e.type,
            e.text,
            e.servicenow,
            e.created_by,
            e.status,
            e.resolved_by,
            timezone.localtime(e.resolved_at).strftime('%Y-%m-%d %H:%M') if e.resolved_at else '',
            e.resolution_note,
            e.get_obso_category_display() if e.obso_category else '',
            e.obso_product,
            e.obso_version,
            e.obso_eol_date.isoformat() if e.obso_eol_date else '',
            e.obso_target,
        )])
    return response


_FIELD_TRACKING_CONFIG_PATH = os.path.join(os.path.dirname(__file__), 'field_tracking.json')


def _snapshot_qs_for_request(request, field_name, filter_field='', filter_value='', filter_field2='', filter_value2='', filter_field3='', filter_value3=''):
    """Return a filtered FieldSnapshotFiltered queryset based on request date params."""
    qs = FieldSnapshotFiltered.objects.filter(
        field_name=field_name,
        filter_field=filter_field,   filter_value=filter_value,
        filter_field2=filter_field2, filter_value2=filter_value2,
        filter_field3=filter_field3, filter_value3=filter_value3,
    )
    date_from = request.GET.get('date_from', '').strip()
    date_to   = request.GET.get('date_to', '').strip()
    if date_from or date_to:
        if date_from:
            qs = qs.filter(date__gte=date_from)
        if date_to:
            qs = qs.filter(date__lte=date_to)
    else:
        try:
            days = int(request.GET.get('days', 90))
        except ValueError:
            days = 90
        if days > 0:
            qs = qs.filter(date__gte=datetime.date.today() - datetime.timedelta(days=days))
    return qs


@login_required
def field_snapshots_dashboard(request):
    if not has_perm(request.user, 'inventory.view'):
        return redirect('login')
    try:
        with open(_FIELD_TRACKING_CONFIG_PATH, 'r', encoding='utf-8') as f:
            fields_config = json.load(f)
    except FileNotFoundError:
        fields_config = []

    # Build {field_name: {filters: [...], combinations: [...]}} for scope dropdowns
    filter_options: dict = {}
    for fc in fields_config:
        fn = fc['field']
        filters_list = []
        for fconf in fc.get('filters', []):
            ff = fconf['field']
            values = list(
                FieldSnapshotFiltered.objects
                .filter(field_name=fn, filter_field=ff, filter_field2='')
                .values_list('filter_value', flat=True)
                .distinct()
                .order_by('filter_value')
            )
            if values:
                filters_list.append({
                    'field': ff,
                    'label': fconf.get('label', ff),
                    'values': values,
                })
        combinations = [combo['fields'] for combo in fc.get('filter_combinations', [])]
        if filters_list:
            filter_options[fn] = {'filters': filters_list, 'combinations': combinations}

    last_snapshot = SnapshotStatus.objects.order_by('-date_import').first()

    return render(request, 'inventory/field_snapshots.html', {
        'fields_config': fields_config,
        'fields_config_json': json.dumps(fields_config),
        'filter_options_json': json.dumps(filter_options),
        'last_snapshot': last_snapshot,
    })


@login_required
def field_snapshots_data(request):
    """JSON time-series for a tracked field: {labels, datasets}."""
    if not has_perm(request.user, 'inventory.view'):
        return JsonResponse({'error': 'Forbidden'}, status=403)

    field_name = request.GET.get('field', '').strip()
    if not field_name:
        return JsonResponse({'error': 'field parameter required'}, status=400)

    filter_field  = request.GET.get('filter_field',  '').strip()
    filter_value  = request.GET.get('filter_value',  '').strip()
    filter_field2 = request.GET.get('filter_field2', '').strip()
    filter_value2 = request.GET.get('filter_value2', '').strip()
    filter_field3 = request.GET.get('filter_field3', '').strip()
    filter_value3 = request.GET.get('filter_value3', '').strip()

    qs = _snapshot_qs_for_request(request, field_name, filter_field, filter_value, filter_field2, filter_value2, filter_field3, filter_value3)
    rows = list(qs.order_by('date').values('date', 'counts'))
    if not rows:
        return JsonResponse({'labels': [], 'datasets': []})

    date_set = sorted({r['date'] for r in rows})
    value_totals: dict = {}
    data_by_value: dict = {}

    for r in rows:
        for fv, count in r['counts'].items():
            if fv not in data_by_value:
                data_by_value[fv] = {}
                value_totals[fv] = 0
            data_by_value[fv][r['date']] = count
            value_totals[fv] += count

    value_set = sorted(value_totals, key=lambda v: value_totals[v], reverse=True)
    labels = [d.strftime('%d.%m.%Y') for d in date_set]
    datasets = [
        {'label': v or '(empty)', 'data': [data_by_value[v].get(d) for d in date_set]}
        for v in value_set
    ]
    return JsonResponse({'labels': labels, 'datasets': datasets})


@login_required
def field_snapshots_export(request):
    """Export snapshot data as Excel. all=1 exports every tracked field (one sheet each)."""
    import io
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Side, Border
    from openpyxl.utils import get_column_letter

    if not has_perm(request.user, 'inventory.view'):
        return JsonResponse({'error': 'Forbidden'}, status=403)

    try:
        with open(_FIELD_TRACKING_CONFIG_PATH, 'r', encoding='utf-8') as f:
            fields_config = json.load(f)
    except FileNotFoundError:
        fields_config = []

    label_map = {fc['field']: fc.get('label', fc['field']) for fc in fields_config}

    if request.GET.get('all') == '1':
        field_names = [fc['field'] for fc in fields_config]
        filename = f"field_trends_all_{datetime.date.today():%Y%m%d}.xlsx"
    else:
        field_name = request.GET.get('field', '').strip()
        if not field_name:
            return JsonResponse({'error': 'field parameter required'}, status=400)
        field_names = [field_name]
        filename = f"field_trends_{field_name}_{datetime.date.today():%Y%m%d}.xlsx"

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    header_font  = Font(bold=True, color='FFFFFF')
    header_fill  = PatternFill('solid', fgColor='4F46E5')
    center_align = Alignment(horizontal='center')
    right_align  = Alignment(horizontal='right')
    thin_border  = Border(
        bottom=Side(style='thin', color='E2E8F0'),
        right=Side(style='thin', color='E2E8F0'),
    )

    export_filter_field  = request.GET.get('filter_field',  '').strip()
    export_filter_value  = request.GET.get('filter_value',  '').strip()
    export_filter_field2 = request.GET.get('filter_field2', '').strip()
    export_filter_value2 = request.GET.get('filter_value2', '').strip()
    export_filter_field3 = request.GET.get('filter_field3', '').strip()
    export_filter_value3 = request.GET.get('filter_value3', '').strip()

    for field_name in field_names:
        # For "export all", always use global data (no filter)
        is_single = len(field_names) == 1
        ff  = export_filter_field  if is_single else ''
        fv  = export_filter_value  if is_single else ''
        ff2 = export_filter_field2 if is_single else ''
        fv2 = export_filter_value2 if is_single else ''
        ff3 = export_filter_field3 if is_single else ''
        fv3 = export_filter_value3 if is_single else ''

        rows = list(
            _snapshot_qs_for_request(request, field_name, ff, fv, ff2, fv2, ff3, fv3)
            .order_by('date')
            .values('date', 'counts')
        )
        if not rows:
            continue

        date_set     = sorted({r['date'] for r in rows}, reverse=True)
        value_totals: dict = {}
        data_matrix:  dict = {}

        for r in rows:
            for v, count in r['counts'].items():
                if v not in data_matrix:
                    data_matrix[v]  = {}
                    value_totals[v] = 0
                data_matrix[v][r['date']] = count
                value_totals[v] += count

        value_set = sorted(value_totals)  # alphabetical for export columns

        sheet_title = label_map.get(field_name, field_name)[:31]
        ws = wb.create_sheet(title=sheet_title)

        # ── Summary row ──────────────────────────────────────────────────────────
        if request.GET.get('date_from') or request.GET.get('date_to'):
            date_from_str = request.GET.get('date_from', '…')
            date_to_str   = request.GET.get('date_to', '…')
            period_str = f"From {date_from_str} to {date_to_str}"
        else:
            try:
                n_days = int(request.GET.get('days', 90))
            except ValueError:
                n_days = 90
            period_str = f"Last {n_days} days" if n_days > 0 else "All data"

        filter_parts = []
        if ff  and fv:  filter_parts.append(f"{ff} = {fv}")
        if ff2 and fv2: filter_parts.append(f"{ff2} = {fv2}")
        if ff3 and fv3: filter_parts.append(f"{ff3} = {fv3}")
        filter_str = " + ".join(filter_parts) if filter_parts else "No filter"

        summary = (
            f"{label_map.get(field_name, field_name)}"
            f"  |  {period_str}"
            f"  |  Filter: {filter_str}"
            f"  |  Exported {datetime.date.today():%d.%m.%Y}"
        )

        headers = ['Date', 'Total'] + [v or '(empty)' for v in value_set]
        summary_cell = ws.cell(row=1, column=1, value=summary)
        summary_cell.font      = Font(italic=True, color='5A6272')
        summary_cell.fill      = PatternFill('solid', fgColor='F0F2F7')
        summary_cell.alignment = Alignment(horizontal='left', vertical='center')
        if len(headers) > 1:
            ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
        ws.row_dimensions[1].height = 18

        # ── Header row ───────────────────────────────────────────────────────────
        for col, h in enumerate(headers, 1):
            cell = ws.cell(row=2, column=col, value=h)
            cell.font      = header_font
            cell.fill      = header_fill
            cell.alignment = center_align

        # ── Data rows ────────────────────────────────────────────────────────────
        bold_font = Font(bold=True)
        for row_idx, date in enumerate(date_set, 3):
            ws.cell(row=row_idx, column=1, value=date.strftime('%d.%m.%Y')).alignment = center_align
            row_total = sum(data_matrix[v].get(date, 0) for v in value_set)
            total_cell = ws.cell(row=row_idx, column=2, value=row_total)
            total_cell.alignment = center_align
            total_cell.font      = bold_font
            total_cell.border    = thin_border
            for col_idx, v in enumerate(value_set, 3):
                cell = ws.cell(row=row_idx, column=col_idx, value=data_matrix[v].get(date, 0))
                cell.alignment = center_align
                cell.border    = thin_border

        # Auto column widths
        for col_idx, h in enumerate(headers, 1):
            ws.column_dimensions[get_column_letter(col_idx)].width = max(10, len(str(h)) + 2)

        ws.freeze_panes = 'B3'

    if not wb.sheetnames:
        return HttpResponse('No data found', status=404)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    response = HttpResponse(
        buf.read(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


# ── History Query (ServerHistory SCD2) ───────────────────────────────────────

@login_required
def history_query(request):
    """Render the ad-hoc history query builder page."""
    if not has_perm(request.user, 'inventory.history'):
        return render(request, '403.html', status=403)
    from inventory.history_query_engine import get_meta, get_all_filter_values

    meta = get_meta()
    field_values = get_all_filter_values()

    first_row  = ServerHistory.objects.order_by('valid_from').values('valid_from').first()
    first_date = first_row['valid_from'] if first_row else None

    presets = [
        {'id': 'os-trends',   'label': 'OS trends'},
        {'id': 'cpu-region',  'label': 'CPU by Region'},
        {'id': 'srv-env',     'label': 'Servers by Env'},
        {'id': 'os-region',   'label': 'OS × Region'},
        {'id': 'ram-dc',      'label': 'RAM by Datacenter'},
        {'id': 'srv-type',    'label': 'Servers by Type'},
        {'id': 'srv-maker',   'label': 'Servers by Manufacturer'},
        {'id': 'apps-region', 'label': 'Apps by Region'},
    ]

    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    saved_qs = list(
        SavedHistoryQuery.objects.filter(user_profile=profile)
        .values('id', 'name', 'spec')
    )

    return render(request, 'inventory/history_query.html', {
        'meta_json':          json.dumps(meta),
        'field_values_json':  json.dumps(field_values),
        'first_date':         first_date,
        'presets':            presets,
        'today':              datetime.date.today().isoformat(),
        'saved_queries_json': json.dumps(saved_qs),
    })


@login_required
def history_data(request):
    """Run a history query and return JSON for Chart.js."""
    if not has_perm(request.user, 'inventory.history'):
        return JsonResponse({'error': 'Access denied'}, status=403)
    from datetime import date as _date
    from inventory.history_query_engine import get_meta, run_query

    meta = get_meta()
    fields_meta = meta['fields']

    measure_field = request.GET.get('measure_field', 'SERVER_ID')
    if measure_field not in fields_meta:
        return JsonResponse({'error': 'Invalid measure field'}, status=400)

    measure_agg = request.GET.get('measure_agg', 'count_distinct')
    allowed_aggs = fields_meta[measure_field].get('aggregations', [])
    if measure_agg not in allowed_aggs:
        return JsonResponse({'error': 'Invalid aggregation for this field'}, status=400)

    group_by = [
        g for g in request.GET.getlist('group_by')
        if g in fields_meta and fields_meta[g].get('groupable')
    ][:2]

    filter_fields = request.GET.getlist('filter_field')
    filter_ops    = request.GET.getlist('filter_op')
    filter_values = request.GET.getlist('filter_value')
    filters = [
        {'field': ff, 'op': fo, 'value': fv}
        for ff, fo, fv in zip(filter_fields, filter_ops, filter_values)
        if ff in fields_meta and fields_meta[ff].get('filterable')
    ]

    try:
        start = _date.fromisoformat(request.GET.get('start', '2026-01-01'))
        end   = _date.fromisoformat(request.GET.get('end',   str(_date.today())))
    except ValueError:
        return JsonResponse({'error': 'Invalid date'}, status=400)

    step = request.GET.get('step', 'month')
    if step not in ('day', 'week', 'month'):
        step = 'month'
    chart_limit = min(int(request.GET.get('top_n', '10')), 30)

    data = run_query(
        {'measure_field': measure_field, 'measure_agg': measure_agg,
         'group_by': group_by, 'filters': filters,
         'start': start, 'end': end, 'step': step},
        chart_limit=chart_limit,
    )
    return JsonResponse(data)


@login_required
def history_export(request):
    """Export the current history query result as an Excel file (all series)."""
    if not has_perm(request.user, 'inventory.history'):
        return render(request, '403.html', status=403)
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter
    from datetime import date as _date
    from inventory.history_query_engine import get_meta, run_query

    meta = get_meta()
    fields_meta = meta['fields']

    measure_field = request.GET.get('measure_field', 'SERVER_ID')
    measure_agg   = request.GET.get('measure_agg', 'count_distinct')
    group_by = [g for g in request.GET.getlist('group_by') if g in fields_meta][:2]
    filter_fields = request.GET.getlist('filter_field')
    filter_ops    = request.GET.getlist('filter_op')
    filter_values = request.GET.getlist('filter_value')
    filters = [
        {'field': ff, 'op': fo, 'value': fv}
        for ff, fo, fv in zip(filter_fields, filter_ops, filter_values)
        if ff in fields_meta and fields_meta[ff].get('filterable')
    ]

    try:
        start = _date.fromisoformat(request.GET.get('start', '2026-01-01'))
        end   = _date.fromisoformat(request.GET.get('end',   str(_date.today())))
    except ValueError:
        return HttpResponse('Invalid date', status=400)

    step = request.GET.get('step', 'month')
    # Export all series — chart_limit ignored in Excel
    data = run_query(
        {'measure_field': measure_field, 'measure_agg': measure_agg,
         'group_by': group_by, 'filters': filters,
         'start': start, 'end': end, 'step': step},
        chart_limit=9999,
    )

    measure_label = fields_meta.get(measure_field, {}).get('label', measure_field)
    agg_label     = meta.get('agg_labels', {}).get(measure_agg, measure_agg)
    gb_labels     = ' + '.join(fields_meta.get(g, {}).get('label', g) for g in group_by) or 'None'
    filter_desc   = ', '.join(f"{f['field']}={f['value']}" for f in filters) or 'None'

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'History Query'

    summary = (
        f"Measure: {measure_label} ({agg_label}) | Group by: {gb_labels} | "
        f"Filters: {filter_desc} | Period: {start} → {end} ({step}) | "
        f"Exported {_date.today().strftime('%d.%m.%Y')}"
    )
    ws.append([summary])
    ws.cell(1, 1).font = Font(italic=True, size=10)
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max(2, len(data['datasets']) + 1))

    true_totals = data.get('true_totals')
    headers = ['Date', 'Total'] + [ds['label'] for ds in data['datasets']]
    ws.append(headers)
    hdr_fill = PatternFill('solid', fgColor='A8D5BA')
    for col_idx, h in enumerate(headers, 1):
        cell = ws.cell(2, col_idx)
        cell.font = Font(bold=True, size=10)
        cell.fill = hdr_fill
        cell.alignment = Alignment(horizontal='center')
        ws.column_dimensions[get_column_letter(col_idx)].width = max(12, len(str(h)) + 2)

    ws.freeze_panes = 'C3'

    for i, label in enumerate(data['labels']):
        total_val = true_totals[i] if true_totals else sum(ds['data'][i] or 0 for ds in data['datasets'])
        row = [label, total_val] + [ds['data'][i] for ds in data['datasets']]
        ws.append(row)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    filename = f"server_history_{measure_field}_{_date.today().strftime('%Y%m%d')}.xlsx"
    response = HttpResponse(
        buf.read(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@login_required
def history_drilldown(request):
    """Server list for a specific date+group combination (right panel drill-down)."""
    if not has_perm(request.user, 'inventory.history'):
        return JsonResponse({'error': 'Access denied'}, status=403)
    from datetime import date as _date
    from inventory.history_query_engine import get_meta, drilldown_servers, _DRILLDOWN_LIMIT

    meta = get_meta()
    fields_meta = meta['fields']

    try:
        point_date = _date.fromisoformat(request.GET.get('date', ''))
    except (ValueError, TypeError):
        return JsonResponse({'error': 'Invalid date'}, status=400)

    group_by     = [g for g in request.GET.getlist('group_by') if g in fields_meta][:2]
    group_values = request.GET.getlist('group_value')[:2]

    measure_field = request.GET.get('measure_field', 'SERVER_ID')
    if measure_field not in fields_meta:
        measure_field = 'SERVER_ID'
    measure_agg = request.GET.get('measure_agg', 'count_distinct')
    if measure_agg not in ('count_distinct', 'sum'):
        measure_agg = 'count_distinct'

    filter_fields = request.GET.getlist('filter_field')
    filter_ops    = request.GET.getlist('filter_op')
    filter_vals   = request.GET.getlist('filter_value')
    filters = [
        {'field': f, 'op': o, 'value': v}
        for f, o, v in zip(filter_fields, filter_ops, filter_vals)
        if f in fields_meta and fields_meta[f].get('filterable')
    ]

    export = request.GET.get('export') == '1'
    result = drilldown_servers(point_date, group_by, group_values, filters,
                               measure_field=measure_field, measure_agg=measure_agg,
                               limit=0 if export else _DRILLDOWN_LIMIT)
    return JsonResponse(result)


@login_required
def history_diff(request):
    """Compare two inventory snapshots and return added/removed/changed servers."""
    if not has_perm(request.user, 'inventory.history'):
        return JsonResponse({'error': 'Access denied'}, status=403)
    from datetime import date as _date
    from inventory.history_query_engine import compare_snapshots

    try:
        date_a = _date.fromisoformat(request.GET.get('date_a', ''))
        date_b = _date.fromisoformat(request.GET.get('date_b', ''))
    except (ValueError, TypeError):
        return JsonResponse({'error': 'Invalid dates'}, status=400)

    if date_a >= date_b:
        return JsonResponse({'error': 'date_a must be before date_b'}, status=400)

    export = request.GET.get('export') == '1'
    result = compare_snapshots(date_a, date_b, limit=0 if export else 500)
    return JsonResponse(result)


@login_required
def save_history_query(request):
    """Save or overwrite a named history query for the current user."""
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)

    import json as _json
    try:
        body = _json.loads(request.body)
    except ValueError:
        return JsonResponse({'error': 'Invalid JSON'}, status=400)

    name = (body.get('name') or '').strip()
    spec = body.get('spec')
    if not name:
        return JsonResponse({'error': 'Name is required'}, status=400)
    if len(name) > 100:
        return JsonResponse({'error': 'Name must be 100 characters or fewer'}, status=400)
    if not spec or not isinstance(spec, dict):
        return JsonResponse({'error': 'Spec is required'}, status=400)

    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    obj, created = SavedHistoryQuery.objects.update_or_create(
        user_profile=profile,
        name=name,
        defaults={'spec': spec},
    )
    return JsonResponse({'id': obj.id, 'name': obj.name, 'created': created})


@login_required
def delete_history_query(request, query_id):
    """Delete a saved history query owned by the current user."""
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)

    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    deleted, _ = SavedHistoryQuery.objects.filter(id=query_id, user_profile=profile).delete()
    if not deleted:
        return JsonResponse({'error': 'Not found'}, status=404)
    return JsonResponse({'deleted': query_id})

