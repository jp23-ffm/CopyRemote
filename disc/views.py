import csv
import datetime
import django
import io
import json
import math
import os
import re
import time
import threading
from types import SimpleNamespace
import uuid
import socket

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.core.cache import cache
from django.db import models, transaction
from django.db.models import Q, F, Case, When, Count, OuterRef, Subquery
from django.db.models.functions import Upper
from django.http import FileResponse, JsonResponse, HttpResponse, HttpResponseRedirect, StreamingHttpResponse, QueryDict
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_http_methods
from django.views.decorators.csrf import csrf_exempt

from collections import defaultdict, Counter
from .exports import generate_csv, generate_excel, EXPORT_DIR
from urllib.parse import urlencode, parse_qs, unquote, quote_plus
from functools import lru_cache
from threading import Lock

from common.views import generate_charts
from .models import AnalysisSnapshot, AnalysisSnapshotBreakdown, ServerDiscrepancy, DiscrepancyTracking, DiscrepancyAnnotation, ImportStatus, ExcludedServer, DailyPamelaDBSummary, ServerDiscrepancyPamela, PamelaDiscrepancyTracking, PamelaAnalysisSnapshot, PamelaImportStatus, safe_percentage, safe_percentage_clean
from .utils import get_trend_data, compute_days_open, compute_tool_days_open, days_open_cutoff
from .pamela_sync import PAMELA_TOOL_CHOICES, PAMELA_TOOL_LABELS
from django.utils.dateparse import parse_datetime
from userapp.models import UserProfile, SavedSearch, SavedOptions, UserPermissions
from accessrights.helpers import has_perm


app_name=__package__.split('.')[-1]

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
            
            #print(f"[get_field_labels] Reloaded field_labels.json (mtime: {current_file_mtime})")
            
        except (OSError, json.JSONDecodeError) as e:
            #print(f"[get_field_labels] Error loading field_labels.json: {e}")
            return _field_labels_cache
    
    return _field_labels_cache


def get_filter_mapping():

    json_path = os.path.join(os.path.dirname(__file__), 'field_labels.json')
    with open(json_path, "r", encoding="utf-8") as f:
        field_labels = json.load(f)

    # Initialize an empty dictionary to store the filter mapping
    FILTER_MAPPING = {}
    
    # Iterate over each field defined in the fields section of the JSON configuration
    for field_name, field_properties in field_labels['fields'].items():
        FILTER_MAPPING[field_name] = field_name  # Map the field to the attribute of the model

    # Return the filter mapping dictionary
    return FILTER_MAPPING
    
    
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
       

# View to display the server information - Main View
@login_required
def server_view(request):

    if not has_perm(request.user, 'discrepancies.access'):
        return render(request, 'accessrights/denied.html', status=403)
        
    # Get the user's profile if it already exists in the table userapp_userprofile
    localhostname = socket.gethostname()    

    try:
        profile = UserProfile.objects.get(user=request.user)
    except UserProfile.DoesNotExist:
        profile = UserProfile.objects.create(user=request.user)

    # Read and save the field_labels.json information
    json_data = get_field_labels()
     
    # Initialize the filters dictionary
    filters = {}

    # Create the filter using the parameter passed in the URL with request.GET.get
    for field_key, field_info in json_data['fields'].items():
        input_name = field_info.get('inputname')
        if input_name:
            filter_value = request.GET.get(input_name, '').split(',')
            filters[field_key] = [v for v in filter_value if v]

    # Build the query based on the filters values extracted earlier
    all_servers = ServerDiscrepancy.objects.all()

    excluded_names = set(ExcludedServer.objects.values_list('server_name', flat=True))
    if excluded_names:
        all_servers = all_servers.exclude(SERVER_ID__in=excluded_names)

    combined_filter_query = Q()
    for key, values in filters.items():
        if not values:
            continue
        if key in ('ANNOTATION', 'days_open'):
            continue

        # Build the query for this field
        query = construct_query(key, values)
        combined_filter_query &= query  # Combine with AND

    if combined_filter_query:
        all_servers = all_servers.filter(combined_filter_query)

    # Handle ANNOTATION filter: filter servers by annotation comment
    annotation_terms = [v for v in filters.get('ANNOTATION', []) if v]
    if annotation_terms:
        matching_ids = DiscrepancyAnnotation.objects.filter(
            construct_query('comment', annotation_terms)
        ).values_list('SERVER_ID', flat=True)
        all_servers = all_servers.filter(SERVER_ID__in=matching_ids)

    # any_inconsistency=KO -> OR between alive and dead inconsistency (virtual param)
    any_inc = request.GET.get('any_inconsistency', '').strip()
    if any_inc:
        all_servers = all_servers.filter(
            Q(alive_status_inconsistent__icontains=any_inc) | Q(dead_status_inconsistent__icontains=any_inc)
        )

    # days_open filter — restrict to servers open for at least N days
    days_open_param = request.GET.get('days_open', '').strip()
    if days_open_param.isdigit() and int(days_open_param) > 0:
        cutoff = days_open_cutoff(int(days_open_param))
        matching_ids = DiscrepancyTracking.objects.filter(
            oldest_first_seen__lte=cutoff
        ).values_list('SERVER_ID', flat=True)
        all_servers = all_servers.filter(SERVER_ID__in=matching_ids)

    # Get filtered and sorted servers
    sort_field = request.GET.get('sort', 'SERVER_ID')
    sort_order = request.GET.get('order', 'asc')

    if sort_field == 'days_open':
        oldest = DiscrepancyTracking.objects.filter(
            SERVER_ID=OuterRef('SERVER_ID')
        ).values('oldest_first_seen')[:1]
        all_servers = all_servers.annotate(oldest_issue=Subquery(oldest))
        # Invert: asc days_open = fewest days first = newest oldest_first_seen first
        order_expr = F('oldest_issue').desc(nulls_last=True) if sort_order == 'asc' else F('oldest_issue').asc(nulls_last=True)
    elif sort_field == 'ANNOTATION':
        # ANNOTATION is not a real DB field — fall back to SERVER_ID sort
        order_expr = F('SERVER_ID').asc(nulls_last=True)
    else:
        # Validate sort_field against known fields to prevent injection
        valid_sort_fields = {f_key for f_key in json_data.get('fields', {}).keys() if f_key not in ('days_open', 'ANNOTATION')}
        if sort_field not in valid_sort_fields:
            sort_field = 'SERVER_ID'
        order_expr = F(sort_field).asc(nulls_last=True) if sort_order == 'asc' else F(sort_field).desc(nulls_last=True)

    filtered_servers = all_servers.order_by(order_expr)
   
    # Define some pagination settings that will be passed as context
    page_size = int(request.GET.get('page_size', 50))
    page_number = request.GET.get("page")
   
    # Json part - Reading of field_labels.json to set element dynamically
    
    # Read and store the sections categories and fields of field_labels.json
    json_data_categories=json_data.get("categories", {})
    json_data_fields=json_data.get("fields", {})
    validation_errors = json_data.get('validation_errors', {})

    # Generation of the information loaded form field_labels.json to create the search boxes, the dropdown lists and populate their content
    finalfields = [(field, info) for field, info in json_data_fields.items()]  # Read all items in the json fields section
    
    table_fields=[]
    # Loop in the fields items: if some have the attribute listbox, generate the content to display it the associated drop down list in the view

    cacheset=False
    for key, val in finalfields:
        listbox_value=val.get("listbox", '')
        listempty_value=val.get("listempty", '') 
        if listbox_value:
            if listempty_value =="True":
                # listextra: additional markers produced by the analysis (e.g. retired application)
                listbox_evaluated_disc = ['MISSING'] + [x.strip() for x in val.get("listextra", '').split(',') if x.strip()]
            else:
                # Options reflect the current filter (no cache: values depend on the request)
                listbox_evaluated_disc = all_servers.values_list(key, flat=True).distinct().order_by(key)

            if listbox_evaluated_disc:  # Sort the entry to put "EMPTY" at the end
                listbox_evaluated_disc = list(listbox_evaluated_disc)
                if any(x is None or x.upper() == "EMPTY" for x in listbox_evaluated_disc):
                    has_na = any(isinstance(x, str) and x.upper() == "EMPTY" for x in listbox_evaluated_disc)  #"EMPTY" in listbox_evaluated_disc
                    listbox_evaluated_disc = [
                        x for x in listbox_evaluated_disc if x is not None and x != "" and x.upper() != "EMPTY"
                    ]

                    listbox_evaluated_disc.sort()
                    if has_na:
                        listbox_evaluated_disc.append("EMPTY")
        else:
            listbox_evaluated_disc = '' 
          
        # Create a table_fields item with information from the json: this information will be used for the HTML creation
        table_fields.append({
    		"name":key,
    	  	"displayname":val.get("displayname", key),
    	  	"inputname":val.get("inputname", key),
    		"listbox":listbox_evaluated_disc,
    	  	"listboxmsg":val.get("listboxmsg", 'Select an option'),
    	  	"listid":val.get("listid", 'missingid'),
    	  	"selectionsection":val.get("selectionsection", 'cat0'),
        })
        
    # Generation of the information loaded form field_labels.json to create the category tree and its sub-categories
    grouped=defaultdict(list)
    for key, value in json_data_fields.items():
        if (isinstance(value, dict)):
            section=value.get('selectionsection', '').strip()
            displayname=value.get('displayname', '').strip()
            ischecked=bool(value.get('ischecked') == "True")
            ischeckeddisabled=bool(value.get('ischeckeddisabled') == "True")
            
            if not displayname:
               displayname=key

            if section in json_data_categories:
                grouped[section].append({
                    'key':key,
                    'displayname':displayname,
                    'ischecked':ischecked,
                    'ischeckeddisabled':ischeckeddisabled
                })
                
    category_fields = [
        {
            'category':cat,
            'title':json_data_categories[cat],
            'fields': grouped[cat]
        }
        for cat in json_data_categories
        if cat in grouped and cat != 'cat0'
    ]
    
    profile = UserProfile.objects.get(user=request.user)
    last_status = ImportStatus.objects.order_by('-date_import').first()
    visible_columns = request.GET.get("visible_columns")
    
    # Processing according to display mode
    display_servers = []
    
    # Get model fields (exclude technical fields)
    model_fields = []
    excluded_fields = {field_name for field_name in json_data['fields'].keys() 
        if field_name.endswith('_inconsistent')}

    for field_name, field_info in json_data['fields'].items():     
        if field_name not in excluded_fields:
            model_fields.append({
                'name': field_name,
                'verbose_name': field_info.get('displayname', field_name.replace('_', ' ').title()),
                'is_hostname': field_name == 'SERVER_ID'
            })

    
    paginator = Paginator(filtered_servers, page_size)
    page_obj_raw = paginator.get_page(request.GET.get('page'))

    # Convert only the current page to list
    current_page_servers = list(page_obj_raw)

    # Process servers from current page
    for server in current_page_servers:
        display_servers.append({
            'hostname': server.SERVER_ID,
            'primary_server': server
        })

    # Fetch tracker data for current page servers
    hostnames_in_page = [s['hostname'] for s in display_servers]
    if hostnames_in_page:
        trackers = DiscrepancyTracking.objects.filter(SERVER_ID__in=hostnames_in_page)
        tracker_dict = {t.SERVER_ID: t for t in trackers}

        # Fields actively filtered — used for context-sensitive days_open
        active_filter_fields = {k for k, v in filters.items() if v and k not in ('days_open', 'ANNOTATION')}

        for server_group in display_servers:
            tracker = tracker_dict.get(server_group['hostname'])
            server_group['tracker'] = tracker
            server_group['tracker_json'] = json.dumps(tracker.active_issues) if tracker else '{}'
            server_group['primary_server'].days_open = compute_days_open(tracker, active_filter_fields)


    # Load annotations for current page servers
    annotations = DiscrepancyAnnotation.objects.filter(SERVER_ID__in=hostnames_in_page)
    annotations_dict = {ann.SERVER_ID: ann for ann in annotations}
    for server_group in display_servers:
        server_group['annotation'] = annotations_dict.get(server_group['hostname'])
    
    page_obj = create_page_wrapper(display_servers, page_obj_raw)
    total_servers_stat = paginator.count

    # Load saved searches for this user/app
    saved_searches = SavedSearch.objects.filter(
        user_profile__user=request.user, view=app_name
    ).order_by('name')

    # Rendering servers.html with the corresponding context

    context = {
        'page_obj' : page_obj,  # Pagination object
        'table_fields' : table_fields,  # Information for the dynamic creation of table columns, input boxes and list boxes
        'category_fields' : category_fields,  # Information for the dynamic creation of the catgeory tree
        'appname' : app_name,  # Application name
        'page_size' : page_size,  # Number of objects per page
        'current_filters': filters,  # Filters defined above
        'json_data' : json.dumps(json_data),  # Json content
        'last_status' : last_status,  # Last import state
        'loggedonuser' : request.user,  # Logon name
        'model_fields': model_fields,
        'total_servers': total_servers_stat,
        'cacheset': cacheset,
        'sort_field': sort_field,
        'sort_order': sort_order,        
        'localhostname': localhostname, 
        'validation_errors': validation_errors,
        'saved_searches': saved_searches,
    }   

    return render(request, f'{app_name}/servers.html', context)


@login_required
def dashboard_view(request):
    # Main dashboard view displaying data quality metrics

    if not has_perm(request.user, 'discrepancies.access'):
        return render(request, 'accessrights/denied.html', status=403)

    # Load dashboard configuration from JSON
    config_path = os.path.join(os.path.dirname(__file__), 'discrepancies_dashboard.json' )
    with open(config_path, 'r') as f:
        config = json.load(f)

    # Permanent filter — read saved selection for this user
    json_data = get_field_labels()
    permanent_filter_names = list(json_data.get('permanentfilters', {}).keys())
    permanent_filter_selection = 'All Servers'
    permanent_filter_label = 'All Servers'
    permanent_filter_description = ''
    saved_searches = SavedSearch.objects.none()
    fields_info = json_data.get('fields', {})
    field_to_inputname = {fname: finfo.get('inputname', fname.lower())
                          for fname, finfo in fields_info.items()}
    inputname_to_field = {finfo.get('inputname', fname.lower()): fname
                          for fname, finfo in fields_info.items()}
    field_displayname   = {fname: finfo.get('displayname', fname)
                          for fname, finfo in fields_info.items()}    
    
    if request.user.is_authenticated:
        try:
            profile = UserProfile.objects.get(user=request.user)
            saved_searches = list(SavedSearch.objects.filter(
                user_profile=profile, view=app_name
            ).order_by('name'))            
            user_options = SavedOptions.objects.get(user_profile=profile)
            saved = user_options.discrepancies_permanentfilter
            if saved and saved in permanent_filter_names:
                permanent_filter_selection = saved
                permanent_filter_label = saved
                pf_def = json_data.get('permanentfilters', {}).get(saved, {})
                permanent_filter_description = ' & '.join(
                    f'{field_displayname.get(f, f)} = {", ".join(v)}' for f, v in pf_def.items()
                )
            elif saved and saved.startswith('ss:'):
                try:
                    ss_id = int(saved[3:])
                    ss = SavedSearch.objects.get(id=ss_id, user_profile=profile)
                    permanent_filter_selection = saved
                    permanent_filter_label = ss.name
                    _METRIC_FIELDS = {'alive_status_inconsistent', 'dead_status_inconsistent', 'terminated_subscription_inconsistent', 'missing_fields'}
                    parts = []
                    for inputname, value in ss.filters.items():
                        field = inputname_to_field.get(inputname, inputname)
                        if field in _METRIC_FIELDS:
                            continue
                        label = field_displayname.get(field, field)
                        clean = [v.lstrip('@') for v in (value.split(',') if isinstance(value, str) else value)]
                        parts.append(f'{label} = {", ".join(clean)}')
                    permanent_filter_description = ' & '.join(parts) if parts else ss.name
                except (ValueError, SavedSearch.DoesNotExist):
                    pass
            elif saved and saved.startswith('multi:'):
                permanent_filter_selection = saved
                _METRIC_FIELDS = {'alive_status_inconsistent', 'dead_status_inconsistent', 'terminated_subscription_inconsistent', 'missing_fields'}
                desc_parts = []
                label_parts = []
                for part in saved[6:].split('|'):
                    if ':' not in part:
                        continue
                    inputname, raw_values = part.split(':', 1)
                    field = inputname_to_field.get(inputname)
                    if field and field not in _METRIC_FIELDS:
                        lbl = field_displayname.get(field, field)
                        clean = [v.lstrip('@') for v in raw_values.split(',') if v.strip()]
                        desc_parts.append(f'{lbl} = {", ".join(clean)}')
                        label_parts.extend(clean)
                permanent_filter_description = ' & '.join(desc_parts)
                permanent_filter_label = ', '.join(label_parts) if label_parts else 'Multi-filter'
        except (UserProfile.DoesNotExist, SavedOptions.DoesNotExist):
            pass

    # Get the latest analysis snapshot
    try:
        latest_snapshot = AnalysisSnapshot.objects.latest('analysis_date')
    except AnalysisSnapshot.DoesNotExist:
        # No analysis has been run yet
        context = {
            'no_data': True,
            'message': 'No analysis has been run yet. Please run the discrepancy analysis first.',
        }
        return render(request, 'discrepancies/discrepancies_dashboard.html', context)

    # ── Mapping metric name → field name (for missing_fields__icontains) ───
    _METRIC_TO_FIELD = {
        'missing_live_status_count':       'LIVE_STATUS',
        'missing_osshortname_count':       'OSSHORTNAME',
        'missing_osfamily_count':          'OSFAMILY',
        'missing_snow_supportgroup_count': 'SNOW_SUPPORTGROUP',
        'missing_machine_type_count':      'MACHINE_TYPE',
        'missing_manufacturer_count':      'MANUFACTURER',
        'missing_country_count':           'COUNTRY',
        'missing_app_auid_value_count':    'APP_AUID_VALUE',
        'missing_app_name_value_count':    'APP_NAME_VALUE',
        'missing_region_count':            'REGION',
        'missing_city_count':              'CITY',
        'missing_infraversion_count':      'INFRAVERSION',
        'missing_ipaddress_count':         'IPADDRESS',
        'missing_snow_status_count':       'SNOW_STATUS',
        'missing_idrac_name_count':        'IDRAC_NAME',
        'missing_idrac_ip_count':          'IDRAC_IP',
    }

    _pf_filters = json_data.get('permanentfilters', {})
    pf_region_values = sorted(
        [{'label': fname, 'values': ','.join(fdef['REGION'])}
         for fname, fdef in _pf_filters.items() if 'REGION' in fdef],
        key=lambda x: x['label']
    )
    pf_os_values = sorted(
        [{'label': fname, 'values': ','.join(fdef['OSFAMILY'])}
         for fname, fdef in _pf_filters.items() if 'OSFAMILY' in fdef],
        key=lambda x: x['label']
    )
    _excluded = set(ExcludedServer.objects.values_list('server_name', flat=True))

    # Widget values are always populated by the JS API call on load — no server-side computation needed.
    widgets_data = []

    for widget in config['dashboard']['widgets']:
        widget_data = {
            'id': widget['id'],
            'type': widget['type'],
            'size': widget.get('size', 'small'),
            'category': widget.get('category', 'missing'),
            'title': widget['title'],
            'icon': widget.get('icon', ''),
            'link': widget.get('link', '#'),
            'info': widget.get('info', ''),
            'metric': widget.get('metric', ''),
            'physical_only': widget.get('physical_only', 'no') == 'yes',
        }
        
        if widget['type'] == 'gauge':
            widget_data['value'] = 0
            widget_data['display_value'] = '⏳'
            widget_data['servers_with_issues'] = '—'
            widget_data['servers_clean'] = '—'
            widget_data['total_servers'] = '—'
            widget_data['thresholds'] = widget.get('thresholds', {
                'critical': 80, 'warning': 95, 'good': 100
            })
            widget_data['colors'] = widget.get('colors', {
                'critical': '#dc3545', 'warning': '#ffc107', 'good': '#28a744'
            })
        widgets_data.append(widget_data)
    
    # Prepare historical trend data (default metric)
    historic_config = config['dashboard'].get('historic_section', {})
    
    if historic_config.get('enabled', False):
        default_metric = historic_config.get('default_metric', 'servers_with_issues')
        days = historic_config.get('days', 30)
        trend_data = get_trend_data(default_metric, days)
    else:
        historic_config = None
        trend_data = None

    recent_snapshots = list(AnalysisSnapshot.objects.order_by('-analysis_date')[:10])

    raw_diff = latest_snapshot.diff_summary or {}
    diff_new      = raw_diff.get('new', [])
    diff_resolved = raw_diff.get('resolved', [])
    diff_changed  = raw_diff.get('changed', {})
    SHOW_MAX = 20
    diff_display = {
        'is_first_run':    not raw_diff,
        'new':             diff_new[:SHOW_MAX],
        'new_total':       len(diff_new),
        'new_more':        max(0, len(diff_new) - SHOW_MAX),
        'resolved':        diff_resolved[:SHOW_MAX],
        'resolved_total':  len(diff_resolved),
        'resolved_more':   max(0, len(diff_resolved) - SHOW_MAX),
        'changed':         list(diff_changed.items())[:SHOW_MAX],
        'changed_total':   len(diff_changed),
        'changed_more':    max(0, len(diff_changed) - SHOW_MAX),
    }
    
    context = {
        'title': config['dashboard']['title'],
        'appname': app_name,
        'widgets': widgets_data,
        'gauge_categories': config['dashboard'].get('categories', []),
        'snapshot': latest_snapshot,
        'no_data': False,
        'has_exclusions': len(_excluded) > 0,
        'exclusions_count': len(_excluded),
        'historic_config': historic_config,
        'trend_data': trend_data,
        'recent_snapshots': recent_snapshots,
        'diff_display': diff_display,
        'permanent_filter_names': permanent_filter_names,
        'permanent_filter_selection': permanent_filter_selection,
        'permanent_filter_label': permanent_filter_label,
        'permanent_filter_description': permanent_filter_description,
        'saved_searches': saved_searches,
        'pf_region_values': pf_region_values,
        'pf_os_values': pf_os_values,        
    }

    return render(request, 'discrepancies/discrepancies_dashboard.html', context)


