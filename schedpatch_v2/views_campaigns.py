"""Patching campaigns: calendar data for everyone, creation/edition/deletion for campaign admins."""
import datetime
import json

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods

from accessrights.helpers import has_perm
from .campaigns import CAMPAIGN_PERMISSION, CampaignError, clean_campaign, expand_wave_dates, get_campaigns_config
from .models import Campaign, Wave, WaveDate
from .views import distinct_values, get_field_labels, split_fields

MAX_CALENDAR_DAYS = 400


def _forbidden():
    return JsonResponse({'error': 'You are not allowed to manage patching campaigns.'}, status=403)


def _serialize(campaign):
    return {
        'id': campaign.id,
        'name': campaign.name,
        'scope': campaign.scope,
        'criteria': campaign.criteria,
        'change_number': campaign.change_number,
        'updated_at': campaign.updated_at.strftime('%Y-%m-%d %H:%M'),
        'updated_by': campaign.updated_by.username if campaign.updated_by else '',
        'waves': [{
            'name': w.name,
            'periodicity': w.periodicity,
            'start_date': w.start_date.isoformat(),
            'year': w.year,
            'nb_dates': len(w.dates.all()),
        } for w in campaign.waves.all()],
    }


@login_required
@require_http_methods(['GET'])
def calendar_data(request):
    """Waves running between start and end (inclusive), one event per day and wave."""
    try:
        start = datetime.date.fromisoformat(request.GET.get('start', ''))
        end = datetime.date.fromisoformat(request.GET.get('end', ''))
    except ValueError:
        return JsonResponse({'error': 'start and end must be YYYY-MM-DD dates'}, status=400)
    if end < start or (end - start).days > MAX_CALENDAR_DAYS:
        return JsonResponse({'error': 'Invalid date range'}, status=400)

    config = get_campaigns_config()
    criteria_labels = {f: info.get('label', f) for f, info in config.get('criteria', {}).items()}
    dates = (WaveDate.objects.filter(date__range=(start, end))
             .select_related('wave__campaign').order_by('date', 'wave__campaign__name', 'wave__name'))
    events = []
    for d in dates:
        wave, campaign = d.wave, d.wave.campaign
        events.append({
            'date': d.date.isoformat(),
            'scope': campaign.scope,
            'campaign_id': campaign.id,
            'campaign': campaign.name,
            'wave': wave.name,
            'periodicity': wave.get_periodicity_display(),
            'change_number': campaign.change_number,
            'criteria': {criteria_labels.get(f, f): v for f, v in campaign.criteria.items() if v},
        })
    return JsonResponse({'events': events})


@login_required
@require_http_methods(['GET'])
def campaign_list(request):
    """All campaigns, for the edition modal."""
    if not has_perm(request.user, CAMPAIGN_PERMISSION):
        return _forbidden()
    campaigns = Campaign.objects.select_related('updated_by').prefetch_related('waves__dates')
    return JsonResponse({'campaigns': [_serialize(c) for c in campaigns]})


@login_required
@require_http_methods(['POST'])
def campaign_save(request):
    """Create or update the campaigns posted by the modal, all or nothing."""
    if not has_perm(request.user, CAMPAIGN_PERMISSION):
        return _forbidden()
    try:
        payload = json.loads(request.body or b'{}')
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Invalid JSON'}, status=400)
    raw_campaigns = payload.get('campaigns') or []
    if not raw_campaigns:
        return JsonResponse({'error': 'Nothing to save.'}, status=400)

    config = get_campaigns_config()
    _, inv_fields = split_fields(get_field_labels())
    allowed = {f: distinct_values(f, inv_fields) for f in config.get('criteria', {})}
    try:
        cleaned = [clean_campaign(c, config, allowed) for c in raw_campaigns]
    except CampaignError as e:
        return JsonResponse({'error': str(e)}, status=400)

    saved = []
    with transaction.atomic():
        for data in cleaned:
            if data['id']:
                campaign = Campaign.objects.select_for_update().filter(pk=data['id']).first()
                if campaign is None:
                    return JsonResponse({'error': f'Campaign "{data["name"]}" no longer exists.'}, status=409)
                campaign.waves.all().delete()  # waves are rewritten from the form
            else:
                campaign = Campaign(created_by=request.user)
            campaign.name = data['name']
            campaign.scope = data['scope']
            campaign.criteria = data['criteria']
            campaign.change_number = data['change_number']
            campaign.updated_by = request.user
            campaign.save()
            for w in data['waves']:
                wave = Wave.objects.create(campaign=campaign, name=w['name'], periodicity=w['periodicity'],
                                           start_date=w['start_date'], year=w['year'])
                WaveDate.objects.bulk_create(
                    [WaveDate(wave=wave, date=d) for d in expand_wave_dates(w['periodicity'], w['start_date'], w['year'])]
                )
            saved.append(campaign.id)
    return JsonResponse({'saved': saved})


@login_required
@require_http_methods(['POST'])
def campaign_delete(request, campaign_id):
    if not has_perm(request.user, CAMPAIGN_PERMISSION):
        return _forbidden()
    deleted, _ = Campaign.objects.filter(pk=campaign_id).delete()
    if not deleted:
        return JsonResponse({'error': 'Campaign not found.'}, status=404)
    return JsonResponse({'deleted': campaign_id})
