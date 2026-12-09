"""
utils.py
--------
Shared utilities for the businesscontinuity app.
Place in: businesscontinuity/utils.py
"""

from accessrights.helpers import has_perm
from userapp.models import UserPermissions, UserProfile


def is_editor(request) -> bool:
    """
    Return True if the user has editor rights on businesscontinuity.

    Two sources checked — either one is sufficient:
      1. Django permission flag : 'businesscontinuity.edit'  (via has_perm)
      2. UserPermissions field  : businesscontinuity_allowedit

    This is the single source of truth for editor checks across all views.
    Matches the logic used in server_view().
    """
    if not request.user.is_authenticated:
        return False

    if has_perm(request.user, 'businesscontinuity.edit') or is_bc_admin(request.user):
        return True

    try:
        profile = UserProfile.objects.get(user=request.user)
        perms   = UserPermissions.objects.get(user_profile=profile)
        return bool(perms.businesscontinuity_allowedit)
    except (UserProfile.DoesNotExist, UserPermissions.DoesNotExist):
        return False


# ── Edit scopes ──────────────────────────────────────────────────────────────
# An editor can be limited to some datacenters (EditScope rows, managed by the BC admins).
# No row = full access, as before. BC admins always have full access.

SCOPE_LISTED_SERVERS = 20  # hostnames quoted in a refusal message


def is_bc_admin(user) -> bool:
    """True for the BC admins, who manage the edit scopes."""
    return has_perm(user, 'businesscontinuity.admin')


def editable_datacenters(user):
    """Return the datacenters the user may edit, or None for full access."""
    from .models import EditScope
    if not user or not user.is_authenticated or is_bc_admin(user):
        return None
    scope = set(EditScope.objects.filter(user=user).values_list('datacenter', flat=True))
    return scope or None


def out_of_scope_ids(datacenters, server_unique_ids):
    """
    Return the ServerUnique ids having at least one line outside the datacenters.
    A server spread over several datacenters is editable only if all its lines are in scope;
    a line without datacenter is out of scope. server_unique_ids: iterable or queryset of ids.
    """
    from .models import Server
    if datacenters is None:
        return set()
    return set(
        Server.objects.filter(server_unique_id__in=server_unique_ids)
        .exclude(DATACENTER__in=datacenters)
        .values_list('server_unique_id', flat=True)
        .distinct()
    )


def scope_refusal(datacenters, server_unique_ids):
    """Return the refusal message when some servers are out of the user's scope, else None."""
    from .models import ServerUnique
    outside = out_of_scope_ids(datacenters, server_unique_ids)
    if not outside:
        return None
    names = sorted(ServerUnique.objects.filter(id__in=outside).values_list('hostname', flat=True))
    shown = ', '.join(names[:SCOPE_LISTED_SERVERS]) + (', ...' if len(names) > SCOPE_LISTED_SERVERS else '')
    count = len(names)
    return (f"{count} server{'s' if count != 1 else ''} outside your edit scope "
            f"({', '.join(sorted(datacenters))}): {shown}. Nothing was changed. "
            "Add a datacenter filter to keep only your servers.")


def scope_label(datacenters) -> str:
    """Text shown next to the role: the datacenters, or nothing for full access."""
    return ', '.join(sorted(datacenters)) if datacenters else ''