@login_required
def dashboard_filter_api(request):
    """
    AJAX endpoint — returns widget counts for a given permanent filter selection.
    GET ?pf=Windows  →  JSON with total_servers, total_physical, metrics{...}, filter_link_params
    If pf is empty or 'All Servers', returns data from the latest AnalysisSnapshot.
    Otherwise computes live counts from ServerDiscrepancy filtered by the selection.
    """
    FIELD_TO_METRIC = {
        'LIVE_STATUS':       'missing_live_status_count',
        'OSSHORTNAME':       'missing_osshortname_count',
        'OSFAMILY':          'missing_osfamily_count',
        'SNOW_SUPPORTGROUP': 'missing_snow_supportgroup_count',
        'MACHINE_TYPE':      'missing_machine_type_count',
        'MANUFACTURER':      'missing_manufacturer_count',
        'COUNTRY':           'missing_country_count',
        'APP_AUID_VALUE':    'missing_app_auid_value_count',
        'APP_NAME_VALUE':    'missing_app_name_value_count',
        'REGION':            'missing_region_count',
        'CITY':              'missing_city_count',
        'INFRAVERSION':      'missing_infraversion_count',
        'IPADDRESS':         'missing_ipaddress_count',
        'SNOW_STATUS':       'missing_snow_status_count',
        'IDRAC_NAME':        'missing_idrac_name_count',
        'IDRAC_IP':          'missing_idrac_ip_count',
    }

    filter_name = request.GET.get('pf', '').strip()
    json_data = get_field_labels()
    permanent_filters = json_data.get('permanentfilters', {})
    fields_info = json_data.get('fields', {})
    field_to_inputname = {fname: finfo.get('inputname', fname.lower())
                          for fname, finfo in fields_info.items()}
    inputname_to_field = {finfo.get('inputname', fname.lower()): fname
                          for fname, finfo in fields_info.items()}
    field_displayname  = {fname: finfo.get('displayname', fname)
                          for fname, finfo in fields_info.items()}
                          
    from inventory.models import Server as InventoryServer

    # Build filter Q objects (empty for "All Servers")
    #is_filtered = filter_name and filter_name in permanent_filters
    # Fields that are dashboard metrics themselves — meaningless as population filters
    DASHBOARD_METRIC_FIELDS = {'alive_status_inconsistent', 'dead_status_inconsistent', 'terminated_subscription_inconsistent', 'missing_fields'}

    # Resolve filter_def — handles both system permanent filters and ss: saved-search entries
    filter_def = {}
    ss_ui_params = {}    
    if filter_name and filter_name in permanent_filters:
        filter_def = permanent_filters[filter_name]
    elif filter_name and filter_name.startswith('ss:'):
        try:
            ss_id = int(filter_name[3:])
            ss = SavedSearch.objects.get(id=ss_id, user_profile__user=request.user)
            _UI_KEYS = {'visible_columns', 'sort', 'order', 'page_size'}            
            for inputname, value in ss.filters.items():
                field = inputname_to_field.get(inputname)
                if field and field not in DASHBOARD_METRIC_FIELDS:
                    filter_def[field] = (
                        [v.strip() for v in value.split(',') if v.strip()]
                        if isinstance(value, str) else value
                    )
                elif inputname in _UI_KEYS or inputname.startswith('cat_'):
                    ss_ui_params[inputname] = value
            ss_ui_params['ss_name'] = ss.name                                     
        except (ValueError, SavedSearch.DoesNotExist):
            pass
    elif filter_name and filter_name.startswith('multi:'):
        for part in filter_name[6:].split('|'):
            if ':' not in part:
                continue
            inputname, raw_values = part.split(':', 1)
            field = inputname_to_field.get(inputname)
            if field and field not in DASHBOARD_METRIC_FIELDS:
                values = [v.strip() for v in raw_values.split(',') if v.strip()]
                if values:
                    filter_def[field] = values

    is_filtered = bool(filter_def)
        
    disc_q = Q()
    inv_q = Q(INFRAVERSION__in=['IV1', 'IV2', 'IBM'])
    link_parts = []
    filter_parts = []   # human-readable description pieces
    if is_filtered:
        inv_field_names = {f.name for f in InventoryServer._meta.get_fields()}
        for field, values in filter_def.items():
            disc_q &= construct_query(field, values)
            if field in inv_field_names:
                inv_q &= construct_query(field, values)
            inputname = field_to_inputname.get(field, field.lower())
            link_parts.append(f'{inputname}={",".join(values)}')
            # Build readable label: strip @ prefix, use displayname
            clean_values = [v.lstrip('@') for v in values]
            label = field_displayname.get(field, field)
            filter_parts.append(f'{label} = {", ".join(clean_values)}')

    for key, value in ss_ui_params.items():
        v = ','.join(str(x) for x in value) if isinstance(value, list) else str(value)
        link_parts.append(f'{key}={quote_plus(v)}')

    excluded_names = set(ExcludedServer.objects.values_list('server_name', flat=True))

    disc_qs = ServerDiscrepancy.objects.filter(disc_q) if disc_q else ServerDiscrepancy.objects.all()
    if excluded_names:
        disc_qs = disc_qs.exclude(SERVER_ID__in=excluded_names)

    # ── Days-open filter ─────────────────────────────────────────────────
    days_open_str = request.GET.get('days_open', '').strip()
    days_open_int = int(days_open_str) if days_open_str.isdigit() and int(days_open_str) > 0 else 0
    if days_open_int > 0:
        cutoff = days_open_cutoff(days_open_int)
        active_ids = DiscrepancyTracking.objects.filter(
            oldest_first_seen__lte=cutoff
        ).values_list('SERVER_ID', flat=True)
        disc_qs = disc_qs.filter(SERVER_ID__in=active_ids)
        link_parts.append(f'days_open={days_open_int}')

    # ── Missing Data hero gauge ──────────────────────────────────────────
    base_eligible_q = Q(LIVE_STATUS='ALIVE', SNOW_STATUS='OPERATIONAL', INFRAVERSION__in=['IV1', 'IV2', 'IBM'])
    inv_eligible = InventoryServer.objects.filter(base_eligible_q & inv_q) if inv_q else InventoryServer.objects.filter(base_eligible_q)
    if excluded_names:
        inv_eligible = inv_eligible.exclude(SERVER_ID__in=excluded_names)
    total_eligible = inv_eligible.values('SERVER_ID').distinct().count()
    total_physical = inv_eligible.filter(MACHINE_TYPE='PHYSICAL').values('SERVER_ID').distinct().count()

    servers_with_missing = disc_qs.filter(missing_fields__gt='').count()
    servers_clean_missing = max(0, total_eligible - servers_with_missing)
    pct_missing = math.trunc((servers_clean_missing / total_eligible) * 10000) / 100 if total_eligible else 100

    # ── Operational Inconsistencies hero gauge ───────────────────────────
    # Population is total_eligible (active servers) + the inconsistencies themselves, NOT the
    # raw fleet count — same convention as AnalysisSnapshot.total_relevant_servers on the
    # History page, so correctly-decommissioned servers don't drown out the %.
    inc_count = disc_qs.filter(
        Q(alive_status_inconsistent='KO') | Q(dead_status_inconsistent='KO')
    ).count()
    total_all = total_eligible + inc_count
    servers_ok_inc = max(0, total_all - inc_count)
    pct_inc_ok = math.trunc((servers_ok_inc / total_all) * 10000) / 100 if total_all else 100

    # ── Small gauge metrics ───────────────────────────────────────────────
    metrics = {}
    for field, metric_name in FIELD_TO_METRIC.items():
        metrics[metric_name] = disc_qs.filter(missing_fields__icontains=field).count()
    metrics['alive_status_inconsistent_count'] = disc_qs.filter(alive_status_inconsistent='KO').count()
    metrics['dead_status_inconsistent_count']  = disc_qs.filter(dead_status_inconsistent='KO').count()
    metrics['terminated_subscription_inconsistent_count'] = disc_qs.filter(terminated_subscription_inconsistent='KO').count()

    # Metrics that are meaningless under the current filter (the filtered field can't be "missing")
    grayed_metrics = []
    if is_filtered:
        for field in filter_def:
            metric = FIELD_TO_METRIC.get(field)
            if metric:
                grayed_metrics.append(metric)

    return JsonResponse({
        # Missing Data gauge
        'total_eligible':        total_eligible,
        'total_physical':        total_physical,
        'servers_with_missing':  servers_with_missing,
        'servers_clean_missing': servers_clean_missing,
        'pct_missing_clean':     pct_missing,
        # Operational Inconsistencies gauge
        'total_all':             total_all,
        'inconsistency_count':   inc_count,
        'servers_ok_inc':        servers_ok_inc,
        'pct_inc_ok':            pct_inc_ok,
        # Small gauges
        'metrics':               metrics,
        'grayed_metrics':        grayed_metrics,
        'filter_link_params':    '&'.join(link_parts),
        'filter_description':    ' & '.join(filter_parts) if filter_parts else '',
    })


def _pamela_bucket_filter(qs, os_bucket, pamela_config):
    """
    Scope a DailyPamelaDBSummary/ServerDiscrepancyPamela queryset (both have a `techfamily`
    CharField) to one OS bucket, using the same breakdown_groups.json pamela.techfamily_buckets
    config as _pamela_bucket_for/_build_recap_table. A known bucket name (Windows/Linux/VMware)
    matches its configured raw techfamily values (case-insensitive). Anything else (typically
    "Other", but also any unrecognised bucket name) matches everything NOT covered by a known
    bucket — including blank/null techfamily — mirroring _pamela_bucket_for's fallback.
    """
    buckets = pamela_config.get('techfamily_buckets', {})
    if os_bucket in buckets:
        values = buckets[os_bucket]
        if not values:
            return qs.none()
        q = Q()
        for v in values:
            q |= Q(techfamily__iexact=v)
        return qs.filter(q)
    q = Q()
    for members in buckets.values():
        for v in members:
            q |= Q(techfamily__iexact=v)
    return qs.exclude(q) if q else qs


def _pamela_area_filter(qs, region):
    """
    Scope a DailyPamelaDBSummary/ServerDiscrepancyPamela queryset (both have an `area`
    CharField) to one region — understands a region_groups combo (breakdown_groups.json, same
    config as the classic History page's _region_groups) as an OR across its real member
    regions, not a literal (never-matching) area value. No-op for a blank region.
    """
    if not region:
        return qs
    members = _region_groups().get(region) or [region]
    q = Q()
    for r in members:
        q |= Q(area__iexact=r)
    return qs.filter(q)


def _pamela_os_buckets(pamela_config):
    return list(pamela_config.get('techfamily_buckets', {}).keys()) + [pamela_config.get('other_label', 'Other')]


def _pamela_widget_hidden(widget, os_bucket, region):
    """True if the widget's hide_when rules match the current OS/region scope."""
    rules = widget.get('hide_when', {})
    return os_bucket in rules.get('os', []) or region in rules.get('region', [])


def _pamela_os_bucket_to_techfamily_terms(bucket, pamela_config):
    """
    Translate an OS bucket (Windows/Linux/VMware/Other — a dashboard-only grouping computed
    live from techfamily, see _pamela_bucket_for) into construct_query terms for the Servers
    page's real "techfamily" field. There's no "os" field on that page (field_labels_pamela.json
    has none) — a link built with ?os=VMware is silently ignored there, so the dashboard must
    hand off in a vocabulary the Servers page actually understands.
    A known bucket becomes one "@value" exact-match term per its configured raw techfamily
    string (OR'd together by construct_query). The Other bucket (or any unrecognised bucket
    name) has no finite positive list of its own — it becomes "!value" exclusion terms for
    every value covered by a KNOWN bucket (AND'd together by construct_query), i.e. "none of
    these", matching _pamela_bucket_for's fallback semantics.
    """
    buckets = pamela_config.get('techfamily_buckets', {})
    if bucket in buckets:
        return [f'@{v}' for v in buckets[bucket]]
    all_known = [v for members in buckets.values() for v in members]
    # '!@' = exact exclusion: a plain '!' is a substring exclusion and would wrongly drop
    # e.g. "IV2 Linux Server" (an Other value) because it contains "Linux Server".
    return [f'!@{v}' for v in all_known]


def _pamela_os_bucket_techfamily_terms_map(pamela_config):
    # {bucket_name: [terms...]} for every bucket (incl. Other) — precomputed once so the
    # dashboard's client-side JS can do the same translation without a server round-trip.
    buckets = list(pamela_config.get('techfamily_buckets', {}).keys()) + [pamela_config.get('other_label', 'Other')]
    return {b: _pamela_os_bucket_to_techfamily_terms(b, pamela_config) for b in buckets}


def _pamela_tracker_map(server_ids):
    # {SERVER_ID: PamelaDiscrepancyTracking} for the given servers — mirrors how server_view
    # loads DiscrepancyTracking. Callers use compute_days_open(tracker, ...) directly, same as
    # the classic view (see utils.compute_days_open, model-agnostic — works on any object with
    # .active_issues/.oldest_first_seen, which PamelaDiscrepancyTracking mirrors exactly).
    if not server_ids:
        return {}
    return {t.SERVER_ID: t for t in PamelaDiscrepancyTracking.objects.filter(SERVER_ID__in=server_ids)}


def _pamela_active_filter_tools(filters):
    # Clean (no @/! prefix) tool codes a missing_tools filter is scoped to — used to make
    # days_open filtering/display context-sensitive (see compute_days_open's own filtered_fields
    # param): a server can have several tools missing since different dates, so "days_open" must
    # mean "since THIS tool went missing" when the view is scoped to one, not the server's oldest
    # issue overall which may belong to an unrelated tool. Negated terms (!AD) are excluded —
    # "not missing AD" has no meaningful "how long has that been true" reading.
    return {v[1:] if v.startswith('@') else v for v in filters.get('missing_tools', []) if v and not v.startswith('!')}


def _pamela_servers_matching_days_open(server_ids, tools, cutoff):
    # SERVER_IDs (subset of server_ids) whose days_open satisfies the cutoff. Scoped to `tools`
    # when given (a missing_tools filter is active) — matches only if one of THOSE tools' own
    # first_seen is old enough, not any tool on the server (same bug class as
    # _pamela_active_filter_tools' docstring: the dashboard's per-tool gauge counts had this
    # exact bug — a server counted for e.g. the AD gauge just because some OTHER tool on it had
    # been open long enough). Falls back to the server-wide oldest_first_seen ("any tool open
    # >= N days") when no specific tool is in scope.
    if not tools:
        return list(
            PamelaDiscrepancyTracking.objects.filter(
                SERVER_ID__in=server_ids, oldest_first_seen__lte=cutoff
            ).values_list('SERVER_ID', flat=True)
        )
    matching = []
    for tracker in PamelaDiscrepancyTracking.objects.filter(SERVER_ID__in=server_ids):
        for tool in tools:
            info = tracker.active_issues.get(tool)
            if info and parse_datetime(info['first_seen']) <= cutoff:
                matching.append(tracker.SERVER_ID)
                break
    return matching


def _pamela_tool_counts(server_qs, cutoff=None):
    """
    (servers_with_any_missing, tool_counts) for the dashboard gauges. Without a cutoff, this is
    a plain tally of server_qs's missing_fields. With one, each metric is checked against its
    OWN relevant date(s), not a single server-wide gate:
      - servers_with_any_missing: the server's oldest active issue (any tool) must be >= cutoff
        old — "at least one tool has been missing that long".
      - each tool's count: that SPECIFIC tool's own first_seen must be >= cutoff old — a server
        missing both AD (1 day) and LA (8 days) must count toward the LA gauge only, not AD's,
        even though the server itself clears an 8-day days_open filter (the bug this replaced:
        filtering server_qs by oldest_first_seen up front made every tool's count share the
        server's oldest tool's age).
    """
    rows = list(server_qs.values_list('SERVER_ID', 'missing_fields'))
    tool_counts = Counter()
    servers_with_any_missing = 0

    if cutoff is None:
        for _, missing_fields in rows:
            tools = [t for t in missing_fields.split(',') if t]
            if tools:
                servers_with_any_missing += 1
            tool_counts.update(tools)
        return servers_with_any_missing, tool_counts

    trackers = _pamela_tracker_map([sid for sid, _ in rows])
    for sid, missing_fields in rows:
        tools = [t for t in missing_fields.split(',') if t]
        tracker = trackers.get(sid)
        if not tools or not tracker:
            continue
        if tracker.oldest_first_seen and tracker.oldest_first_seen <= cutoff:
            servers_with_any_missing += 1
        for tool in tools:
            info = tracker.active_issues.get(tool)
            if info and parse_datetime(info['first_seen']) <= cutoff:
                tool_counts[tool] += 1

    return servers_with_any_missing, tool_counts


def _get_pamela_trend_data(metric='any_missing', days=30):
    # Mirrors get_trend_data() (AnalysisSnapshot-based) for the Pamela source: one point per
    # analyze_pamela_discrepancies run (PamelaAnalysisSnapshot), not per ServerDiscrepancyPamela
    # row — that table is current-state-only now (see PamelaAnalysisSnapshot's docstring), so
    # it has no history of its own to group by date. Raw server COUNT, not a percentage —
    # 'any_missing' = servers with at least one tool missing at that run, a tool code
    # (AD/ADDM/SA/LA/EPO/CA) = servers missing that specific tool.
    snapshots = PamelaAnalysisSnapshot.objects.order_by('analysis_date')
    if days is not None:
        cutoff = timezone.now() - datetime.timedelta(days=days)
        snapshots = snapshots.filter(analysis_date__gte=cutoff)

    labels, values = [], []
    for snap in snapshots:
        value = snap.servers_with_any_missing if metric == 'any_missing' else snap.tool_counts.get(metric, 0)
        labels.append(snap.analysis_date.strftime('%d %b'))
        values.append(value)
    return {'labels': labels, 'values': values}


@login_required
def pamela_trend_api_view(request):
    # AJAX endpoint for the Pamela dashboard's Quality Trend metric/period selectors — same
    # response shape as trend_api_view so it can reuse trend.js's initTrendChart/updateTrendChart
    # (updateTrendChart's fetch URL is made configurable via window.TREND_API_URL for this).
    if not has_perm(request.user, 'discrepancies.access'):
        return JsonResponse({'error': 'forbidden'}, status=403)
    metric = request.GET.get('metric', 'any_missing')
    days_param = request.GET.get('days', '30')
    days = None if days_param == 'all' else int(days_param)
    data = _get_pamela_trend_data(metric, days)
    return JsonResponse({'labels': data['labels'], 'values': data['values'], 'metric': metric})


# Temporary fudge factor added on top of the user-picked days_open threshold, for the Pamela
# dashboard's KPI gauges only (not the servers page's own days_open filter). Reported mismatch
# between the office and dev environments not yet root-caused (likely a timezone/clock skew
# between the app server and wherever "today" gets evaluated) — bumping this is a pragmatic
# workaround so the KPI tiles and their click-through server list agree, since the exact N
# doesn't matter to the business, only that both sides match. Remove once the real cause is
# found. Applied to the widget "days_open=" link too, so the servers page filters on the same
# effective value the KPI was computed with.
PAMELA_DAYS_OPEN_KPI_OFFSET = 1


