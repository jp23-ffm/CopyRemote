"""
scope_views.py
--------------
Edit Scopes page: the BC admins limit editors to some datacenters.
An editor without any scope keeps full access. BC admins always have full access.
Kept out of accessrights on purpose: BC admins are not Chimera admins.
"""

import json
import logging
from collections import defaultdict

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from accessrights.models import UserPermission
from userapp.models import UserPermissions

from .models import EditScope, EditScopeLog
from .utils import is_bc_admin
from .views import _import_datacenters

logger = logging.getLogger('businesscontinuity')

SCOPE_LOG_SHOWN = 50  # latest changes listed under the table


def _users_with_permission(codename):
    """Return the ids of the users holding an accessrights permission."""
    return set(UserPermission.objects.filter(permission__codename=codename).values_list('user_id', flat=True))


def _scope_rows():
    """
    Return one entry per user concerned by the scopes: BC editors (permission or AD group),
    BC admins, and users still holding a scope after losing their editor rights.
    """
    editor_ids = _users_with_permission('businesscontinuity.edit')
    admin_ids = _users_with_permission('businesscontinuity.admin')
    ad_ids = set(UserPermissions.objects.filter(businesscontinuity_allowedit=True)
                 .values_list('user_profile__user_id', flat=True))
    scopes = defaultdict(list)
    for user_id, datacenter in EditScope.objects.values_list('user_id', 'datacenter'):
        scopes[user_id].append(datacenter)

    rows = []
    users = get_user_model().objects.filter(id__in=editor_ids | admin_ids | ad_ids | set(scopes)).order_by('username')
    for user in users:
        sources = [label for label, ids in (('BC admin', admin_ids), ('Permission', editor_ids), ('AD group', ad_ids))
                   if user.id in ids]
        rows.append({
            'id': user.id,
            'username': user.username,
            'full_name': user.get_full_name(),
            'sources': sources,
            'is_admin': user.id in admin_ids,
            'is_editor': bool(sources),
            'scope': sorted(scopes.get(user.id, [])),
        })
    return rows


@login_required
def edit_scopes_view(request):
    """GET: the Edit Scopes page, for the BC admins only."""
    if not is_bc_admin(request.user):
        return redirect('businesscontinuity:server_view')
    rows = _scope_rows()
    # Datacenters configured for BC, plus any still held in a scope so it can be unticked
    datacenters = sorted(set(_import_datacenters()) | {dc for row in rows for dc in row['scope']})
    return render(request, 'businesscontinuity/edit_scopes.html', {
        'rows': rows,
        'datacenters': datacenters,
        'logs': EditScopeLog.objects.all()[:SCOPE_LOG_SHOWN],
    })


@login_required
@require_http_methods(["POST"])
def edit_scopes_save(request):
    """
    POST (JSON): {"user_id": 3, "datacenters": ["DC-TOKYO-01"]}. An empty list gives full access back.
    Replace the user's scope and log the change.
    """
    if not is_bc_admin(request.user):
        return JsonResponse({'error': 'Permission denied. BC admin role required.'}, status=403)
    try:
        data = json.loads(request.body)
        user_id = int(data.get('user_id'))
        requested = data.get('datacenters') or []
    except (json.JSONDecodeError, TypeError, ValueError):
        return JsonResponse({'error': 'Invalid request.'}, status=400)
    if not isinstance(requested, list) or not all(isinstance(dc, str) for dc in requested):
        return JsonResponse({'error': 'Invalid datacenter list.'}, status=400)

    target = get_user_model().objects.filter(id=user_id).first()
    if target is None:
        return JsonResponse({'error': 'Unknown user.'}, status=404)
    if is_bc_admin(target):
        return JsonResponse({'error': f'{target.username} is a BC admin and always has full access.'}, status=400)

    before = sorted(EditScope.objects.filter(user=target).values_list('datacenter', flat=True))
    after = sorted(set(requested))
    # A datacenter can be kept as it was, or chosen among those configured for BC
    unknown = set(after) - set(_import_datacenters()) - set(before)
    if unknown:
        return JsonResponse({'error': f"Datacenter not configured for BC: {', '.join(sorted(unknown))}."}, status=400)

    if after != before:
        with transaction.atomic():
            EditScope.objects.filter(user=target).delete()
            EditScope.objects.bulk_create([EditScope(user=target, datacenter=dc) for dc in after])
            EditScopeLog.objects.create(admin_username=request.user.username, target_username=target.username,
                                        before=before, after=after)
        logger.info(f"[Edit Scopes] {request.user.username} set {target.username}: "
                    f"{', '.join(before) or 'full access'} -> {', '.join(after) or 'full access'}")
    return JsonResponse({'status': 'ok', 'scope': after, 'changed': after != before})
