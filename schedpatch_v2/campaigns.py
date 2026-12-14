"""Patching campaigns: configuration (campaigns_config.json), validation and wave date expansion."""
import datetime
import json
import os
from threading import Lock

CAMPAIGN_PERMISSION = 'schedpatch_v2.campaigns'

_config_cache = None
_config_mtime = 0
_config_lock = Lock()


def get_campaigns_config():
    """Return campaigns_config.json, cached until the file is modified."""
    global _config_cache, _config_mtime
    path = os.path.join(os.path.dirname(__file__), 'campaigns_config.json')
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return _config_cache or {}
    if _config_cache is not None and mtime == _config_mtime:
        return _config_cache
    with _config_lock:
        if _config_cache is None or mtime != _config_mtime:
            with open(path, encoding='utf-8') as f:
                _config_cache = json.load(f)
            _config_mtime = mtime
    return _config_cache


def year_choices(config, today=None):
    """Years offered for weekly waves: current year + calendar.years_ahead."""
    today = today or datetime.date.today()
    ahead = config.get('calendar', {}).get('years_ahead', 1)
    return list(range(today.year, today.year + ahead + 1))


def expand_wave_dates(periodicity, start_date, year):
    """Days a wave runs: the start date, repeated every week until Dec 31 of `year` for weekly waves."""
    if periodicity != 'weekly':
        return [start_date]
    end = datetime.date(year, 12, 31)
    dates = []
    current = start_date
    while current <= end:
        dates.append(current)
        current += datetime.timedelta(days=7)
    return dates


class CampaignError(ValueError):
    """Validation error, with a message meant for the user."""


def clean_campaign(data, config, allowed_values, today=None):
    """
    Validate one campaign posted by the modal and return it normalized.
    allowed_values: {criteria field: [values]} as offered by the form.
    """
    name = (data.get('name') or '').strip()
    if not name:
        raise CampaignError('Campaign name is required.')
    label = f'Campaign "{name}"'

    scope = data.get('scope')
    if scope not in config.get('scopes', {}):
        raise CampaignError(f'{label}: select a patching scope.')

    criteria = {}
    for field in config.get('criteria', {}):
        values = data.get('criteria', {}).get(field) or []
        if not isinstance(values, list):
            raise CampaignError(f'{label}: invalid value for {field}.')
        unknown = [v for v in values if v not in allowed_values.get(field, [])]
        if unknown:
            raise CampaignError(f'{label}: unknown {field} value(s): {", ".join(map(str, unknown))}.')
        criteria[field] = values

    years = year_choices(config, today)
    waves = []
    for raw in data.get('waves') or []:
        wave_name = (raw.get('name') or '').strip()
        if not wave_name:
            raise CampaignError(f'{label}: every wave needs a name.')
        periodicity = raw.get('periodicity')
        if periodicity not in ('weekly', 'specific'):
            raise CampaignError(f'{label}, wave "{wave_name}": select a periodicity.')
        try:
            start_date = datetime.date.fromisoformat(raw.get('start_date') or '')
        except ValueError:
            raise CampaignError(f'{label}, wave "{wave_name}": select a date.')
        if periodicity == 'weekly':
            try:
                year = int(raw.get('year'))
            except (TypeError, ValueError):
                raise CampaignError(f'{label}, wave "{wave_name}": select a year.')
            if year not in years or year < start_date.year:
                raise CampaignError(f'{label}, wave "{wave_name}": the year must be between '
                                    f'{max(start_date.year, years[0])} and {years[-1]}.')
        else:
            year = start_date.year
        waves.append({'name': wave_name, 'periodicity': periodicity, 'start_date': start_date, 'year': year})
    if not waves:
        raise CampaignError(f'{label}: add at least one wave.')

    return {
        'id': data.get('id'),
        'name': name,
        'scope': scope,
        'criteria': criteria,
        'change_number': (data.get('change_number') or '').strip().upper(),
        'waves': waves,
    }