@login_required
def pamela_dashboard_filter_api(request):
    """
    AJAX endpoint backing the Pamela dashboard's pf-bar (Region/OS dropdowns + Days Open
    widget) — mirrors dashboard_filter_api, scoped to the 7 Pamela gauges instead of the
    classic dashboard's hero+small gauge set. Same asymmetry as dashboard_filter_api's own
    days_open handling: days_open filters the server-level numerator (servers_with_any_missing/
    tool_counts) but NOT the population denominator (DailyPamelaDBSummary is pre-aggregated,
    not server-level, so individual servers can't be subtracted from it).
    """
    if not has_perm(request.user, 'discrepancies.access'):
        return JsonResponse({'error': 'forbidden'}, status=403)

    latest_date = DailyPamelaDBSummary.objects.aggregate(models.Max('snapshot_date'))['snapshot_date__max']
    if latest_date is None:
        return JsonResponse({'population': 0, 'servers_with_any_missing': 0, 'tool_counts': {}})

    pamela_config = _pamela_config()
    os_bucket = request.GET.get('os', '').strip()
    region = request.GET.get('region', '').strip()
    days_open_param = request.GET.get('days_open', '').strip()

    pop_qs = DailyPamelaDBSummary.objects.filter(snapshot_date=latest_date, report_type__iexact='allserver')
    # ServerDiscrepancyPamela is current-state (no date dimension of its own, see its
    # docstring) — only the population side stays scoped to DailyPamelaDBSummary's own date.
    server_qs = ServerDiscrepancyPamela.objects.all()
    pop_qs = _pamela_area_filter(pop_qs, region)
    server_qs = _pamela_area_filter(server_qs, region)
    if os_bucket:
        pop_qs = _pamela_bucket_filter(pop_qs, os_bucket, pamela_config)
        server_qs = _pamela_bucket_filter(server_qs, os_bucket, pamela_config)

    population = pop_qs.aggregate(total=models.Sum('total_count'))['total'] or 0

    cutoff = None
    if days_open_param.isdigit() and int(days_open_param) > 0:
        cutoff = days_open_cutoff(int(days_open_param) + PAMELA_DAYS_OPEN_KPI_OFFSET)
    servers_with_any_missing, tool_counts = _pamela_tool_counts(server_qs, cutoff)

    return JsonResponse({
        'population': population,
        'servers_with_any_missing': servers_with_any_missing,
        'tool_counts': dict(tool_counts),
    })


@login_required
def pamela_dashboard_view(request):
    """
    PAMELA tool-coverage dashboard — same gauge widget system as the main dashboard
    (discrepancies_dashboard_base.html + gauges.js), scoped to a single source
    (ServerDiscrepancyPamela / DailyPamelaDBSummary): the 6 missing-tool gauges + one
    "any tool missing" hero, OS/Region scoping (?os=/?region=, page-reload like the History
    page's region filter rather than a live AJAX permanent-filter switcher), and a Quality
    Trend chart. No alive/dead inconsistencies, no exclusions UI (ExcludedServer management
    stays on the main Discrepancies dashboard — see pamela_server_view for why the exclusion
    list can only be applied to Issues counts here, not to Total).
    """
    if not has_perm(request.user, 'discrepancies.access'):
        return render(request, 'accessrights/denied.html', status=403)

    config_path = os.path.join(os.path.dirname(__file__), 'pamela_dashboard.json')
    with open(config_path, 'r') as f:
        config = json.load(f)

    # "No data" means "nothing imported yet", not "zero issues right now" — a ServerDiscrepancyPamela
    # empty table is the best-case outcome (100% coverage) and must still render normally, so the
    # gate is DailyPamelaDBSummary's own presence (the population side), not ServerDiscrepancyPamela's.
    latest_date = DailyPamelaDBSummary.objects.aggregate(models.Max('snapshot_date'))['snapshot_date__max']
    if latest_date is None:
        context = {
            'title': config['dashboard']['title'],
            'appname': app_name,
            'no_data': True,
        }
        return render(request, 'discrepancies/pamela_dashboard.html', context)

    pamela_config = _pamela_config()
    os_bucket = request.GET.get('os', '').strip()
    region = request.GET.get('region', '').strip()
    # Absent from the URL -> config default; explicit days_open=0 -> no threshold.
    days_open_param = request.GET.get('days_open', str(config['dashboard'].get('default_days_open', ''))).strip()
    if days_open_param == '0':
        days_open_param = ''

    pop_qs = DailyPamelaDBSummary.objects.filter(snapshot_date=latest_date, report_type__iexact='allserver')
    # ServerDiscrepancyPamela is current-state (no date dimension of its own, see its
    # docstring) — only the population side stays scoped to DailyPamelaDBSummary's own date.
    server_qs = ServerDiscrepancyPamela.objects.all()
    pop_qs = _pamela_area_filter(pop_qs, region)
    server_qs = _pamela_area_filter(server_qs, region)
    if os_bucket:
        pop_qs = _pamela_bucket_filter(pop_qs, os_bucket, pamela_config)
        server_qs = _pamela_bucket_filter(server_qs, os_bucket, pamela_config)

    population = pop_qs.aggregate(total=models.Sum('total_count'))['total'] or 0

    # Same asymmetry as pamela_dashboard_filter_api: filters the server-level numerator, not
    # the pre-aggregated population denominator (see that view's docstring). Tool-scoped per
    # gauge, not a single server-wide gate — see _pamela_tool_counts.
    cutoff = None
    days_open_effective = days_open_param
    if days_open_param.isdigit() and int(days_open_param) > 0:
        days_open_effective = str(int(days_open_param) + PAMELA_DAYS_OPEN_KPI_OFFSET)
        cutoff = days_open_cutoff(int(days_open_effective))
    servers_with_any_missing, tool_counts = _pamela_tool_counts(server_qs, cutoff)

    region_groups = _region_groups()

    widgets_data = []
    for widget in config['dashboard']['widgets']:
        widget_data = {
            'id': widget['id'],
            'type': widget['type'],
            'size': widget.get('size', 'small'),
            'title': widget['title'],
            'icon': widget.get('icon', ''),
            'link': widget.get('link', '#'),
            'info': widget.get('info', ''),
            'tool': widget.get('tool', ''),
            # Still rendered when hidden so the JS can bring it back on a filter change
            # (or via the "Show hidden" toggle).
            'hidden': _pamela_widget_hidden(widget, os_bucket, region),
            'hide_when_json': json.dumps(widget.get('hide_when', {})),
        }
        if os_bucket or region or days_open_param:
            sep = '&' if '?' in widget_data['link'] else '?'
            scope_parts = []
            if os_bucket:
                # Not "os=" — the Servers page has no such field, only the real "techfamily"
                # one (see _pamela_os_bucket_to_techfamily_terms).
                techfamily_terms = _pamela_os_bucket_to_techfamily_terms(os_bucket, pamela_config)
                if techfamily_terms:
                    scope_parts.append('techfamily=' + quote_plus(','.join(techfamily_terms)))
            if region:
                # The Servers page has no concept of a region_groups combo name — it only
                # understands its own "area" field's real values, OR'd together via a
                # comma-separated list (construct_query) — so a combo gets expanded to its real
                # member regions here instead of being passed through literally (which would
                # never match any server's area).
                region_for_link = ','.join(region_groups[region]) if region in region_groups else region
                scope_parts.append('region=' + quote_plus(region_for_link))
            if days_open_param:
                # Effective (offset) value, not the raw one the user picked — so the servers
                # page filters on the same threshold the KPI tile was actually computed with.
                scope_parts.append('days_open=' + quote_plus(days_open_effective))
            widget_data['link'] += sep + '&'.join(scope_parts)
        if widget['type'] == 'gauge':
            issues = servers_with_any_missing if widget['id'] == 'missing_any' else tool_counts.get(widget.get('tool', ''), 0)
            clean = max(0, population - issues)
            pct_clean = safe_percentage_clean(clean, population)
            widget_data.update({
                'value': pct_clean,
                'display_value': f'{pct_clean}%',
                'servers_with_issues': issues,
                'servers_clean': clean,
                'total_servers': population,
                'thresholds': widget.get('thresholds', {'critical': 90, 'warning': 97, 'good': 100}),
                'colors': widget.get('colors', {'critical': '#dc3545', 'warning': '#ffc107', 'good': '#28a744'}),
            })
        widgets_data.append(widget_data)

    historic_config = config['dashboard'].get('historic_section')
    trend_metric_config = None
    trend_data = None
    if historic_config and historic_config.get('enabled'):
        default_metric = historic_config.get('default_metric', 'any_missing')
        metrics = historic_config.get('metrics', [])
        trend_metric_config = next((m for m in metrics if m.get('metric') == default_metric), metrics[0] if metrics else None)
        trend_data = _get_pamela_trend_data(default_metric, historic_config.get('days', 30))

    # .order_by('area') is required, not cosmetic: DailyPamelaDBSummary.Meta.ordering defaults
    # to ['-snapshot_date', 'report_type'], and .distinct() on a values_list() that excludes an
    # ordering field still folds that field into the DISTINCT comparison — so without resetting
    # the order here, each area comes back once per report_type sharing that date (AMER/APAC/...
    # each repeated ~6-7 times) instead of deduplicated.
    all_regions = sorted(
        DailyPamelaDBSummary.objects.filter(snapshot_date=latest_date).exclude(area='')
        .values_list('area', flat=True).distinct().order_by('area')
    )
    all_regions += list(region_groups.keys())

    context = {
        'title': config['dashboard']['title'],
        'appname': app_name,
        'widgets': widgets_data,
        # Fixed card width basis, so hiding gauges doesn't stretch the remaining ones.
        'small_widget_count': sum(1 for w in widgets_data if w['size'] == 'small'),
        'no_data': False,
        'latest_date': latest_date,
        'population': population,
        'historic_config': historic_config,
        'trend_data': trend_data,
        'trend_metric_config': trend_metric_config,
        'os_bucket': os_bucket,
        'region': region,
        'days_open': days_open_param,
        'pamela_days_open_kpi_offset': PAMELA_DAYS_OPEN_KPI_OFFSET,
        'all_os_buckets': _pamela_os_buckets(pamela_config),
        'all_regions': all_regions,
        'os_bucket_techfamily_terms_json': json.dumps(_pamela_os_bucket_techfamily_terms_map(pamela_config)),
        'region_groups_json': json.dumps(region_groups),
    }
    return render(request, 'discrepancies/pamela_dashboard.html', context)


@login_required
def pamela_dashboard_export_excel(request):
    # Export the Pamela dashboard's gauge data as Excel — one row per gauge — mirrors
    # dashboard_export_excel's Excel-building/styling, with Pamela's much simpler scoping
    # (os_bucket/region/days_open query params only, no permanent filters/saved searches).
    import io
    import datetime as dt
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

    config_path = os.path.join(os.path.dirname(__file__), 'pamela_dashboard.json')
    with open(config_path, 'r') as f:
        config = json.load(f)

    latest_date = DailyPamelaDBSummary.objects.aggregate(models.Max('snapshot_date'))['snapshot_date__max']
    pamela_config = _pamela_config()
    os_bucket = request.GET.get('os', '').strip()
    region = request.GET.get('region', '').strip()
    days_open_param = request.GET.get('days_open', '').strip()

    pop_qs = (
        DailyPamelaDBSummary.objects.filter(snapshot_date=latest_date, report_type__iexact='allserver')
        if latest_date else DailyPamelaDBSummary.objects.none()
    )
    server_qs = ServerDiscrepancyPamela.objects.all()
    pop_qs = _pamela_area_filter(pop_qs, region)
    server_qs = _pamela_area_filter(server_qs, region)
    if os_bucket:
        pop_qs = _pamela_bucket_filter(pop_qs, os_bucket, pamela_config)
        server_qs = _pamela_bucket_filter(server_qs, os_bucket, pamela_config)
    cutoff = None
    if days_open_param.isdigit() and int(days_open_param) > 0:
        cutoff = days_open_cutoff(int(days_open_param) + PAMELA_DAYS_OPEN_KPI_OFFSET)

    population = pop_qs.aggregate(total=models.Sum('total_count'))['total'] or 0

    servers_with_any_missing, tool_counts = _pamela_tool_counts(server_qs, cutoff)

    rows = []
    for widget in config['dashboard']['widgets']:
        if _pamela_widget_hidden(widget, os_bucket, region):
            continue
        title = widget['title'].replace('\n', ' ')
        issues = servers_with_any_missing if widget['id'] == 'missing_any' else tool_counts.get(widget.get('tool', ''), 0)
        ok = max(0, population - issues)
        pct = safe_percentage_clean(ok, population)
        rows.append((widget['size'], title, pct, ok, issues, population))

    # ── Build workbook — same styling as dashboard_export_excel ──────────────
    wb = Workbook()
    ws = wb.active
    ws.title = "Dashboard"
    ws.freeze_panes = 'A3'

    filter_bits = []
    if region:
        filter_bits.append(region)
    if os_bucket:
        filter_bits.append(os_bucket)
    if days_open_param:
        filter_bits.append(f'Days Open >= {days_open_param}')
    filter_label = ' + '.join(filter_bits) if filter_bits else 'All Servers'

    ws.merge_cells('A1:E1')
    title_cell = ws['A1']
    title_cell.value = f"PAMELA Tool Coverage Dashboard — {filter_label}  |  {dt.datetime.now().strftime('%Y-%m-%d %H:%M')}"
    title_cell.font = Font(bold=True, size=11, color='FFFFFF')
    title_cell.fill = PatternFill(start_color='A0826D', end_color='A0826D', fill_type='solid')
    title_cell.alignment = Alignment(horizontal='left', vertical='center', indent=1)
    ws.row_dimensions[1].height = 22

    headers = ['Title', '% OK', 'OK', 'Issues', 'Total']
    ws.append(headers)
    hdr_fill = PatternFill(start_color='D6C4BB', end_color='D6C4BB', fill_type='solid')
    for cell in ws[2]:
        cell.font = Font(bold=True, size=10)
        cell.fill = hdr_fill
        cell.alignment = Alignment(horizontal='center', vertical='center')
    ws['A2'].alignment = Alignment(horizontal='left', vertical='center')
    ws.row_dimensions[2].height = 18

    fill_good     = PatternFill(start_color='D4EDDA', end_color='D4EDDA', fill_type='solid')
    fill_warning  = PatternFill(start_color='FFF3CD', end_color='FFF3CD', fill_type='solid')
    fill_critical = PatternFill(start_color='F8D7DA', end_color='F8D7DA', fill_type='solid')
    fill_large    = PatternFill(start_color='EDE5DF', end_color='EDE5DF', fill_type='solid')

    thin = Side(style='thin', color='D0C0B0')

    prev_size = None
    for size, title, pct, ok, issues, total in rows:
        if prev_size == 'large' and size == 'small':
            ws.append([''])
            ws.row_dimensions[ws.max_row].height = 8

        ws.append([title, pct / 100, ok, issues, total])
        row = ws[ws.max_row]

        if size == 'large':
            bg = fill_large
        elif pct == 100:
            bg = fill_good
        elif pct >= 95:
            bg = fill_warning
        else:
            bg = fill_critical

        for cell in row:
            cell.fill = bg
            cell.alignment = Alignment(vertical='center')
            cell.border = Border(bottom=thin)

        font_size = 11 if size == 'large' else 10
        for cell in row:
            cell.font = Font(bold=(size == 'large'), size=font_size)

        row[1].number_format = '0.00%'
        row[1].alignment = Alignment(horizontal='center', vertical='center')
        for i in (2, 3, 4):
            row[i].alignment = Alignment(horizontal='right', vertical='center')

        ws.row_dimensions[ws.max_row].height = 18 if size == 'large' else 16
        prev_size = size

    for col, width in zip('ABCDE', [36, 10, 10, 10, 10]):
        ws.column_dimensions[col].width = width

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    slug = filter_label.lower().replace(' ', '_').replace('>=', 'gte')
    filename = f"pamela_dashboard_{slug}_{dt.datetime.now().strftime('%Y%m%d')}.xlsx"
    response = HttpResponse(
        output.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


_field_labels_pamela_cache = None
_field_labels_pamela_file_mtime = 0

PAMELA_SAVED_SEARCH_VIEW = 'discrepancies_pamela'


def get_field_labels_pamela():
    # field_labels_pamela.json equivalent of get_field_labels() — separate cache vars/file so
    # the two never collide (a shared cache dict keyed only by field name would otherwise mix
    # Discrepancies' and Pamela's listbox values for any same-named field).
    global _field_labels_pamela_cache, _field_labels_pamela_file_mtime

    json_path = os.path.join(os.path.dirname(__file__), 'field_labels_pamela.json')

    try:
        current_file_mtime = os.path.getmtime(json_path)
    except OSError:
        return _field_labels_pamela_cache

    if _field_labels_pamela_cache is not None and current_file_mtime == _field_labels_pamela_file_mtime:
        return _field_labels_pamela_cache

    with _cache_lock:
        try:
            current_file_mtime = os.path.getmtime(json_path)
        except OSError:
            return _field_labels_pamela_cache

        if _field_labels_pamela_cache is not None and current_file_mtime == _field_labels_pamela_file_mtime:
            return _field_labels_pamela_cache

        try:
            with open(json_path, 'r', encoding="utf-8") as f:
                _field_labels_pamela_cache = json.load(f)
            _field_labels_pamela_file_mtime = current_file_mtime
        except (OSError, json.JSONDecodeError):
            return _field_labels_pamela_cache

    return _field_labels_pamela_cache


def _pamela_base_qs():
    # missing_fields exposed as "missing_tools" via a plain column alias: table-flat.html
    # hardcodes an "if field.name == 'missing_fields': render nothing" branch (harmless for
    # ServerDiscrepancy, where that field is redundant with per-cell highlighting) that would
    # otherwise hide the one column this view exists to show. Filtering/sorting on
    # missing_tools hits the same real missing_fields column underneath.
    return ServerDiscrepancyPamela.objects.annotate(missing_tools=F('missing_fields'))


def _pamela_missing_tools_query(values):
    """
    Build a Q object matching the missing_tools (missing_fields) CSV field by whole
    comma-separated token instead of construct_query()'s plain substring icontains — "AD" is a
    substring of "ADDM", so a row missing only ADDM would otherwise also match a filter/link for
    AD (and "@AD" doesn't help either: iexact only matches a row whose ENTIRE missing_fields
    value is exactly "AD", missing every row where AD is one of several missing tools).
    Same @/! prefix vocabulary as construct_query for consistency; a bare term matches by token
    too (there's no icontains fallback here to be strict about, unlike construct_query's generic
    single-value fields), so dashboard links built with a plain ?missing_tools=AD work correctly
    without needing the @ prefix.
    """
    query = Q()
    for term in values:
        negate = term.startswith('!')
        if negate or term.startswith('@'):
            term = term[1:]
        if not term:
            continue
        token_q = (
            Q(missing_tools__iexact=term)
            | Q(missing_tools__istartswith=term + ',')
            | Q(missing_tools__iendswith=',' + term)
            | Q(missing_tools__icontains=',' + term + ',')
        )
        query = (query & ~token_q) if negate else (query | token_q)
    return query


@login_required
def pamela_server_view(request):
    """
    Servers Pamela — clone of server_view/servers.html (filter sidebar, listboxes, saved
    searches, annotations, exports, drag/resize columns — servers.js/filter.js/
    annotation-manager.js are reused completely unmodified, they don't hardcode the
    Discrepancies model or URLs) pointed at ServerDiscrepancyPamela + field_labels_pamela.json
    instead of ServerDiscrepancy + field_labels.json. Real adaptations, not just find/replace:
      - listbox cache keys prefixed listbox_pamela_ (server_view's are listbox_disc_) so the
        two views' per-field distinct-value caches never collide on a shared field name.
      - missing_fields exposed as "missing_tools" — see _pamela_base_qs().
      - days_open/tracker tooltip data comes from PamelaDiscrepancyTracking (maintained by
        analyze_pamela_discrepancies) via compute_days_open — same as server_view/DiscrepancyTracking.
      - saved searches use view='discrepancies_pamela' (not app_name) so they don't mix with
        the normal Discrepancies view's saved searches.
      - no ExcludedServer filtering, no alive/dead any_inconsistency handling — exclusions are
        explicitly out of scope for now, and Pamela has no alive/dead concept.
    """
    if not has_perm(request.user, 'discrepancies.access'):
        return render(request, 'accessrights/denied.html', status=403)

    localhostname = socket.gethostname()

    try:
        profile = UserProfile.objects.get(user=request.user)
    except UserProfile.DoesNotExist:
        profile = UserProfile.objects.create(user=request.user)

    json_data = get_field_labels_pamela()

    filters = {}
    for field_key, field_info in json_data['fields'].items():
        input_name = field_info.get('inputname')
        if input_name:
            filter_value = request.GET.get(input_name, '').split(',')
            filters[field_key] = [v for v in filter_value if v]

    all_servers = _pamela_base_qs()

    # Tool codes actively filtered — used for context-sensitive days_open (filtering AND
    # display): e.g. filtering missing_tools=AD shows/counts "since AD went missing" instead of
    # the server's oldest active issue across all tools, same idea as server_view's
    # active_filter_fields.
    active_filter_tools = _pamela_active_filter_tools(filters)

    combined_filter_query = Q()
    for key, values in filters.items():
        if not values:
            continue
        if key in ('ANNOTATION', 'days_open'):
            continue
        query = _pamela_missing_tools_query(values) if key == 'missing_tools' else construct_query(key, values)
        combined_filter_query &= query

    if combined_filter_query:
        all_servers = all_servers.filter(combined_filter_query)

    annotation_terms = [v for v in filters.get('ANNOTATION', []) if v]
    if annotation_terms:
        matching_ids = DiscrepancyAnnotation.objects.filter(
            construct_query('comment', annotation_terms)
        ).values_list('SERVER_ID', flat=True)
        all_servers = all_servers.filter(SERVER_ID__in=matching_ids)

    # days_open filter — same GET param name as server_view (request.GET['days_open'], not the
    # 'daysopen' inputname — that mismatch already exists in the original, cloned as-is).
    days_open_param = request.GET.get('days_open', '').strip()
    if days_open_param.isdigit() and int(days_open_param) > 0:
        cutoff = days_open_cutoff(int(days_open_param))
        matching_ids = _pamela_servers_matching_days_open(
            all_servers.values_list('SERVER_ID', flat=True), active_filter_tools, cutoff
        )
        all_servers = all_servers.filter(SERVER_ID__in=matching_ids)

    sort_field = request.GET.get('sort', 'SERVER_ID')
    sort_order = request.GET.get('order', 'asc')

    if sort_field == 'days_open':
        oldest = PamelaDiscrepancyTracking.objects.filter(
            SERVER_ID=OuterRef('SERVER_ID')
        ).values('oldest_first_seen')[:1]
        all_servers = all_servers.annotate(oldest_issue=Subquery(oldest))
        # Invert: asc days_open = fewest days first = newest oldest_first_seen first
        order_expr = F('oldest_issue').desc(nulls_last=True) if sort_order == 'asc' else F('oldest_issue').asc(nulls_last=True)
        filtered_servers = all_servers.order_by(order_expr)
    elif sort_field == 'ANNOTATION':
        filtered_servers = all_servers.order_by(F('SERVER_ID').asc(nulls_last=True))
    else:
        valid_sort_fields = {f_key for f_key in json_data.get('fields', {}).keys() if f_key not in ('days_open', 'ANNOTATION')}
        if sort_field not in valid_sort_fields:
            sort_field = 'SERVER_ID'
        order_expr = F(sort_field).asc(nulls_last=True) if sort_order == 'asc' else F(sort_field).desc(nulls_last=True)
        filtered_servers = all_servers.order_by(order_expr)

    page_size = int(request.GET.get('page_size', 50))

    json_data_categories = json_data.get("categories", {})
    json_data_fields = json_data.get("fields", {})
    validation_errors = json_data.get('validation_errors', {})

    finalfields = [(field, info) for field, info in json_data_fields.items()]

    table_fields = []
    cacheset = False
    for key, val in finalfields:
        listbox_value = val.get("listbox", '')
        listempty_value = val.get("listempty", '')
        if key == 'missing_tools':
            # PAMELA_TOOL_CHOICES, not a .distinct() over the CSV field — the latter would
            # return whole combos ("AD,LA") as single options instead of individual tools.
            listbox_evaluated = list(PAMELA_TOOL_CHOICES)
        elif listbox_value:
            cache_key = f"listbox_pamela_{key}"
            listbox_evaluated = cache.get(cache_key)
            if listbox_evaluated is None:
                if listempty_value == "True":
                    listbox_evaluated = ['MISSING']
                else:
                    listbox_evaluated = _pamela_base_qs().values_list(key, flat=True).distinct().order_by(key)

                if listbox_evaluated:
                    listbox_evaluated = list(listbox_evaluated)
                    if any(x is None or (isinstance(x, str) and x.upper() == "EMPTY") for x in listbox_evaluated):
                        has_na = any(isinstance(x, str) and x.upper() == "EMPTY" for x in listbox_evaluated)
                        listbox_evaluated = [
                            x for x in listbox_evaluated if x is not None and x != "" and x.upper() != "EMPTY"
                        ]
                        listbox_evaluated.sort()
                        if has_na:
                            listbox_evaluated.append("EMPTY")

                cache.set(cache_key, listbox_evaluated, timeout=3600)
                cacheset = True
        else:
            listbox_evaluated = ''

        table_fields.append({
            "name": key,
            "displayname": val.get("displayname", key),
            "inputname": val.get("inputname", key),
            "listbox": listbox_evaluated,
            "listboxmsg": val.get("listboxmsg", 'Select an option'),
            "listid": val.get("listid", 'missingid'),
            "selectionsection": val.get("selectionsection", 'cat0'),
        })

    grouped = defaultdict(list)
    for key, value in json_data_fields.items():
        if isinstance(value, dict):
            section = value.get('selectionsection', '').strip()
            displayname = value.get('displayname', '').strip()
            ischecked = bool(value.get('ischecked') == "True")
            ischeckeddisabled = bool(value.get('ischeckeddisabled') == "True")
            if not displayname:
                displayname = key
            if section in json_data_categories:
                grouped[section].append({
                    'key': key,
                    'displayname': displayname,
                    'ischecked': ischecked,
                    'ischeckeddisabled': ischeckeddisabled
                })

    category_fields = [
        {'category': cat, 'title': json_data_categories[cat], 'fields': grouped[cat]}
        for cat in json_data_categories
        if cat in grouped and cat != 'cat0'
    ]

    last_status = PamelaImportStatus.objects.order_by('-date_import').first()

    display_servers = []
    model_fields = []
    for field_name, field_info in json_data['fields'].items():
        model_fields.append({
            'name': field_name,
            'verbose_name': field_info.get('displayname', field_name.replace('_', ' ').title()),
            'is_hostname': field_name == 'SERVER_ID'
        })

    paginator = Paginator(filtered_servers, page_size)
    page_obj_raw = paginator.get_page(request.GET.get('page'))
    current_page_servers = list(page_obj_raw)

    for server in current_page_servers:
        display_servers.append({'hostname': server.SERVER_ID, 'primary_server': server})

    hostnames_in_page = [s['hostname'] for s in display_servers]
    if hostnames_in_page:
        tracker_dict = _pamela_tracker_map(hostnames_in_page)

        for server_group in display_servers:
            tracker = tracker_dict.get(server_group['hostname'])
            server_group['tracker_json'] = json.dumps(tracker.active_issues) if tracker else '{}'
            server_group['primary_server'].days_open = compute_days_open(tracker, active_filter_tools)
            server_group['tool_days_open'] = compute_tool_days_open(tracker)
            # Days Open badges: all the server's missing tools by default, narrowed to just the
            # filtered-for one(s) when missing_tools is active — same context-sensitive idea as
            # compute_days_open's filtered_fields, applied to which badges get shown.
            server_tools = [t for t in getattr(server_group['primary_server'], 'missing_tools', '').split(',') if t]
            server_group['days_open_tools'] = (
                [t for t in server_tools if t in active_filter_tools] if active_filter_tools else server_tools
            )

    annotations = DiscrepancyAnnotation.objects.filter(SERVER_ID__in=hostnames_in_page)
    annotations_dict = {ann.SERVER_ID: ann for ann in annotations}
    for server_group in display_servers:
        server_group['annotation'] = annotations_dict.get(server_group['hostname'])

    page_obj = create_page_wrapper(display_servers, page_obj_raw)
    total_servers_stat = paginator.count

    saved_searches = SavedSearch.objects.filter(
        user_profile__user=request.user, view=PAMELA_SAVED_SEARCH_VIEW
    ).order_by('name')

    context = {
        'page_obj': page_obj,
        'table_fields': table_fields,
        'category_fields': category_fields,
        'appname': app_name,
        'page_size': page_size,
        'current_filters': filters,
        'json_data': json.dumps(json_data),
        'last_status': last_status,
        'loggedonuser': request.user,
        'model_fields': model_fields,
        'total_servers': total_servers_stat,
        'cacheset': cacheset,
        'sort_field': sort_field,
        'sort_order': sort_order,
        'localhostname': localhostname,
        'validation_errors': validation_errors,
        'saved_searches': saved_searches,
        'pamela_tool_labels': PAMELA_TOOL_LABELS,
    }

    return render(request, f'{app_name}/pamela_servers.html', context)


def _get_filtered_pamela_servers_for_export(requestfilters):
    # Build a filtered ServerDiscrepancyPamela queryset from URL params dict (inputname →
    # value) — mirrors _get_filtered_servers_for_export.
    json_data = get_field_labels_pamela()
    all_servers = _pamela_base_qs()
    combined_filter_query = Q()

    for field_key, field_info in json_data['fields'].items():
        if field_key in ('days_open', 'ANNOTATION'):
            continue
        input_name = field_info.get('inputname')
        if not input_name:
            continue
        raw = requestfilters.get(input_name, '')
        values = [v for v in (raw.split(',') if isinstance(raw, str) else raw) if v]
        if values:
            if field_key == 'missing_tools':
                combined_filter_query &= _pamela_missing_tools_query(values)
            else:
                combined_filter_query &= construct_query(field_key, values)

    if combined_filter_query:
        all_servers = all_servers.filter(combined_filter_query)

    days_open_raw = requestfilters.get('days_open', '').strip()
    if days_open_raw.isdigit() and int(days_open_raw) > 0:
        cutoff = days_open_cutoff(int(days_open_raw))
        matching_ids = PamelaDiscrepancyTracking.objects.filter(
            oldest_first_seen__lte=cutoff
        ).values_list('SERVER_ID', flat=True)
        all_servers = all_servers.filter(SERVER_ID__in=matching_ids)

    sort_field = requestfilters.get('sort', 'SERVER_ID')
    sort_order = requestfilters.get('order', 'asc')

    if sort_field == 'days_open':
        oldest = PamelaDiscrepancyTracking.objects.filter(
            SERVER_ID=OuterRef('SERVER_ID')
        ).values('oldest_first_seen')[:1]
        all_servers = all_servers.annotate(oldest_issue=Subquery(oldest))
        order_expr = F('oldest_issue').desc(nulls_last=True) if sort_order == 'asc' else F('oldest_issue').asc(nulls_last=True)
    elif sort_field == 'ANNOTATION':
        order_expr = F('SERVER_ID').asc(nulls_last=True)
    else:
        valid_sort_fields = {k for k in json_data.get('fields', {}) if k not in ('days_open', 'ANNOTATION')}
        if sort_field not in valid_sort_fields:
            sort_field = 'SERVER_ID'
        order_expr = F(sort_field).asc(nulls_last=True) if sort_order == 'asc' else F(sort_field).desc(nulls_last=True)

    return all_servers.order_by(order_expr)


# Handles the export of Pamela server data to a specified file format (CSV or XLSX) — mirrors
# export_to_file, reusing the same generate_csv/generate_excel (already model-agnostic) and the
# same export_status/download_export endpoints (job-file serving, no model coupling either).
@login_required
def pamela_export_to_file(request, filetype):
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not authorized'}, status=405)

    filetype = filetype.lower()
    if filetype not in ['xlsx', 'csv']:
        return JsonResponse({'error': 'Invalid format type'}, status=400)

    data = json.loads(request.body)
    requestfilters = data.get('filters', {})
    columns = data.get('columns', [])

    servers = _get_filtered_pamela_servers_for_export(requestfilters)

    hostname_list = [s.SERVER_ID for s in servers] if isinstance(servers, list) else list(servers.values_list('SERVER_ID', flat=True))

    annotations_dict = {}
    if hostname_list:
        annotations = DiscrepancyAnnotation.objects.filter(SERVER_ID__in=hostname_list)
        annotations_dict = {ann.SERVER_ID: ann for ann in annotations}

    # Days open via compute_days_open (handles oldest_first_seen + fallback) — mirrors
    # export_to_file's own days_open_dict building against DiscrepancyTracking.
    days_open_dict = {}
    if hostname_list:
        for t in PamelaDiscrepancyTracking.objects.filter(SERVER_ID__in=hostname_list):
            val = compute_days_open(t)
            if val != '':
                days_open_dict[t.SERVER_ID] = val

    os.makedirs(EXPORT_DIR, exist_ok=True)
    job_id = str(uuid.uuid4())
    filepath = os.path.join(EXPORT_DIR, f"{job_id}.{filetype}")

    def background_export():
        try:
            if filetype == 'xlsx':
                generate_excel(filepath, servers, annotations_dict, days_open_dict, columns)
            else:
                generate_csv(filepath, servers, annotations_dict, days_open_dict, columns)
        except Exception as e:
            print(f"Error during Pamela export: {e}")

    threading.Thread(target=background_export).start()
    return JsonResponse({'job_id': job_id})


@login_required
def pamela_save_search(request):
    # Mirrors save_search, but view=PAMELA_SAVED_SEARCH_VIEW so these never mix with the
    # normal Discrepancies view's saved searches, and redirects back to pamela_servers.
    if request.method == 'POST':
        search_name = request.POST.get('search_name', '').strip()
        if len(search_name) > 25:
            return JsonResponse({'success': False, 'message': 'Search name must be 25 characters or fewer.'})
        profile = UserProfile.objects.get(user=request.user)
        if SavedSearch.objects.filter(user_profile=profile, name=search_name, view=PAMELA_SAVED_SEARCH_VIEW).exists():
            return JsonResponse({'success': False, 'message': 'A search with this name already exists.'})
        filters = request.POST.get('filters')
        if not filters:
            return JsonResponse({'success': False, 'message': 'Filters cannot be empty.'})
        try:
            search_params = json.loads(filters)
        except json.JSONDecodeError:
            return JsonResponse({'success': False, 'message': 'Invalid filter data.'})
        tags = json.loads(request.POST.get('tags', '[]'))
        SavedSearch.objects.create(
            user_profile=profile, name=search_name,
            filters=search_params, tags=tags, view=PAMELA_SAVED_SEARCH_VIEW
        )
        return redirect(request.META.get('HTTP_REFERER', '/'))
    return JsonResponse({'success': False, 'message': 'Invalid request method.'})


@login_required
def pamela_load_search(request, search_id):
    saved_search = SavedSearch.objects.get(id=search_id, user_profile__user=request.user, view=PAMELA_SAVED_SEARCH_VIEW)
    query_string = urlencode(saved_search.filters, doseq=True)
    return redirect(f'{reverse("discrepancies:pamela_servers")}?{query_string}')


@login_required
def pamela_delete_search(request, search_id):
    saved_search = SavedSearch.objects.get(id=search_id, user_profile__user=request.user, view=PAMELA_SAVED_SEARCH_VIEW)
    saved_search.delete()
    return redirect(request.META.get('HTTP_REFERER', '/'))


def _get_filtered_pamela_servers_for_charts(requestfilters):
    # Mirrors get_filtered_servers, for pamela_chart_view.
    json_data = get_field_labels_pamela()
    servers = _pamela_base_qs()

    filters = {}
    for field_name, field_properties in json_data['fields'].items():
        input_name = field_properties.get('inputname')
        if input_name:
            filters[field_name] = requestfilters.get(input_name, None)
    filters = {k: v for k, v in filters.items() if v not in ['', None]}

    for key, value in filters.items():
        if key in ('ANNOTATION', 'days_open'):
            continue
        terms = value.split(',') if isinstance(value, str) and ',' in value else [value]
        query = _pamela_missing_tools_query(terms) if key == 'missing_tools' else construct_query(key, terms)
        servers = servers.filter(query)

    annotation_raw = requestfilters.get('annotation', '')
    if annotation_raw:
        ann_terms = [v for v in annotation_raw.split(',') if v]
        if ann_terms:
            matching_ids = DiscrepancyAnnotation.objects.filter(
                construct_query('comment', ann_terms)
            ).values_list('SERVER_ID', flat=True)
            servers = servers.filter(SERVER_ID__in=matching_ids)

    days_open_raw = requestfilters.get('days_open', '').strip()
    if days_open_raw.isdigit() and int(days_open_raw) > 0:
        cutoff = days_open_cutoff(int(days_open_raw))
        matching_ids = PamelaDiscrepancyTracking.objects.filter(
            oldest_first_seen__lte=cutoff
        ).values_list('SERVER_ID', flat=True)
        servers = servers.filter(SERVER_ID__in=matching_ids)

    return servers


@login_required
def pamela_chart_view(request):
    # Mirrors chart_view — generate_charts() (common/views.py) is fully model-agnostic, driven
    # entirely by json_data/request.GET/server_data, so this only needs to swap the field-labels
    # source and the filtered-queryset builder for their Pamela equivalents. No hidden_filter_values
    # (that's an alive/dead-inconsistency-only concept, Pamela has none).
    json_data = get_field_labels_pamela()

    selected_fields = request.GET.getlist('fields')
    chart_types = request.GET.getlist('types')

    requestfilters = {}
    for key, value in request.GET.items():
        requestfilters[key] = value

    servers = _get_filtered_pamela_servers_for_charts(requestfilters)

    VIRTUAL_FIELDS = {'ANNOTATION', 'days_open'}
    db_fields = [f for f in selected_fields if f not in VIRTUAL_FIELDS]

    fields_to_extract = ['SERVER_ID'] + db_fields
    server_data = list(servers.values(*fields_to_extract).distinct())

    if 'ANNOTATION' in selected_fields:
        server_ids = [s['SERVER_ID'] for s in server_data]
        annotation_map = {
            ann.SERVER_ID: ann.comment
            for ann in DiscrepancyAnnotation.objects.filter(SERVER_ID__in=server_ids)
        }
        for server in server_data:
            server['ANNOTATION'] = annotation_map.get(server['SERVER_ID'], '')

    if 'days_open' in selected_fields:
        server_ids = [s['SERVER_ID'] for s in server_data]
        today = timezone.now()
        tracking_map = {
            t['SERVER_ID']: (today - t['oldest_first_seen']).days
            for t in PamelaDiscrepancyTracking.objects.filter(SERVER_ID__in=server_ids).values('SERVER_ID', 'oldest_first_seen')
        }
        for server in server_data:
            days = tracking_map.get(server['SERVER_ID'])
            server['days_open'] = days if days is not None else 'Unknown'

    field_totals = {}
    for field in selected_fields:
        unique_combos = set()
        for server in server_data:
            server_id = server.get('SERVER_ID')
            value = server.get(field, 'Unknown')
            if value is None or value == '':
                value = 'Unknown'
            unique_combos.add((server_id, str(value)))
        field_totals[field] = len(unique_combos)

    return generate_charts(request, server_data, json_data, selected_fields, chart_types, field_totals)


@login_required
def pamela_bulk_annotation(request):
    # Mirrors bulk_annotation (same SSE progress-streaming shape the bulk-edit modal JS expects
    # — not a plain JsonResponse), against ServerDiscrepancyPamela + field_labels_pamela.json.
    if request.method == "POST":
        try:
            query_param = request.POST.get('query')
            if not query_param:
                return JsonResponse({'status': 'error', 'message': 'Query string not provided'}, status=400)

            query_param = unquote(query_param)
            parsed_query = parse_qs(query_param)

            json_data = get_field_labels_pamela()

            servers_to_update = _pamela_base_qs()
            filters = {}
            for field_key, field_info in json_data['fields'].items():
                if 'inputname' in field_info:
                    filters[field_key] = parsed_query.get(field_info['inputname'], [''])[0].split(',')
            filters = {k: v for k, v in filters.items() if v != ['']}

            for key, value in filters.items():
                if key in ('ANNOTATION', 'days_open'):
                    continue
                terms = value if isinstance(value, list) else [value]
                query = _pamela_missing_tools_query(terms) if key == 'missing_tools' else construct_query(key, terms)
                servers_to_update = servers_to_update.filter(query)

            total_updates = servers_to_update.count()
            if total_updates == 0:
                return JsonResponse({'status': 'warning', 'message': 'No servers to update with the given filters'}, status=200)

            bulk_comment = request.POST.get('bulk_comment', '')
            bulk_assigned_to = request.POST.get('bulk_assigned_to', '')

            def update_with_progress():
                batch_size = 50
                total_batches = (total_updates + batch_size - 1) // batch_size

                for i in range(total_batches):
                    batch_start = i * batch_size
                    batch_end = min((i + 1) * batch_size, total_updates)
                    batch = servers_to_update[batch_start:batch_end]

                    annotations = []
                    for server in batch:
                        annotation, created = DiscrepancyAnnotation.objects.get_or_create(SERVER_ID=server.SERVER_ID)
                        annotations.append(annotation)

                    for annotation in annotations:
                        annotation.add_entry(bulk_comment, bulk_assigned_to, request.user)

                    progress = ((i + 1) / total_batches) * 100
                    yield f"data: progress:{progress}|batch:{i + 1}\n\n"

            response = StreamingHttpResponse(update_with_progress(), content_type='text/event-stream')
            response['Cache-Control'] = 'no-cache'
            return response

        except Exception as e:
            return JsonResponse({'status': 'error', 'message': str(e)}, status=500)

    return JsonResponse({'status': 'error', 'message': 'Invalid request method'}, status=400)


def _load_breakdown_groups_config():
    # discrepancies/breakdown_groups.json — same file used by analyze_discrepancies.
    # {"dimensions": [{"field", "label"}, ...], "groups": {field: {"buckets": {...}, "other_label": "..."}}}
    path = os.path.join(os.path.dirname(__file__), 'breakdown_groups.json')
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def _dimension_labels():
    # Ordered list of (field, label) — drives which breakdown panels the History page shows.
    config = _load_breakdown_groups_config()
    return [(d['field'], d.get('label', d['field'])) for d in config.get('dimensions', [])]


def _breakdown_groups_bucket_order(bucket_field):
    # Configured bucket display order (e.g. Windows, Linux, then Other, then Missing last).
    # 'MISSING' is bucket_for()'s marker for invalid/blank bucket_field values (analyze_discrepancies.py)
    # — it must be listed here or present_buckets filtering in _build_cross_matrix/_build_recap_table
    # silently drops those rows, making row/column totals not match the real population.
    config = _load_breakdown_groups_config()
    group_def = config.get('groups', {}).get(bucket_field, {})
    order = list(group_def.get('buckets', {}).keys())
    order.append(group_def.get('other_label', 'Other'))
    order.append('MISSING')
    return order


def _region_groups():
    # discrepancies/breakdown_groups.json "region_groups" key — {display_name: [real_region, ...]}
    # additional combo entries for the History page's Region filter (e.g. "EMEA + MEAA"), on top
    # of whatever real regions a snapshot's own data contains. Config-driven so adding/renaming a
    # combo is a JSON edit, not a code change.
    return _load_breakdown_groups_config().get('region_groups', {})


def _pamela_config():
    # discrepancies/breakdown_groups.json "pamela" key — alias lists mapping the raw PAMELA
    # techfamily string (Hypervisor, Linux Server, Unix Server, Appliance, IV2-MP-STG - *,
    # blank, ...) onto the recap table's Windows/Linux/Other bucket columns, so this can be
    # tuned without touching code.
    return _load_breakdown_groups_config().get('pamela', {})


def _pamela_bucket_for(techfamily, pamela_config):
    # Blank techfamily, Appliance, Hypervisor and any other raw value not listed in the config
    # all fall into "Other" alongside the rest of the recap table's non-Windows/Linux rows —
    # there's no dedicated VMWare column, Hypervisor lives in "Other" same as before.
    other_label = pamela_config.get('other_label', 'Other')
    if not techfamily:
        return other_label
    value_key = str(techfamily).strip().upper()
    for bucket_name, members in pamela_config.get('techfamily_buckets', {}).items():
        if value_key in {str(m).strip().upper() for m in members}:
            return bucket_name
    return other_label


def _breakdown_panels_for_metric(snapshot, metric):
    # Same global population used by AnalysisSnapshotBreakdown.percentage_with_issues —
    # needed here too so the TOTAL row's % is computed the same way, not just summed
    # from already-rounded per-row percentages (that would drift). See _alive_dead_population's
    # docstring for why Alive/Dead compute this instead of reading total_relevant_servers.
    global_population = (
        snapshot.total_servers_analyzed
        if metric == AnalysisSnapshotBreakdown.METRIC_MISSING_DATA
        else _alive_dead_population(
            snapshot.total_servers_analyzed,
            snapshot.persistent_alive_inconsistent_count,
            snapshot.persistent_dead_inconsistent_count,
        )
    )
    panels = []
    for dimension, label in _dimension_labels():
        # select_related('snapshot'): row.percentage_with_issues reads self.snapshot's
        # global totals — without this each row would trigger its own query for it.
        rows = list(
            snapshot.breakdowns.filter(metric=metric, dimension=dimension)
            .select_related('snapshot').order_by('dimension_value')
        )
        if rows:
            total_servers = sum(r.total_servers for r in rows)
            servers_with_issues = sum(r.servers_with_issues for r in rows)
            panels.append({
                'dimension': dimension,
                'label': label,
                'rows': rows,
                'total': {
                    'total_servers': total_servers,
                    'servers_with_issues': servers_with_issues,
                    'servers_clean': sum(r.servers_clean for r in rows),
                    'percentage_with_issues': safe_percentage(servers_with_issues, global_population),
                },
            })
    return panels


def _build_cross_matrix(snapshot, metric, row_field='REGION'):
    # row_field-value (rows) x OS-bucket (columns) matrix for one metric — each metric has
    # its own eligible population (see POPULATION_FILTERS in analyze_discrepancies), never mix them.
    cross_rows = list(snapshot.cross_breakdowns.filter(metric=metric, row_field=row_field))
    bucket_order = _breakdown_groups_bucket_order('OSFAMILY')
    present_buckets = {r.os_bucket for r in cross_rows}
    buckets = [b for b in bucket_order if b in present_buckets] or sorted(present_buckets)
    regions = sorted({r.row_value for r in cross_rows})

    # Global KPI population for this metric (same one AnalysisSnapshotBreakdown.percentage_with_issues
    # uses) — every cell AND the row TOTAL share this SAME denominator, always "total servers",
    # never a region's or a bucket's own local population. Otherwise the same "1 server" can
    # show two different percentages depending on which cell/total you're looking at.
    global_population = (
        snapshot.total_servers_analyzed
        if metric == AnalysisSnapshotBreakdown.METRIC_MISSING_DATA
        else _alive_dead_population(
            snapshot.total_servers_analyzed,
            snapshot.persistent_alive_inconsistent_count,
            snapshot.persistent_dead_inconsistent_count,
        )
    )
    # None (not 0) when the population is unknown (e.g. a genuinely empty fleet) — so the
    # template can hide the "%" instead of showing a fabricated, misleading "0%" next to a real
    # count.
    for row in cross_rows:
        row.percentage_of_total = safe_percentage(row.servers_with_issues, global_population) if global_population else None

    by_region = {region: {} for region in regions}
    for row in cross_rows:
        by_region.setdefault(row.row_value, {})[row.os_bucket] = row

    # Row-wise TOTAL column (sum across every OS bucket for that region, including buckets
    # not in the displayed `buckets` order) — % uses the SAME global_population as every cell.
    row_totals = {}
    for region in regions:
        servers_with_issues = sum(c.servers_with_issues for c in by_region[region].values())
        row_totals[region] = {
            'servers_with_issues': servers_with_issues,
            'percentage_with_issues': safe_percentage(servers_with_issues, global_population) if global_population else None,
        }

    return {
        'regions': regions, 'buckets': buckets, 'by_region': by_region, 'row_totals': row_totals,
        'population_known': bool(global_population),
    }


def _pct_pair(issue_count, total):
    """
    (clean_display, issues_display) for issue_count out of total, rounded to 2 decimals —
    except a nonzero issue_count never renders as a literal "0% missing" / "100% clean":
    9 inconsistent servers out of ~58k round to 0.02%, which is fine, but a smaller ratio
    (e.g. 1 in 5,000,000) rounds to 0.00% and would silently read as "no issues" — so it's
    floored to a visible "<0.01" / ">99.99" instead of a fabricated exact number.

    Returns (None, None) if total is 0 — population unknown for this snapshot (e.g. an older
    snapshot whose breakdowns don't cover this metric/region yet).
    """
    if not total:
        return None, None
    issues_pct = round((issue_count / total) * 100, 2)
    clean_pct = round(100 - issues_pct, 2)
    if issue_count > 0 and issues_pct == 0:
        return '>99.99', '<0.01'
    return f'{clean_pct:g}', f'{issues_pct:g}'


def _default_percentage_mode():
    # discrepancies/breakdown_groups.json "display.default_percentage_mode": "clean" (% success)
    # or "issues" (% missing/inconsistent) — initial state for the metric-card toggle. The user's
    # choice, once clicked, is then remembered client-side (localStorage), same pattern as dark mode.
    config = _load_breakdown_groups_config()
    mode = config.get('display', {}).get('default_percentage_mode', 'clean')
    return mode if mode in ('clean', 'issues') else 'clean'


def _recap_severity_thresholds():
    # discrepancies/breakdown_groups.json "display.recap_severity_thresholds" — colors the
    # recap tables (missing + clean) by how bad the % missing is, always computed from
    # percentage_with_issues regardless of which side (issue/clean) is displayed, since it's
    # the same underlying cell: <=orange is green, between orange and red is orange, >=red is red.
    config = _load_breakdown_groups_config()
    thresholds = config.get('display', {}).get('recap_severity_thresholds', {})
    try:
        return float(thresholds.get('orange', 0)), float(thresholds.get('red', 2))
    except (TypeError, ValueError):
        return 0.0, 2.0


def _recap_severity_colors():
    # discrepancies/breakdown_groups.json "display.recap_severity_colors" — the actual colors
    # for the sev-good/sev-warning/sev-critical tiers, both HTML (light/dark hex) and Excel
    # (fill hex, no '#'). Defaults match what's on screen if the key is missing/incomplete.
    defaults = {
        'good': {'light': '#1b8a4a', 'dark': '#4caf7d'},
        'warning': {'light': '#d4b106', 'dark': '#ffe066'},
        'critical': {'light': '#c0392b', 'dark': '#e07a6b'},
        'excel_good': 'D4EDDA',
        'excel_warning': 'FFEB3B',
        'excel_critical': 'F8D7DA',
    }
    config = _load_breakdown_groups_config()
    colors = config.get('display', {}).get('recap_severity_colors', {})
    result = {}
    for tier in ('good', 'warning', 'critical'):
        tier_defaults = defaults[tier]
        tier_config = colors.get(tier, {}) if isinstance(colors.get(tier), dict) else {}
        result[tier] = {
            'light': tier_config.get('light', tier_defaults['light']),
            'dark': tier_config.get('dark', tier_defaults['dark']),
        }
    for key in ('excel_good', 'excel_warning', 'excel_critical'):
        value = colors.get(key)
        result[key] = value if isinstance(value, str) and value else defaults[key]
    return result


def _recap_config():
    # discrepancies/breakdown_groups.json "recap" key: extra row dimensions for the
    # missing-data-only recap table (e.g. OSFAMILY, MANUFACTURER, SNOW_DATACENTER).
    config = _load_breakdown_groups_config()
    recap = config.get('recap', {})
    row_fields = [(d['field'], d.get('label', d['field'])) for d in recap.get('row_fields', [])]
    return row_fields, recap.get('bucket_field')


def _available_regions(snapshot):
    # Regions this snapshot has real per-region data for — drives the toolbar Region filter
    # (missing/alive/dead cards + recap table). Sourced from the REGION x OS cross-tabs, which
    # every metric always has (unlike the RECAP rows' own region split, added later — see
    # _build_recap_table — so this is the more reliable/older source of truth for availability).
    # Configured combo regions (region_groups in breakdown_groups.json, e.g. "EMEA + MEAA") are
    # appended after — they're a UI convenience layered on top, not data the snapshot itself has,
    # so they're always offered regardless of which real regions this particular snapshot has.
    real_regions = sorted(
        snapshot.cross_breakdowns.filter(row_field='REGION').values_list('row_value', flat=True).distinct()
    )
    return real_regions + list(_region_groups().keys())


def _merge_cross_cells(rows):
    # Sum several AnalysisSnapshotCrossBreakdown rows (real model instances, one per real
    # region) into one cell for a region_groups combo — a SimpleNamespace, not a plain dict,
    # so callers that do attribute access on a cell (e.g. _build_recap_table's row-total sums,
    # `c.total_servers`) keep working unchanged; templates and _xl_cell_get already tolerate
    # either shape.
    total_servers = sum(r.total_servers for r in rows)
    servers_with_issues = sum(r.servers_with_issues for r in rows)
    servers_clean = sum(r.servers_clean for r in rows)
    return SimpleNamespace(
        total_servers=total_servers,
        servers_with_issues=servers_with_issues,
        servers_clean=servers_clean,
        percentage_with_issues=safe_percentage(servers_with_issues, total_servers),
        percentage_clean=safe_percentage_clean(servers_clean, total_servers),
    )


def _region_scoped_sum(cross_matrix, region, attr, fallback):
    # Sum one attribute (servers_with_issues for a count, total_servers for a population) across
    # a cross_matrix's cells, scoped to the toolbar Region filter — a real region, a region_groups
    # combo (summed across its member regions' cells), or no region (the snapshot-wide fallback).
    # Shared by the count and population lookups so both go through the exact same region
    # resolution, instead of each reimplementing it.
    combo_regions = _region_groups().get(region)
    if combo_regions:
        cells = [c for r in combo_regions for c in cross_matrix['by_region'].get(r, {}).values()]
        return sum(getattr(c, attr) for c in cells)
    if region and region in cross_matrix['by_region']:
        return sum(getattr(c, attr) for c in cross_matrix['by_region'][region].values())
    return fallback


def _make_scoped_card(count, population):
    pct_clean, pct_issues = _pct_pair(count, population)
    return {'count': count, 'population': population, 'pct_clean': pct_clean, 'pct_issues': pct_issues}


def _alive_dead_population(missing_population, alive_count, dead_count):
    """
    Shared Alive/Dead inconsistency population — the SAME denominator for both, since they
    describe the same active fleet (missing_population: the snapshot-wide total_servers_analyzed,
    or a region-scoped sum of it) with two non-overlapping kinds of anomaly layered on top, not
    two independently-sized eligible populations.

    Computed on the fly from already-available numbers instead of trusting the stored
    AnalysisSnapshot.total_relevant_servers field: besides not existing in every environment
    (added after some deployments), trusting each metric's OWN cross-tab total_servers at the
    per-region level silently diverged — e.g. a region could show population 6300 for Alive and
    6302 for Dead instead of 6303 for both, because each cross-tab stores its own differently
    defined eligible population (ALIVE+IV1/IV2/IBM vs OPERATIONAL+IV1/IV2/IBM).
    """
    return missing_population + alive_count + dead_count


def _pamela_report_types():
    # discrepancies/breakdown_groups.json "display.pamela_report_types" — (report_type, label)
    # pairs for the Pamela recap rows, in display order. Adding/removing a row is then just a
    # config change; report_type must still match a value DailyPamelaDBSummary is actually
    # populated with (CSV import in DEV, db_utils.py/ODBC in PROD) to show real data.
    config = _load_breakdown_groups_config()
    entries = config.get('display', {}).get('pamela_report_types', [])
    return [(e['report_type'], e.get('label', e['report_type'])) for e in entries]


def _build_recap_table(snapshot, region=''):
    # One row per configured field ("how many servers are missing this field"), split by
    # OS-bucket column, plus an Alive/Dead inconsistencies row on the same principle.
    # % stays LOCAL to each row's own population (bucket, optionally region-scoped) — unlike
    # the per-dimension breakdown panels, recap is intentionally not a global-KPI view.
    # `region` is resolved once by the caller against _available_regions — this function
    # trusts it as-is (a region with no RECAP-specific split yet just yields empty field rows).
    row_fields, bucket_field = _recap_config()
    if not row_fields or not bucket_field:
        return {'buckets': [], 'rows': []}

    bucket_order = _breakdown_groups_bucket_order(bucket_field)
    pamela_config = _pamela_config()

    # A region_groups combo (e.g. "EMEA + MEAA") has no RECAP row of its own — RECAP rows are
    # precomputed per real region at analyze time (plus one region='' all-regions row) — so its
    # cells are summed here from its member regions' own rows instead (_merge_cross_cells).
    combo_regions = _region_groups().get(region)
    if combo_regions:
        cross_rows = list(snapshot.cross_breakdowns.filter(
            metric=AnalysisSnapshotBreakdown.METRIC_MISSING_DATA, row_field='RECAP', region__in=combo_regions
        ))
        grouped = defaultdict(lambda: defaultdict(list))
        for row in cross_rows:
            grouped[row.row_value][row.os_bucket].append(row)
        by_field = {
            field: {bucket: _merge_cross_cells(bucket_rows) for bucket, bucket_rows in buckets.items()}
            for field, buckets in grouped.items()
        }
    else:
        cross_rows = list(snapshot.cross_breakdowns.filter(
            metric=AnalysisSnapshotBreakdown.METRIC_MISSING_DATA, row_field='RECAP', region=region
        ))
        by_field = defaultdict(dict)
        for row in cross_rows:
            by_field[row.row_value][row.os_bucket] = row

    rows = []

    # Shared "no data" fill for a row that always gets a slot in the table but has nothing to
    # show for this snapshot/date/region — N/A on every cell, not a 0 (see zero_cell below for
    # the "checked, found nothing" case, which is different).
    NA_CELL = {
        'servers_with_issues': None, 'servers_clean': None, 'total_servers': None,
        'percentage_with_issues': None, 'percentage_clean': None, 'no_data': True,
    }

    # Like NA_CELL, but for when the raw issue COUNT is known (real data reported) while the
    # population to compute a % / Total against is not (e.g. a Pamela report_type with rows
    # but no matching 'allserver' population for that date) — show the real count instead of
    # hiding it, N/A only on the % / Total that genuinely can't be computed.
    NO_PCT_CELL = {
        'servers_with_issues': 0, 'servers_clean': None, 'total_servers': None,
        'percentage_with_issues': None, 'percentage_clean': None, 'no_pct': True,
    }

    # Alive / Dead inconsistencies rows share ONE population per OS bucket (missing_data's own
    # bucket population + BOTH inconsistency counts for that bucket) — same reasoning as
    # _alive_dead_population: each metric's own REGION cross-tab total_servers is a different,
    # metric-specific eligible population, not a shared slice of one common population, so
    # trusting it directly made the Alive and Dead rows disagree on a region/bucket's total.
    missing_region_rows = snapshot.cross_breakdowns.filter(
        metric=AnalysisSnapshotBreakdown.METRIC_MISSING_DATA, row_field='REGION'
    )
    if combo_regions:
        missing_region_rows = missing_region_rows.filter(row_value__in=combo_regions)
    elif region:
        missing_region_rows = missing_region_rows.filter(row_value=region)
    missing_pop_by_bucket = defaultdict(int)
    for r in missing_region_rows:
        missing_pop_by_bucket[r.os_bucket] += r.total_servers

    ALIVE, DEAD = AnalysisSnapshotBreakdown.METRIC_ALIVE_INCONSISTENT, AnalysisSnapshotBreakdown.METRIC_DEAD_INCONSISTENT
    issues_by_metric_bucket = {}
    for metric in (ALIVE, DEAD):
        metric_rows = snapshot.cross_breakdowns.filter(metric=metric, row_field='REGION')
        if combo_regions:
            metric_rows = metric_rows.filter(row_value__in=combo_regions)
        elif region:
            metric_rows = metric_rows.filter(row_value=region)
        by_bucket = defaultdict(int)
        for r in metric_rows:
            by_bucket[r.os_bucket] += r.servers_with_issues
        issues_by_metric_bucket[metric] = by_bucket

    all_buckets = set(missing_pop_by_bucket) | set(issues_by_metric_bucket[ALIVE]) | set(issues_by_metric_bucket[DEAD])

    for metric, label in ((ALIVE, 'Alive inconsistencies'), (DEAD, 'Dead inconsistencies')):
        if not all_buckets:
            continue
        cells = {}
        for bucket in all_buckets:
            total = _alive_dead_population(
                missing_pop_by_bucket.get(bucket, 0),
                issues_by_metric_bucket[ALIVE].get(bucket, 0),
                issues_by_metric_bucket[DEAD].get(bucket, 0),
            )
            issues = issues_by_metric_bucket[metric].get(bucket, 0)
            cells[bucket] = {
                'servers_with_issues': issues,
                'servers_clean': total - issues,
                'total_servers': total,
                'percentage_with_issues': safe_percentage(issues, total),
                'percentage_clean': safe_percentage_clean(total - issues, total),
            }
        servers_with_issues = sum(c['servers_with_issues'] for c in cells.values())
        # Unfiltered (no region/combo): match the toolbar cards exactly by using
        # total_servers_analyzed as the baseline, not the sum of the per-bucket cells above —
        # those are real region x bucket data, but a handful of servers with no REGION value at
        # all are invisible to any region-keyed breakdown and so undercount the true total
        # (e.g. 46795 summed from regions vs the real 46800 total_servers_analyzed). Filtered by
        # a real region or combo, the cells' own sum IS the correct scoped total (no such gap).
        if combo_regions or region:
            total_servers = sum(c['total_servers'] for c in cells.values())
        else:
            total_servers = _alive_dead_population(
                snapshot.total_servers_analyzed,
                sum(issues_by_metric_bucket[ALIVE].values()),
                sum(issues_by_metric_bucket[DEAD].values()),
            )
        servers_clean = total_servers - servers_with_issues
        rows.append({
            'label': label,
            'cells': cells,
            'total': {
                'servers_with_issues': servers_with_issues,
                'servers_clean': servers_clean,
                'total_servers': total_servers,
                'percentage_with_issues': safe_percentage(servers_with_issues, total_servers),
                'percentage_clean': safe_percentage_clean(servers_clean, total_servers),
            },
        })

    for field, label in row_fields:
        if field not in by_field:
            # No RECAP data computed for this field yet (snapshot predates it in
            # breakdown_groups.json, or the population filter matched 0 servers at analyze
            # time) — show the row anyway as N/A instead of silently dropping it, same
            # convention as the Pamela rows below.
            rows.append({'label': label, 'cells': {}, 'total': NA_CELL, 'no_data': True})
            continue
        cells = by_field[field]
        servers_with_issues = sum(c.servers_with_issues for c in cells.values())
        # Unfiltered: match the "Missing data" card exactly via total_servers_analyzed, not the
        # sum of this field's own per-bucket cells — same reasoning as the Alive/Dead rows above
        # (a handful of servers with no REGION value are invisible to any region-keyed RECAP row,
        # including the region='' aggregate one, so summing cells here silently undercounts).
        if combo_regions or region:
            total_servers = sum(c.total_servers for c in cells.values())
        else:
            total_servers = snapshot.total_servers_analyzed
        servers_clean = total_servers - servers_with_issues
        rows.append({
            'label': label,
            'cells': cells,
            'total': {
                'servers_with_issues': servers_with_issues,
                'servers_clean': servers_clean,
                'total_servers': total_servers,
                'percentage_with_issues': safe_percentage(servers_with_issues, total_servers),
                'percentage_clean': safe_percentage_clean(servers_clean, total_servers),
            },
        })

    # Pamela rows (missing_AD/ADDM/SA/LA/EPO/CA) — sourced from DailyPamelaDBSummary, looked
    # up live by date (not baked into the snapshot, no days_open — see DailyPamelaDBSummary
    # docstring), region-scoped the same way as everything else in this table. PAMELA reports
    # its own population per (area, techfamily) as report_type='allserver' — used as the
    # denominator here instead of borrowing an inventory row, since it's PAMELA's own count of
    # PAMELA's own scope. techfamily (Hypervisor/Linux Server/Windows Server/...) is mapped onto
    # the table's Windows/Linux/Other buckets (_pamela_bucket_for) so these rows share its columns.
    # PAMELA's area/report_type casing isn't trusted (ODBC/CSV source, not ours to control) —
    # area is matched case-insensitively against the region filter, and report_type is
    # normalized to upper() on both the DB side and the config side before comparing, same
    # convention as _pamela_bucket_for's techfamily matching above.
    pamela_date = snapshot.analysis_date.date()
    pamela_qs = DailyPamelaDBSummary.objects.filter(snapshot_date=pamela_date)
    if combo_regions:
        area_q = Q()
        for r in combo_regions:
            area_q |= Q(area__iexact=r)
        pamela_qs = pamela_qs.filter(area_q)
    elif region:
        pamela_qs = pamela_qs.filter(area__iexact=region)

    pamela_population = defaultdict(int)
    for p in pamela_qs.filter(report_type__iexact='allserver'):
        pamela_population[_pamela_bucket_for(p.techfamily, pamela_config)] += p.total_count

    pamela_by_report_type = defaultdict(lambda: defaultdict(int))
    for p in pamela_qs.exclude(report_type__iexact='allserver'):
        bucket = _pamela_bucket_for(p.techfamily, pamela_config)
        pamela_by_report_type[p.report_type.strip().upper()][bucket] += p.total_count

    for report_type, label in _pamela_report_types():
        report_type = report_type.strip().upper()
        if report_type not in pamela_by_report_type:
            # Row always shown, even with nothing to report for this date/region — displayed
            # as N/A rather than silently disappearing, so it's obvious the row exists but
            # PAMELA has no data yet, as opposed to "0 servers affected".
            rows.append({'label': label, 'cells': {}, 'total': NA_CELL, 'no_data': True})
            continue
        by_bucket = pamela_by_report_type[report_type]
        if not pamela_population:
            # We know the raw issue count (missing_* rows exist) but have no 'allserver'
            # population for this date/region to compute a % or Total against — show the real
            # count instead of hiding the whole row behind N/A.
            cells = {
                bucket: {**NO_PCT_CELL, 'servers_with_issues': count}
                for bucket, count in by_bucket.items()
            }
            rows.append({
                'label': label,
                'cells': cells,
                'total': {**NO_PCT_CELL, 'servers_with_issues': sum(by_bucket.values())},
                'no_pct': True,
            })
            continue
        # Always spans EVERY bucket PAMELA's own population (allserver) covers, not just the
        # buckets this report_type happens to have a row for — a bucket with no missing_* row
        # (e.g. SA/LA never reported on Windows) means 0 issues found in that bucket, not "not
        # applicable", so every missing_* row's Total lines up with the same 92230-style figure
        # instead of silently shrinking to whichever buckets PAMELA bothered to report on.
        cells = {
            bucket: {
                'servers_with_issues': by_bucket.get(bucket, 0),
                'servers_clean': max(0, population - by_bucket.get(bucket, 0)),
                'total_servers': population,
                'percentage_with_issues': safe_percentage(by_bucket.get(bucket, 0), population),
                'percentage_clean': safe_percentage_clean(
                    max(0, population - by_bucket.get(bucket, 0)), population
                ),
            }
            for bucket, population in pamela_population.items()
        }
        total_servers = sum(pamela_population.values())
        servers_with_issues = sum(by_bucket.values())
        servers_clean = max(0, total_servers - servers_with_issues)
        rows.append({
            'label': label,
            'cells': cells,
            'total': {
                'servers_with_issues': servers_with_issues,
                'servers_clean': servers_clean,
                'total_servers': total_servers,
                'percentage_with_issues': safe_percentage(servers_with_issues, total_servers),
                'percentage_clean': safe_percentage_clean(servers_clean, total_servers),
            },
        })

    present_buckets = {b for row in rows for b in row['cells'].keys()}
    buckets = [b for b in bucket_order if b in present_buckets] or sorted(present_buckets)

    # Fill any bucket a row has no cross-tab row for (zero population for that field/bucket
    # combo — can happen with older snapshots, or a bucket only some rows have data for) with
    # an explicit zero cell instead of leaving it absent. Template `cell|default:0` on a
    # missing key would show "0%" for BOTH the issues and clean side, but a zero-population
    # cell is 0% missing / 100% clean (safe_percentage_clean's empty-population convention),
    # not 0%/0% — and leaving it absent entirely crashes severity_class (float('') on the
    # empty string Django resolves a None.attr lookup to).
    zero_cell = {
        'servers_with_issues': 0, 'servers_clean': 0, 'total_servers': 0,
        'percentage_with_issues': 0, 'percentage_clean': 100,
    }
    for row in rows:
        # A no_data row gets N/A on every column, never the 0-issues/100%-clean zero_cell —
        # there's a real difference between "checked, found nothing" and "nothing to check
        # because there's no data for this date/region at all". A no_pct row (real counts,
        # no population) gets 0 issues / N/A %-Total for buckets it has no count for.
        if row.get('no_data'):
            fill = NA_CELL
        elif row.get('no_pct'):
            fill = NO_PCT_CELL
        else:
            fill = zero_cell
        for bucket in buckets:
            if bucket not in row['cells']:
                row['cells'][bucket] = fill

    return {'buckets': buckets, 'rows': rows}


def _resolve_snapshot(date_param, snapshot_id_param=None):
    # snapshot_id_param picks an exact run (useful when the analysis was run several times
    # the same day — see same_day_snapshots below). Falls back to the most recent
    # AnalysisSnapshot on or before the requested date, or the latest snapshot overall.
    requested_date = parse_date(date_param) if date_param else None

    if snapshot_id_param:
        try:
            candidate = AnalysisSnapshot.objects.get(pk=int(snapshot_id_param))
            # Only honor it if it actually belongs to the requested date — otherwise a stale
            # `snapshot=` value left over in the Run <select> (still submitted when the date
            # field changes and the form is resubmitted) would silently keep pinning the page
            # to the OLD date's snapshot instead of switching to the newly picked date.
            if not requested_date or candidate.analysis_date.date() == requested_date:
                return candidate, requested_date
        except (ValueError, AnalysisSnapshot.DoesNotExist):
            pass

    snapshot_qs = AnalysisSnapshot.objects.order_by('-analysis_date')
    if requested_date:
        snapshot = snapshot_qs.filter(analysis_date__date__lte=requested_date).first()
    else:
        snapshot = snapshot_qs.first()
    return snapshot, requested_date


def _same_day_snapshots(snapshot):
    # All runs that happened on the same calendar day as `snapshot`, most recent first —
    # feeds the "pick this exact run" dropdown when analyze_discrepancies ran more than once.
    if not snapshot:
        return []
    return list(
        AnalysisSnapshot.objects.filter(analysis_date__date=snapshot.analysis_date.date())
        .order_by('-analysis_date')
    )


@login_required
def historic_breakdown_view(request):
    # Table view of daily discrepancy snapshots, broken down by region, OS and other low-cardinality fields.
    # Lets management look at a past date instead of only "currently non-compliant" (the dashboard).

    if not has_perm(request.user, 'discrepancies.access'):
        return render(request, 'accessrights/denied.html', status=403)

    date_param = request.GET.get('date', '').strip()
    snapshot_param = request.GET.get('snapshot', '').strip()
    snapshot, requested_date = _resolve_snapshot(date_param, snapshot_param)

    if not snapshot:
        return render(request, f'{app_name}/historic_breakdown.html', {
            'appname': app_name,
            'no_data': True,
        })

    breakdown_panels = _breakdown_panels_for_metric(snapshot, AnalysisSnapshotBreakdown.METRIC_MISSING_DATA)

    cross_matrix = _build_cross_matrix(snapshot, AnalysisSnapshotBreakdown.METRIC_MISSING_DATA)
    alive_cross_matrix = _build_cross_matrix(snapshot, AnalysisSnapshotBreakdown.METRIC_ALIVE_INCONSISTENT)
    dead_cross_matrix = _build_cross_matrix(snapshot, AnalysisSnapshotBreakdown.METRIC_DEAD_INCONSISTENT)
    same_day_snapshots = _same_day_snapshots(snapshot)

    # Region filter — resolved once here, drives the 3 metric cards AND the recap table.
    # Unknown/unseeded region param silently falls back to "all regions" (same behavior as
    # an unknown snapshot= or date=).
    available_regions = _available_regions(snapshot)
    region_param = request.GET.get('region', '').strip()
    selected_region = region_param if region_param in available_regions else ''

    recap_table = _build_recap_table(snapshot, region=selected_region)

    missing_population = _region_scoped_sum(cross_matrix, selected_region, 'total_servers', snapshot.total_servers_analyzed)
    missing_count = _region_scoped_sum(cross_matrix, selected_region, 'servers_with_issues', snapshot.persistent_servers_with_issues)
    missing_card = _make_scoped_card(missing_count, missing_population)

    # Alive and Dead share ONE denominator (missing_population + BOTH inconsistency counts) —
    # see _alive_dead_population's docstring for why that must be computed, not read from each
    # metric's own (differently-populated) cross-tab.
    alive_count = _region_scoped_sum(alive_cross_matrix, selected_region, 'servers_with_issues', snapshot.persistent_alive_inconsistent_count)
    dead_count = _region_scoped_sum(dead_cross_matrix, selected_region, 'servers_with_issues', snapshot.persistent_dead_inconsistent_count)
    alive_dead_population = _alive_dead_population(missing_population, alive_count, dead_count)
    alive_card = _make_scoped_card(alive_count, alive_dead_population)
    dead_card = _make_scoped_card(dead_count, alive_dead_population)

    available_dates = list(
        AnalysisSnapshot.objects.order_by('-analysis_date').values_list('analysis_date', flat=True)[:90]
    )

    severity_orange, severity_red = _recap_severity_thresholds()
    severity_colors = _recap_severity_colors()

    # Date field starts pre-filled with the snapshot actually being shown, not blank —
    # whether that's the user's explicit ?date= or the "latest" fallback from _resolve_snapshot.
    date_input_value = date_param or snapshot.analysis_date.strftime('%Y-%m-%d')

    # Current whitelist size — ExcludedServer isn't tracked per-snapshot (it's a live list,
    # same as the dashboard), so this reflects exclusions right now, not necessarily what was
    # excluded when this particular snapshot was analyzed.
    excluded_servers_count = ExcludedServer.objects.count()

    context = {
        'appname': app_name,
        'no_data': False,
        'snapshot': snapshot,
        'breakdown_panels': breakdown_panels,
        'cross_matrix': cross_matrix,
        'alive_cross_matrix': alive_cross_matrix,
        'dead_cross_matrix': dead_cross_matrix,
        'recap_table': recap_table,
        'same_day_snapshots': same_day_snapshots,
        'available_regions': available_regions,
        'selected_region': selected_region,
        'missing_card': missing_card,
        'alive_card': alive_card,
        'dead_card': dead_card,
        'default_percentage_mode': _default_percentage_mode(),
        'severity_orange': severity_orange,
        'severity_red': severity_red,
        'severity_colors': severity_colors,
        'requested_date': date_param,
        'date_input_value': date_input_value,
        'excluded_servers_count': excluded_servers_count,
        'date_mismatch': bool(requested_date) and snapshot.analysis_date.date() != requested_date,
        'available_dates': available_dates,
    }
    return render(request, f'{app_name}/historic_breakdown.html', context)


def _xl_style_header_row(ws, styles, row_idx=1):
    for cell in ws[row_idx]:
        cell.font = styles['header_font']
        cell.fill = styles['header_fill']
        cell.alignment = styles['center']
        cell.border = styles['thin_border']
    ws.row_dimensions[row_idx].height = 20


def _xl_severity_fill(pct, styles):
    if pct >= 20:
        return styles['fill_critical']
    if pct >= 10:
        return styles['fill_warning']
    return styles['fill_good']


def _xl_recap_severity_fill(pct_issue, orange, red, styles):
    # Recap sheets use the same thresholds as the HTML recap tables (see
    # discrepancies/breakdown_groups.json "display.recap_severity_thresholds") instead of the
    # generic 10/20 thresholds above — always driven by % missing, even on the "Recap Clean"
    # sheet, since it's the same underlying cell as the "Recap" sheet's % missing column.
    if pct_issue >= red:
        return styles['fill_critical']
    if pct_issue > orange:
        return styles['fill_warning']
    return styles['fill_good']


def _xl_autosize(ws, widths):
    from openpyxl.utils import get_column_letter
    for i, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = width


def _xl_cell_get(cell, attr, default=0):
    # recap_table row cells are either real AnalysisSnapshotCrossBreakdown instances (the
    # missing-data field rows) or plain dicts (the Alive/Dead rows synthesized in
    # _build_recap_table from an aggregated region x OS-bucket sum) — unlike Django templates,
    # plain Python attribute access doesn't fall back to dict lookup, so this needs both paths.
    if cell is None:
        return default
    return cell[attr] if isinstance(cell, dict) else getattr(cell, attr)


def _xl_styles():
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    colors = _recap_severity_colors()
    return {
        'header_font': Font(bold=True, color='FFFFFF', size=10),
        'header_fill': PatternFill(start_color='A0826D', end_color='A0826D', fill_type='solid'),
        'section_font': Font(bold=True, color='FFFFFF', size=11),
        'thin_border': Border(bottom=Side(style='thin', color='D0C0B0')),
        'center': Alignment(horizontal='center', vertical='center'),
        'right': Alignment(horizontal='right'),
        'bold': Font(bold=True),
        'fill_good': PatternFill(start_color=colors['excel_good'], end_color=colors['excel_good'], fill_type='solid'),
        'fill_warning': PatternFill(start_color=colors['excel_warning'], end_color=colors['excel_warning'], fill_type='solid'),
        'fill_critical': PatternFill(start_color=colors['excel_critical'], end_color=colors['excel_critical'], fill_type='solid'),
    }


def _xl_add_recap_sheet(wb, styles, recap_table, sheet_name):
    # One row per recap_table row, 3 columns per OS bucket (KPI% / Issues / Total) plus an
    # Overall group — mirrors the single merged HTML "Missing data recap" table, including its
    # 2-row header (bucket name spanning 3 merged columns, then KPI%/Issues/Total underneath).
    if not recap_table['rows']:
        return
    severity_orange, severity_red = _recap_severity_thresholds()
    ws = wb.create_sheet(sheet_name[:31])  # Excel sheet name limit
    all_buckets = recap_table['buckets'] + ['OVERALL']
    ws.append(["Field"] + [b for b in all_buckets for _ in range(3)])
    ws.append([""] + ["KPI%", "Issues", "Total"] * len(all_buckets))
    ws.merge_cells(start_row=1, start_column=1, end_row=2, end_column=1)
    for i in range(len(all_buckets)):
        col = 2 + i * 3
        ws.merge_cells(start_row=1, start_column=col, end_row=1, end_column=col + 2)
    _xl_style_header_row(ws, styles, row_idx=1)
    _xl_style_header_row(ws, styles, row_idx=2)
    ws.freeze_panes = 'B3'
    for row in recap_table['rows']:
        row_cells = [row['label']]
        pct_issues = []
        for bucket in recap_table['buckets']:
            cell = row['cells'].get(bucket)
            row_cells.append(_xl_cell_get(cell, 'percentage_clean', None))
            row_cells.append(_xl_cell_get(cell, 'servers_with_issues', None))
            row_cells.append(_xl_cell_get(cell, 'total_servers', None))
            pct_issues.append(_xl_cell_get(cell, 'percentage_with_issues', None))
        total = row['total']
        row_cells.append(None if total.get('no_data') else total.get('percentage_clean'))
        row_cells.append(None if total.get('no_data') else total.get('servers_with_issues'))
        row_cells.append(None if total.get('no_data') else total.get('total_servers'))
        pct_issues.append(None if total.get('no_data') else total.get('percentage_with_issues'))
        ws.append(row_cells)
        r = ws.max_row
        ws.cell(row=r, column=1).font = styles['bold']
        for i, _bucket in enumerate(recap_table['buckets'] + ['OVERALL']):
            kpi_col = 2 + i * 3
            issues_col = kpi_col + 1
            total_col = kpi_col + 2
            kpi_cell = ws.cell(row=r, column=kpi_col)
            # '#' drops trailing zeros (100 instead of 100.00) — matches the HTML recap
            # table's floatformat:"-2", unlike the other export sheets which always show 2dp.
            kpi_cell.number_format = '0.##"%"'
            kpi_cell.alignment = styles['right']
            ws.cell(row=r, column=issues_col).alignment = styles['right']
            ws.cell(row=r, column=total_col).alignment = styles['right']
            # None on rows with no data for this date/region (N/A in the HTML table) — leave
            # unfilled rather than crash comparing None >= red.
            if pct_issues[i] is not None:
                kpi_cell.fill = _xl_recap_severity_fill(pct_issues[i], severity_orange, severity_red, styles)
    _xl_autosize(ws, [22] + [12, 10, 10] * (len(recap_table['buckets']) + 1))


@login_required
def historic_breakdown_export(request):
    # Excel export of a historic snapshot: one tab per dimension x metric + a Summary tab.
    # Styling matches the rest of the app's exports (see dashboard_export_excel): terracotta
    # header band, green/amber/red severity fill on % columns.

    from openpyxl import Workbook

    if not has_perm(request.user, 'discrepancies.access'):
        return JsonResponse({'error': 'Permission denied'}, status=403)

    date_param = request.GET.get('date', '').strip()
    snapshot_param = request.GET.get('snapshot', '').strip()
    snapshot, _ = _resolve_snapshot(date_param, snapshot_param)

    if not snapshot:
        return JsonResponse({'error': 'No analysis snapshot available'}, status=404)

    styles = _xl_styles()

    wb = Workbook()

    # ── Summary ──────────────────────────────────────────────────────────
    summary_ws = wb.active
    summary_ws.title = "Summary"
    summary_ws.column_dimensions['A'].width = 38
    summary_ws.column_dimensions['B'].width = 32

    def summary_section(title, population_note):
        summary_ws.append([title, population_note])
        for col in (1, 2):
            cell = summary_ws.cell(row=summary_ws.max_row, column=col)
            cell.font = styles['section_font']
            cell.fill = styles['header_fill']
        summary_ws.row_dimensions[summary_ws.max_row].height = 20

    def summary_row(label, value, pct=False):
        summary_ws.append([label, value])
        r = summary_ws.max_row
        summary_ws.cell(row=r, column=1).font = styles['bold']
        value_cell = summary_ws.cell(row=r, column=2)
        value_cell.alignment = styles['right']
        if pct:
            value_cell.number_format = '0.00"%"'
            value_cell.fill = _xl_severity_fill(value, styles)

    summary_ws.append(["Analysis date", snapshot.analysis_date.strftime('%Y-%m-%d %H:%M')])
    summary_ws.append(["Persistence threshold", f"issue open >= {snapshot.persistent_days_threshold} days"])
    summary_ws.append([])

    summary_section("Missing data", "population: ALIVE + OPERATIONAL + IV1/IV2/IBM")
    summary_row("Total servers in population", snapshot.total_servers_analyzed)
    summary_row("Servers with persistent missing data", snapshot.persistent_servers_with_issues)
    summary_row("Servers clean", snapshot.persistent_servers_clean)
    summary_row("% with persistent issues", snapshot.percentage_persistent_issues, pct=True)
    summary_ws.append([])

    summary_section("Alive inconsistencies", "population: ALIVE + IV1/IV2/IBM")
    summary_row("Servers with persistent alive inconsistency", snapshot.persistent_alive_inconsistent_count)
    summary_ws.append([])

    summary_section("Dead inconsistencies", "population: OPERATIONAL + IV1/IV2/IBM")
    summary_row("Servers with persistent dead inconsistency", snapshot.persistent_dead_inconsistent_count)

    # ── One sheet per dimension x metric ────────────────────────────────
    def add_dimension_sheets(metric, prefix=""):
        for dimension, label in _dimension_labels():
            rows = list(
                snapshot.breakdowns.filter(metric=metric, dimension=dimension)
                .select_related('snapshot').order_by('dimension_value')
            )
            if not rows:
                continue
            ws = wb.create_sheet((prefix + label)[:31])  # Excel sheet name limit
            ws.append(["Value", "Total servers", "Servers with issues", "Servers clean", "% with issues"])
            _xl_style_header_row(ws, styles)
            ws.freeze_panes = 'A2'
            for row in rows:
                ws.append([row.dimension_value, row.total_servers, row.servers_with_issues, row.servers_clean, row.percentage_with_issues])
                r = ws.max_row
                for col in (2, 3, 4):
                    ws.cell(row=r, column=col).alignment = styles['right']
                pct_cell = ws.cell(row=r, column=5)
                pct_cell.number_format = '0.00"%"'
                pct_cell.fill = _xl_severity_fill(row.percentage_with_issues, styles)
                pct_cell.alignment = styles['right']
            _xl_autosize(ws, [26, 16, 18, 14, 14])

    add_dimension_sheets(AnalysisSnapshotBreakdown.METRIC_MISSING_DATA)

    # ── Region x OS matrix — one sheet per metric ─────────────────────────
    def add_cross_sheet(metric, sheet_name):
        cross_matrix = _build_cross_matrix(snapshot, metric)
        if not (cross_matrix['regions'] and cross_matrix['buckets']):
            return
        severity_orange, severity_red = _recap_severity_thresholds()
        ws = wb.create_sheet(sheet_name[:31])
        ws.append(["Region"] + cross_matrix['buckets'])
        _xl_style_header_row(ws, styles)
        ws.freeze_panes = 'B2'
        for region in cross_matrix['regions']:
            row_cells = [region]
            pct_of_total = []
            for bucket in cross_matrix['buckets']:
                cell = cross_matrix['by_region'].get(region, {}).get(bucket)
                row_cells.append(cell.servers_with_issues if cell else 0)
                pct_of_total.append(cell.percentage_of_total if cell else None)
            ws.append(row_cells)
            r = ws.max_row
            ws.cell(row=r, column=1).font = styles['bold']
            for i, pct in enumerate(pct_of_total):
                col = 2 + i
                count_cell = ws.cell(row=r, column=col)
                count_cell.alignment = styles['right']
                if pct is not None:
                    count_cell.fill = _xl_recap_severity_fill(pct, severity_orange, severity_red, styles)
        _xl_autosize(ws, [16] + [14] * len(cross_matrix['buckets']))

    add_cross_sheet(AnalysisSnapshotBreakdown.METRIC_MISSING_DATA, "Region x OS")
    add_cross_sheet(AnalysisSnapshotBreakdown.METRIC_ALIVE_INCONSISTENT, "Alive - Region x OS")
    add_cross_sheet(AnalysisSnapshotBreakdown.METRIC_DEAD_INCONSISTENT, "Dead - Region x OS")

    # ── Recap table (missing_data + Alive/Dead + Pamela rows, all-regions aggregate) ───────
    recap_table = _build_recap_table(snapshot)
    _xl_add_recap_sheet(wb, styles, recap_table, "Recap")

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)

    response = HttpResponse(
        buffer.read(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="discrepancies_history_{snapshot.analysis_date:%Y%m%d}.xlsx"'
    return response


@login_required
def historic_breakdown_export_recap(request):
    # Lighter export than historic_breakdown_export: just the recap sheet, no per-dimension/
    # cross-tab sheets — for when management only wants the recap numbers, not the full workbook.

    from openpyxl import Workbook

    if not has_perm(request.user, 'discrepancies.access'):
        return JsonResponse({'error': 'Permission denied'}, status=403)

    date_param = request.GET.get('date', '').strip()
    snapshot_param = request.GET.get('snapshot', '').strip()
    snapshot, _ = _resolve_snapshot(date_param, snapshot_param)

    if not snapshot:
        return JsonResponse({'error': 'No analysis snapshot available'}, status=404)

    region_param = request.GET.get('region', '').strip()
    selected_region = region_param if region_param in _available_regions(snapshot) else ''

    styles = _xl_styles()
    wb = Workbook()
    wb.remove(wb.active)  # no per-dimension sheets here — don't leave a blank default one

    recap_table = _build_recap_table(snapshot, region=selected_region)
    _xl_add_recap_sheet(wb, styles, recap_table, "Recap")

    if not wb.sheetnames:
        return JsonResponse({'error': 'No recap data for this snapshot'}, status=404)

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)

    response = HttpResponse(
        buffer.read(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="discrepancies_recap_{snapshot.analysis_date:%Y%m%d}.xlsx"'
    return response


def trend_api_view(request):
    """
    API endpoint for retrieving trend data for a specific metric.
    Called via AJAX when user changes the metric selector.
    
    Query params:
        - metric: Field name from AnalysisSnapshot
        - days: Number of days to look back, or 'all' for no limit (default: 30)
    
    Returns:
        JSON with dates (labels) and values
    """
    
    metric = request.GET.get('metric', 'servers_with_issues')
    days_param = request.GET.get('days', '30')
    days = None if days_param == 'all' else int(days_param)

    data = get_trend_data(metric, days)
    
    return JsonResponse({
        'labels': data['dates'],
        'values': data['values'],
        'metric': metric
    })


def create_page_wrapper(object_list, source_page):
    # Create a unified page object wrapper
    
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


@login_required
def edit_annotation(request, hostname):
    annotation = DiscrepancyAnnotation.objects.filter(SERVER_ID=hostname).first()

    if request.method == 'GET':
        return JsonResponse({
            'hostname': hostname,
            'comment': annotation.comment if annotation else '',
            'assigned_to': annotation.assigned_to if annotation else '',
            'history': annotation.get_history_display() if annotation else [],
        })

    elif request.method == 'POST':
        comment = request.POST.get('comment', '').strip()
        assigned_to = request.POST.get('assigned_to', '').strip()

        if not annotation:
            annotation = DiscrepancyAnnotation(SERVER_ID=hostname)

        annotation.add_entry(comment, assigned_to, request.user)

        return JsonResponse({
            'success': True,
            'message': 'Annotation saved successfully',
            'comment': annotation.comment,
            'assigned_to': annotation.assigned_to,
            'history': annotation.get_history_display(),
            'updated_by': request.user.username,
            'updated_at': annotation.updated_at.strftime('%d/%m/%Y %H:%M')
        })

    return JsonResponse({'success': False, 'message': 'Invalid request method'}, status=400)


@login_required
def bulk_annotation(request):
    if request.method == "POST":
        try:
            query_param = request.POST.get('query')
            if not query_param:
                return JsonResponse({'status': 'error', 'message': 'Query string not provided'}, status=400)

            query_param = unquote(query_param)
            parsed_query = parse_qs(query_param)

            json_data = get_field_labels()

            # Build filter query from URL params
            servers_to_update = ServerDiscrepancy.objects.all()
            filters = {}
            for field_key, field_info in json_data['fields'].items():
                if 'inputname' in field_info:
                    filters[field_key] = parsed_query.get(field_info['inputname'], [''])[0].split(',')
            filters = {k: v for k, v in filters.items() if v != ['']}

            for key, value in filters.items():
                terms = value if isinstance(value, list) else [value]
                query = construct_query(key, terms)
                servers_to_update = servers_to_update.filter(query)

            total_updates = servers_to_update.count()
            if total_updates == 0:
                return JsonResponse({'status': 'warning', 'message': 'No servers to update with the given filters'}, status=200)

            bulk_comment = request.POST.get('bulk_comment', '')
            bulk_assigned_to = request.POST.get('bulk_assigned_to', '')

            def update_with_progress():
                batch_size = 50
                total_batches = (total_updates + batch_size - 1) // batch_size

                for i in range(total_batches):
                    batch_start = i * batch_size
                    batch_end = min((i + 1) * batch_size, total_updates)
                    batch = servers_to_update[batch_start:batch_end]

                    annotations = []
                    for server in batch:
                        annotation, created = DiscrepancyAnnotation.objects.get_or_create(SERVER_ID=server.SERVER_ID)
                        annotations.append(annotation)

                    for annotation in annotations:
                        annotation.add_entry(bulk_comment, bulk_assigned_to, request.user)

                    progress = ((i + 1) / total_batches) * 100
                    yield f"data: progress:{progress}|batch:{i + 1}\n\n"

            response = StreamingHttpResponse(update_with_progress(), content_type='text/event-stream')
            response['Cache-Control'] = 'no-cache'
            return response

        except Exception as e:
            return JsonResponse({'status': 'error', 'message': f"An unexpected error occurred: {e}"}, status=500)

    return JsonResponse({'status': 'error', 'message': 'Invalid Request Method'}, status=400)
    

@login_required
def chart_view(request):
    # Generate charts based on the filtered data
    
    json_data = get_field_labels()
    
    selected_fields = request.GET.getlist('fields')
    chart_types = request.GET.getlist('types')
    permanent_filter_selection = request.GET.get('permanentfilter')
    
    requestfilters = {}
    for key, value in request.GET.items():
        requestfilters[key] = value
    
    servers = get_filtered_servers(requestfilters, permanent_filter_selection)

    # Virtual fields: not DB columns, computed separately
    VIRTUAL_FIELDS = {'ANNOTATION', 'days_open'}
    db_fields = [f for f in selected_fields if f not in VIRTUAL_FIELDS]

    fields_to_extract = ['SERVER_ID'] + db_fields
    server_data = list(servers.values(*fields_to_extract).distinct())

    if 'ANNOTATION' in selected_fields:
        server_ids = list(servers.values_list('SERVER_ID', flat=True).distinct())
        annotation_map = {
            ann.SERVER_ID: ann.comment
            for ann in DiscrepancyAnnotation.objects.filter(SERVER_ID__in=server_ids)
        }
        for server in server_data:
            server['ANNOTATION'] = annotation_map.get(server['SERVER_ID'], '')

    if 'days_open' in selected_fields:
        # Compute raw days open from DiscrepancyTracking.oldest_first_seen
        server_ids = [s['SERVER_ID'] for s in server_data]
        today = timezone.now()
        tracking_map = {
            t['SERVER_ID']: (today - t['oldest_first_seen']).days
            for t in DiscrepancyTracking.objects.filter(SERVER_ID__in=server_ids).values('SERVER_ID', 'oldest_first_seen')
        }
        for server in server_data:
            days = tracking_map.get(server['SERVER_ID'])
            server['days_open'] = days if days is not None else 'Unknown'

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

    return generate_charts(
        request, server_data, json_data, selected_fields, chart_types, field_totals,
        hidden_filter_values={'alive_status_inconsistent': {'!ko'}, 'dead_status_inconsistent': {'!ko'}, 'missing_fields': {'!@'}},
    )
    

def get_filtered_servers(requestfilters, permanent_filter_selection):
    # Filters servers based on the provided criteria and applies a permanent filter if selected
    
    json_path = os.path.join(os.path.dirname(__file__), 'field_labels.json')
    with open(json_path, "r", encoding="utf-8") as f:
        field_labels = json.load(f)

    # Initialize filters dictionary
    filters = {}

    # Populate filters dictionary for the fields
    for field_name, field_properties in field_labels['fields'].items():
        input_name = field_properties.get('inputname')
        if input_name:
            filters[field_name] = requestfilters.get(input_name, None)

    # Get all servers and apply filters
    servers = ServerDiscrepancy.objects.all().order_by('SERVER_ID')
    # Remove all [''] added during the filters creation
    filters = { k: v for k, v in filters.items() if v not in ['', None] }

    for key, value in filters.items():
        if key in ('ANNOTATION', 'days_open'):
            continue
        if isinstance(value, str) and ',' in value:
            terms = value.split(',')
        else:
            terms = [value]
        query = construct_query(key, terms)
        servers = servers.filter(query)

    # any_inconsistency=KO -> OR between alive and dead inconsistency (virtual param)
    any_inc = requestfilters.get('any_inconsistency', '').strip().upper()
    if any_inc == "KO":
        servers = servers.filter(
            Q(alive_status_inconsistent__icontains=any_inc) | Q(dead_status_inconsistent__icontains=any_inc)
        )

    # Handle ANNOTATION filter: filter servers by annotation comment
    annotation_raw = requestfilters.get('annotation', '')
    if annotation_raw:
        ann_terms = [v for v in annotation_raw.split(',') if v]
        if ann_terms:
            matching_ids = DiscrepancyAnnotation.objects.filter(
                construct_query('comment', ann_terms)
            ).values_list('SERVER_ID', flat=True)
            servers = servers.filter(SERVER_ID__in=matching_ids)

    # Handle days_open filter: restrict to servers open for at least N days
    days_open_raw = requestfilters.get('days_open', '').strip()
    if days_open_raw.isdigit() and int(days_open_raw) > 0:
        cutoff = days_open_cutoff(int(days_open_raw))
        matching_ids = DiscrepancyTracking.objects.filter(
            oldest_first_seen__lte=cutoff
        ).values_list('SERVER_ID', flat=True)
        servers = servers.filter(SERVER_ID__in=matching_ids)
    
    # Apply the permanent filter, if selected
    json_path=os.path.join(os.path.dirname(__file__), 'field_labels.json')
    with open(json_path, "r", encoding="utf-8") as f:
        json_data=json.load(f)        

    #permanent_filter_query, permanent_filter_names, permanent_filter_attributes = create_permanent_filter_query(json_data, permanent_filter_selection)
    #if permanent_filter_query:
    #    servers = servers.filter(permanent_filter_query)

    excluded_names = set(ExcludedServer.objects.values_list('server_name', flat=True))
    if excluded_names:
        servers = servers.exclude(SERVER_ID__in=excluded_names)

    return servers


def _get_filtered_servers_for_export(requestfilters):
    # Build a filtered ServerDiscrepancy queryset from URL params dict (inputname → value)
    json_data = get_field_labels()
    all_servers = ServerDiscrepancy.objects.all()
    combined_filter_query = Q()

    for field_key, field_info in json_data['fields'].items():
        if field_key in ('days_open', 'ANNOTATION'):
            continue
        input_name = field_info.get('inputname')
        if not input_name:
            continue
        raw = requestfilters.get(input_name, '')
        values = [v for v in (raw.split(',') if isinstance(raw, str) else raw) if v]
        if values:
            combined_filter_query &= construct_query(field_key, values)

    if combined_filter_query:
        all_servers = all_servers.filter(combined_filter_query)
        
    excluded_names = set(ExcludedServer.objects.values_list('server_name', flat=True))
    if excluded_names:
        all_servers = all_servers.exclude(SERVER_ID__in=excluded_names)

    # any_inconsistency=KO -> OR between alive and dead inconsistency (virtual param)
    any_inc = requestfilters.get('any_inconsistency', '').strip().upper()
    if any_inc == "KO":
        all_servers = all_servers.filter(
            Q(alive_status_inconsistent__icontains=any_inc) | Q(dead_status_inconsistent__icontains=any_inc)
        )

    # days_open filter: restrict to servers with issues open for at least N days
    days_open_raw = requestfilters.get('days_open', '').strip()
    if days_open_raw.isdigit() and int(days_open_raw) > 0:
        cutoff = days_open_cutoff(int(days_open_raw))
        matching_ids = DiscrepancyTracking.objects.filter(
            oldest_first_seen__lte=cutoff
        ).values_list('SERVER_ID', flat=True)
        all_servers = all_servers.filter(SERVER_ID__in=matching_ids)

    # Apply sort order from URL params (same logic as server_view)
    sort_field = requestfilters.get('sort', 'SERVER_ID')
    sort_order = requestfilters.get('order', 'asc')

    if sort_field == 'days_open':
        oldest = DiscrepancyTracking.objects.filter(
            SERVER_ID=OuterRef('SERVER_ID')
        ).values('oldest_first_seen')[:1]
        all_servers = all_servers.annotate(oldest_issue=Subquery(oldest))
        order_expr = F('oldest_issue').desc(nulls_last=True) if sort_order == 'asc' else F('oldest_issue').asc(nulls_last=True)
    elif sort_field == 'ANNOTATION':
        order_expr = F('SERVER_ID').asc(nulls_last=True)
    else:
        valid_sort_fields = {k for k in json_data.get('fields', {}) if k not in ('days_open', 'ANNOTATION')}
        if sort_field not in valid_sort_fields:
            sort_field = 'SERVER_ID'
        order_expr = F(sort_field).asc(nulls_last=True) if sort_order == 'asc' else F(sort_field).desc(nulls_last=True)

    return all_servers.order_by(order_expr)
    

# Handles the export of server data to a specified file format (CSV or XLSX)
@login_required
def export_to_file(request, filetype):
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not authorized'}, status=405)

    filetype = filetype.lower()
    if filetype not in ['xlsx', 'csv']:
        return JsonResponse({'error': 'Invalid format type'}, status=400)

    data = json.loads(request.body)
    requestfilters = data.get('filters', {})
    columns = data.get('columns', [])

    servers = _get_filtered_servers_for_export(requestfilters)
    hostname_list = list(servers.values_list('SERVER_ID', flat=True))

    # Annotations
    annotations_dict = {}
    if hostname_list:
        annotations = DiscrepancyAnnotation.objects.filter(SERVER_ID__in=hostname_list)
        annotations_dict = {ann.SERVER_ID: ann for ann in annotations}

    # Days open via compute_days_open (handles oldest_first_seen + fallback)
    days_open_dict = {}
    if hostname_list:
        for t in DiscrepancyTracking.objects.filter(SERVER_ID__in=hostname_list):
            val = compute_days_open(t)
            if val != '':
                days_open_dict[t.SERVER_ID] = val

    os.makedirs(EXPORT_DIR, exist_ok=True)
    job_id = str(uuid.uuid4())
    filepath = os.path.join(EXPORT_DIR, f"{job_id}.{filetype}")

    def background_export():
        try:
            if filetype == 'xlsx':
                generate_excel(filepath, servers, annotations_dict, days_open_dict, columns)
            else:
                generate_csv(filepath, servers, annotations_dict, days_open_dict, columns)
        except Exception as e:
            print(f"Error during export: {e}")

    threading.Thread(target=background_export).start()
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

    from django.http import Http404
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
        

@login_required
def save_search(request):
    if request.method == 'POST':
        search_name = request.POST.get('search_name', '').strip()
        if len(search_name) > 25:
            return JsonResponse({'success': False, 'message': 'Search name must be 25 characters or fewer.'})
        profile = UserProfile.objects.get(user=request.user)
        if SavedSearch.objects.filter(user_profile=profile, name=search_name).exists():
            return JsonResponse({'success': False, 'message': 'A search with this name already exists.'})
        filters = request.POST.get('filters')
        if not filters:
            return JsonResponse({'success': False, 'message': 'Filters cannot be empty.'})
        try:
            search_params = json.loads(filters)
        except json.JSONDecodeError:
            return JsonResponse({'success': False, 'message': 'Invalid filter data.'})
        tags = json.loads(request.POST.get('tags', '[]'))
        SavedSearch.objects.create(
            user_profile=profile, name=search_name,
            filters=search_params, tags=tags, view=app_name
        )
        return redirect(request.META.get('HTTP_REFERER', '/'))
    return JsonResponse({'success': False, 'message': 'Invalid request method.'})


@login_required
def load_search(request, search_id):
    saved_search = SavedSearch.objects.get(id=search_id, user_profile__user=request.user)
    query_string = urlencode(saved_search.filters, doseq=True)
    return redirect(f'/{app_name}/servers/?{query_string}')


@login_required
def delete_search(request, search_id):
    saved_search = SavedSearch.objects.get(id=search_id, user_profile__user=request.user)
    saved_search.delete()
    return redirect(request.META.get('HTTP_REFERER', '/'))


# Display the logs_imports.html with the last 100 logs entries
def log_imports(request):

    # Get and sort the last entries of the table businesscontinuity_importstatus
    logs = ImportStatus.objects.order_by('-date_import')[:100]

    return render(request, f"{app_name}/logs_imports.html", {
        "logs": logs
    })


def exclusion_list_api(request):
    # GET  – return all excluded servers as JSON, with stale detection
    # POST – create entries (comma‑separated); validates against inventory

    if request.method == 'GET':
        from inventory.models import Server as InventoryServer

        exclusions = list(ExcludedServer.objects.all())
        excluded_names = [e.server_name for e in exclusions]
        upper_excluded = [name.upper() for name in excluded_names]

        inventory_qs = (
            InventoryServer.objects
            .annotate(_id_up=Upper('SERVER_ID'))
            .filter(_id_up__in=upper_excluded)
            .only('SERVER_ID', 'LIVE_STATUS', 'SNOW_STATUS')
        )
        server_map = {s.SERVER_ID.upper(): s for s in inventory_qs}
        data = []

        for e in exclusions:
            srv = server_map.get(e.server_name.upper())
            if srv is None:
                stale, stale_reason = True, 'not_found'
            elif str(srv.SNOW_STATUS or '').upper() in ('RETIRED', 'NON-OPERATIONAL') \
                    or str(srv.LIVE_STATUS or '').upper() not in ('ALIVE', 'LIVE'):
                stale, stale_reason = True, 'retired'
            else:
                stale, stale_reason = False, ''

            data.append({
                'id'            : e.id,
                'server_name'   : e.server_name,
                'reason'        : e.reason,
                'owner'         : e.owner,
                'exclusion_date': e.exclusion_date.strftime('%Y-%m-%d') if e.exclusion_date else '',
                'created_by'    : e.created_by,
                'created_at'    : e.created_at.strftime('%Y-%m-%d'),
                'stale'         : stale,
                'stale_reason'  : stale_reason,
            })

        return JsonResponse({'exclusions': data, 'count': len(data)})


    if request.method == 'POST':
        if not request.user.is_authenticated:
            return JsonResponse({'success': False,
                                 'message': 'Authentication required'}, status=401)

        server_names_raw = request.POST.get('server_names', '').strip()
        if not server_names_raw:
            return JsonResponse({'success': False,
                                 'message': 'Server name is required'}, status=400)

        server_names = [s.strip() for s in server_names_raw.split(',') if s.strip()]

        # This also gives us the list we will pass to the DB (upper‑cased)
        name_lookup = {s.upper(): s for s in server_names}
        upper_names = list(name_lookup.keys())          # ['SRV001', 'SRV002', 'FRAS000CFT96']

        from inventory.models import Server as InventoryServer

        existing_qs = (
            InventoryServer.objects
            .annotate(_id_up=Upper('SERVER_ID'))       # temporary column
            .filter(_id_up__in=upper_names)            # case‑insensitive IN
            .values_list('SERVER_ID', flat=True)      # returns the canonical DB value
        )

        existing_upper = {sid.upper() for sid in existing_qs}

        valid_names = [name_lookup[u] for u in upper_names if u in existing_upper]
        not_found   = [name_lookup[u] for u in upper_names if u not in existing_upper]

        if not valid_names:
            return JsonResponse({
                'success'   : False,
                'created'   : 0,
                'not_found' : not_found,
                'already_excluded' : [],
                'message'   : 'None of the provided servers were found in inventory.',
            }, status=400)

        # Detect which valid names are already in the exclusion list
        already_excl_qs  = ExcludedServer.objects.filter(server_name__in=[n.upper() for n in valid_names])
        already_excl_map = {e.server_name.upper(): e for e in already_excl_qs}
        already_excluded_info = [
            {'id': already_excl_map[n.upper()].id, 'server_name': n,
             'reason': already_excl_map[n.upper()].reason, 'owner': already_excl_map[n.upper()].owner}
            for n in valid_names if n.upper() in already_excl_map
        ]
        to_create = [n for n in valid_names if n.upper() not in already_excl_map]

        reason = request.POST.get('reason', '').strip()
        owner  = request.POST.get('owner', '').strip()
        exclusion_date_str = request.POST.get('exclusion_date', '').strip()
        exclusion_date = parse_date(exclusion_date_str) if exclusion_date_str else None
        created_by = request.user.username

        for name in to_create:
            ExcludedServer.objects.create(
                server_name=name.upper(),
                reason=reason,
                owner=owner,
                exclusion_date=exclusion_date,
                created_by=created_by,
            )

        return JsonResponse({
            'success'          : len(to_create) > 0,
            'created'          : len(to_create),
            'not_found'        : not_found,
            'already_excluded' : already_excluded_info,
        })

    # Anything else → 405 Method Not Allowed
    return JsonResponse({'success': False,
                         'message': 'Invalid method'}, status=405)


def exclusion_delete_api(request, pk):
    # DELETE a single excluded server by primary key
    if not request.user.is_authenticated:
        return JsonResponse({'success': False, 'message': 'Authentication required'}, status=401)
    if request.method != 'POST':
        return JsonResponse({'success': False, 'message': 'POST required'}, status=405)
    try:
        ExcludedServer.objects.get(pk=pk).delete()
        return JsonResponse({'success': True})
    except ExcludedServer.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'Not found'}, status=404)
        

def exclusion_update_api(request, pk):
    # Update reason/owner/date of an existing excluded server
    if not request.user.is_authenticated:
        return JsonResponse({'success': False, 'message': 'Authentication required'}, status=401)
    if request.method != 'POST':
        return JsonResponse({'success': False, 'message': 'POST required'}, status=405)
    try:
        excl = ExcludedServer.objects.get(pk=pk)
    except ExcludedServer.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'Not found'}, status=404)

    excl.reason = request.POST.get('reason', '').strip()
    excl.owner  = request.POST.get('owner', '').strip()
    exclusion_date_str = request.POST.get('exclusion_date', '').strip()
    excl.exclusion_date = parse_date(exclusion_date_str) if exclusion_date_str else None
    excl.save()
    return JsonResponse({'success': True})


def exclusion_export_csv(request):
    # Stream the full exclusions list as a CSV file
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="exclusions.csv"'
    writer = csv.writer(response)
    writer.writerow(['Server Name', 'Reason', 'Owner', 'Excluded Until', 'Created By', 'Created On'])
    for e in ExcludedServer.objects.all():
        writer.writerow([
            e.server_name,
            e.reason,
            e.owner,
            e.exclusion_date.strftime('%Y-%m-%d') if e.exclusion_date else '',
            e.created_by,
            e.created_at.strftime('%Y-%m-%d, %H:%M'),
        ])
    return response    
  

def exclusion_export_excel(request):
    # Export the full exclusions list as an Excel file with stale/expired highlights
    import io
    import datetime as dt
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    from inventory.models import Server as InventoryServer

    exclusions = list(ExcludedServer.objects.all())
    excluded_names = [e.server_name for e in exclusions]

    server_map = {}
    if excluded_names:
        server_map = {
            s.SERVER_ID: s
            for s in InventoryServer.objects.filter(SERVER_ID__in=excluded_names)
                                            .only('SERVER_ID', 'LIVE_STATUS', 'SNOW_STATUS')
        }

    today = dt.date.today()

    wb = Workbook()
    ws = wb.active
    ws.title = "Excluded Servers"
    ws.freeze_panes = 'A2'

    headers = ['Server Name', 'Reason', 'Owner', 'Excluded Until', 'Created By', 'Created On', 'Status']
    ws.append(headers)

    header_fill = PatternFill(start_color='A0826D', end_color='A0826D', fill_type='solid')
    thin_border = Border(bottom=Side(style='thin', color='D0C0B0'))
    for cell in ws[1]:
        cell.font = Font(bold=True, color='FFFFFF', size=10)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal='center', vertical='center')
        cell.border = thin_border
    ws.row_dimensions[1].height = 20

    fill_expired = PatternFill(start_color='FFE5C8', end_color='FFE5C8', fill_type='solid')
    fill_stale   = PatternFill(start_color='FDE8E8', end_color='FDE8E8', fill_type='solid')

    for e in exclusions:
        srv = server_map.get(e.server_name)
        if srv is None:
            status, stale = 'Not in inventory', True
        elif str(srv.SNOW_STATUS or '').upper() in ('RETIRED', 'NON-OPERATIONAL') \
                or str(srv.LIVE_STATUS or '').upper() not in ('ALIVE', 'LIVE'):
            status, stale = 'Retired / Non-operational', True
        else:
            status, stale = 'OK', False

        expired = bool(e.exclusion_date and e.exclusion_date < today)

        ws.append([
            e.server_name,
            e.reason,
            e.owner,
            e.exclusion_date.strftime('%Y-%m-%d') if e.exclusion_date else '',
            e.created_by,
            e.created_at.strftime('%Y-%m-%d, %H:%M'),
            status,
        ])

        if stale or expired:
            row_fill = fill_stale if stale else fill_expired
            for cell in ws[ws.max_row]:
                cell.fill = row_fill

    col_widths = [22, 35, 16, 16, 16, 20, 24]
    for i, width in enumerate(col_widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = width

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    response = HttpResponse(
        output.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = 'attachment; filename="exclusions.xlsx"'
    return response


@login_required
def dashboard_export_excel(request):
    # Export dashboard gauge data as Excel — one row per gauge
    import io
    import datetime as dt
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    config_path = os.path.join(os.path.dirname(__file__), 'discrepancies_dashboard.json')
    with open(config_path, 'r') as f:
        config = json.load(f)

    from inventory.models import Server as InventoryServer

    pf_name = request.GET.get('pf', '').strip()
    json_data = get_field_labels()
    permanent_filters = json_data.get('permanentfilters', {})
    fields_info = json_data.get('fields', {})
    inputname_to_field = {finfo.get('inputname', fname.lower()): fname
                          for fname, finfo in fields_info.items()}
                          
    excluded_names = set(ExcludedServer.objects.values_list('server_name', flat=True))

    _DASHBOARD_METRIC_FIELDS = {'alive_status_inconsistent', 'dead_status_inconsistent', 'terminated_subscription_inconsistent', 'missing_fields'}

    # Resolve filter_def — system permanent filter or ss: saved search
    filter_def = {}
    if pf_name and pf_name in permanent_filters:
        filter_def = permanent_filters[pf_name]
    elif pf_name and pf_name.startswith('ss:'):
        try:
            ss_id = int(pf_name[3:])
            ss = SavedSearch.objects.get(id=ss_id, user_profile__user=request.user)
            for inputname, value in ss.filters.items():
                field = inputname_to_field.get(inputname)
                if field and field not in _DASHBOARD_METRIC_FIELDS:
                    filter_def[field] = (
                        [v.strip() for v in value.split(',') if v.strip()]
                        if isinstance(value, str) else value
                    )
        except (ValueError, SavedSearch.DoesNotExist):
            pass
    elif pf_name and pf_name.startswith('multi:'):
        for part in pf_name[6:].split('|'):
            if ':' not in part:
                continue
            inputname, raw_values = part.split(':', 1)
            field = inputname_to_field.get(inputname)
            if field and field not in _DASHBOARD_METRIC_FIELDS:
                values = [v.strip() for v in raw_values.split(',') if v.strip()]
                if values:
                    filter_def[field] = values

    inv_field_names = {f.name for f in InventoryServer._meta.get_fields()}

    # Permanent filter Q
    inv_q = Q(INFRAVERSION__in=['IV1', 'IV2', 'IBM'])
    disc_q = Q()
    for field, values in filter_def.items():
        disc_q &= construct_query(field, values)
        if field in inv_field_names:
            inv_q &= construct_query(field, values)

    is_filtered = bool(filter_def)
    disc_base = ServerDiscrepancy.objects.filter(disc_q) if is_filtered else ServerDiscrepancy.objects.all()
    if excluded_names:
        disc_base = disc_base.exclude(SERVER_ID__in=excluded_names)

    days_open_str = request.GET.get('days_open', '').strip()
    if days_open_str.isdigit() and int(days_open_str) > 0:
        cutoff = days_open_cutoff(int(days_open_str))
        active_ids = DiscrepancyTracking.objects.filter(
            oldest_first_seen__lte=cutoff
        ).values_list('SERVER_ID', flat=True)
        disc_base = disc_base.filter(SERVER_ID__in=active_ids)

    base_eligible_q = Q(LIVE_STATUS='ALIVE', SNOW_STATUS='OPERATIONAL', INFRAVERSION__in=['IV1', 'IV2', 'IBM'])
    inv_eligible = InventoryServer.objects.filter(base_eligible_q & inv_q) if is_filtered else InventoryServer.objects.filter(base_eligible_q)

    if excluded_names:
        inv_eligible = inv_eligible.exclude(SERVER_ID__in=excluded_names)
    total_eligible = inv_eligible.values('SERVER_ID').distinct().count()
    total_physical = inv_eligible.filter(MACHINE_TYPE='PHYSICAL').values('SERVER_ID').distinct().count()

    # Population is total_eligible (active servers) + the inconsistencies themselves, NOT the
    # raw fleet count — same convention as dashboard_filter_api / AnalysisSnapshot.total_relevant_servers.
    inc_count = disc_base.filter(
        Q(alive_status_inconsistent='KO') | Q(dead_status_inconsistent='KO')
    ).count()
    total_all = total_eligible + inc_count

    METRIC_TO_FIELD = {
        'missing_live_status_count':       'LIVE_STATUS',
        'missing_osshortname_count':       'OSSHORTNAME',
        'missing_osfamily_count':          'OSFAMILY',
        'missing_snow_supportgroup_count': 'SNOW_SUPPORTGROUP',
        'missing_machine_type_count':      'MACHINE_TYPE',
        'missing_manufacturer_count':      'MANUFACTURER',
        'missing_country_count':           'COUNTRY',
        'missing_app_auid_value_count':    'APP_AUID_VALUE',
        'missing_app_name_value_count':    'APP_NAME_VALUE',
        'missing_region_count':            'REGION',
        'missing_city_count':              'CITY',
        'missing_infraversion_count':      'INFRAVERSION',
        'missing_ipaddress_count':         'IPADDRESS',
        'missing_snow_status_count':       'SNOW_STATUS',
        'missing_idrac_name_count':        'IDRAC_NAME',
        'missing_idrac_ip_count':          'IDRAC_IP',
    }

    # Build rows
    rows = []
    for widget in config['dashboard']['widgets']:
        wid   = widget['id']
        title = widget['title'].replace('\n', ' ')
        metric = widget.get('metric', '')
        physical_only = widget.get('physical_only', 'no') == 'yes'

        if widget['size'] == 'large':
            if wid == 'missing_data':
                issues = disc_base.filter(missing_fields__gt='').count()
                total  = total_eligible
            else:  # operational_inconsistencies
                issues = inc_count
                total = total_all
        else:
            if metric == 'alive_status_inconsistent_count':
                issues = disc_base.filter(alive_status_inconsistent='KO').count()
            elif metric == 'dead_status_inconsistent_count':
                issues = disc_base.filter(dead_status_inconsistent='KO').count()
            elif metric == 'terminated_subscription_inconsistent_count':
                issues = disc_base.filter(terminated_subscription_inconsistent='KO').count()
            else:
                field = METRIC_TO_FIELD.get(metric)
                issues = disc_base.filter(missing_fields__icontains=field).count() if field else 0
            total = total_physical if physical_only else total_eligible

        ok  = max(0, total - issues)
        pct = math.trunc((ok / total * 10000)) / 100 if total else 100
        rows.append((widget['size'], title, pct, ok, issues, total))

    # ── Build workbook ──────────────────────────────────────────────────────
    wb = Workbook()
    ws = wb.active
    ws.title = "Dashboard"
    ws.freeze_panes = 'A3'

    # Title row
    if pf_name and pf_name in permanent_filters:
        filter_label = pf_name
    elif pf_name and pf_name.startswith('ss:') and filter_def:
        try:
            ss_id = int(pf_name[3:])
            ss_obj = SavedSearch.objects.get(id=ss_id, user_profile__user=request.user)
            filter_label = ss_obj.name
        except (ValueError, SavedSearch.DoesNotExist):
            filter_label = 'All Servers'
    elif pf_name and pf_name.startswith('multi:') and filter_def:
        label_parts = []
        for part in pf_name[6:].split('|'):
            if ':' in part:
                label_parts.append(part.split(':', 1)[1].replace(',', ', '))
        filter_label = ' + '.join(label_parts) if label_parts else 'Multi-filter'
    else:
        filter_label = 'All Servers'

    ws.merge_cells('A1:F1')
    title_cell = ws['A1']
    title_cell.value = f"Server Data Quality Dashboard — {filter_label}  |  {dt.datetime.now().strftime('%Y-%m-%d %H:%M')}"
    title_cell.font = Font(bold=True, size=11, color='FFFFFF')
    title_cell.fill = PatternFill(start_color='A0826D', end_color='A0826D', fill_type='solid')
    title_cell.alignment = Alignment(horizontal='left', vertical='center', indent=1)
    ws.row_dimensions[1].height = 22

    # Header row
    headers = ['Title', '% OK', 'OK', 'Issues', 'Total']
    ws.append(headers)
    hdr_fill = PatternFill(start_color='D6C4BB', end_color='D6C4BB', fill_type='solid')
    for cell in ws[2]:
        cell.font = Font(bold=True, size=10)
        cell.fill = hdr_fill
        cell.alignment = Alignment(horizontal='center', vertical='center')
    ws['A2'].alignment = Alignment(horizontal='left', vertical='center')
    ws.row_dimensions[2].height = 18

    # Color fills based on thresholds
    fill_good     = PatternFill(start_color='D4EDDA', end_color='D4EDDA', fill_type='solid')
    fill_warning  = PatternFill(start_color='FFF3CD', end_color='FFF3CD', fill_type='solid')
    fill_critical = PatternFill(start_color='F8D7DA', end_color='F8D7DA', fill_type='solid')
    fill_large    = PatternFill(start_color='EDE5DF', end_color='EDE5DF', fill_type='solid')

    thin = Side(style='thin', color='D0C0B0')

    prev_size = None
    for size, title, pct, ok, issues, total in rows:
        # Blank separator row between large and small gauges
        if prev_size == 'large' and size == 'small':
            ws.append([''])
            ws.row_dimensions[ws.max_row].height = 8

        ws.append([title, pct / 100, ok, issues, total])
        row = ws[ws.max_row]

        # Row background
        if size == 'large':
            bg = fill_large
        elif pct == 100:
            bg = fill_good
        elif pct >= 95:
            bg = fill_warning
        else:
            bg = fill_critical

        for cell in row:
            cell.fill = bg
            cell.alignment = Alignment(vertical='center')
            cell.border = Border(bottom=thin)

        # Bold + larger font for large gauges
        font_size = 11 if size == 'large' else 10
        for cell in row:
            cell.font = Font(bold=(size == 'large'), size=font_size)

        # % column formatted as percentage
        row[1].number_format = '0.00%'
        row[1].alignment = Alignment(horizontal='center', vertical='center')
        for i in (2, 3, 4):
            row[i].alignment = Alignment(horizontal='right', vertical='center')

        ws.row_dimensions[ws.max_row].height = 18 if size == 'large' else 16
        prev_size = size

    # Column widths
    for col, width in zip('ABCDE', [36, 10, 10, 10, 10]):
        ws.column_dimensions[col].width = width

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    slug = filter_label.lower().replace(' ', '_')
    filename = f"dashboard_{slug}_{dt.datetime.now().strftime('%Y%m%d')}.xlsx"
    response = HttpResponse(
        output.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response
