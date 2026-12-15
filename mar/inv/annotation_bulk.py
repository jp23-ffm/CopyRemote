"""Bulk edit / resolve / reopen / delete of annotation entries (annotations summary page)."""
import datetime

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import AnnotationBulkLog, AnnotationDeletedEntry, AnnotationEntry, sync_annotation_cache

CHUNK_SIZE = 500
OBSO_MODEL_FIELDS = ['obso_category', 'obso_product', 'obso_version', 'obso_eol_date', 'obso_target']
EDITABLE_FIELDS = ['type', 'servicenow', 'text'] + OBSO_MODEL_FIELDS


def parse_changes(params):
    """Read the fields ticked in the bulk edit form. Returns (changes, error); values are cleaned."""
    fields = [f for f in EDITABLE_FIELDS if params.get(f'change_{f}')]
    if not fields:
        return None, 'Select at least one field to change'
    changes = {f: (params.get(f) or '').strip() for f in fields}

    if 'type' in changes and changes['type'] not in AnnotationEntry.PREDEFINED_TYPES:
        return None, 'Select an annotation type'
    if changes.get('text') == '':
        return None, 'The annotation text is empty'
    if changes.get('obso_product') == '':
        return None, 'The product cannot be empty'
    if changes.get('obso_category') and changes['obso_category'] not in dict(AnnotationEntry.OBSO_CATEGORIES):
        return None, 'Invalid obsolescence category'
    if 'obso_eol_date' in changes:
        try:
            value = changes['obso_eol_date']
            changes['obso_eol_date'] = datetime.date.fromisoformat(value) if value else None
        except ValueError:
            return None, 'Invalid end of support date (expected YYYY-MM-DD)'

    for field, value in changes.items():
        max_length = AnnotationEntry._meta.get_field(field).max_length
        if max_length and isinstance(value, str) and len(value) > max_length:
            return None, f'{field}: {max_length} characters maximum'

    new_type = changes.get('type')
    if new_type and new_type != AnnotationEntry.TYPE_OBSO and any(f in changes for f in OBSO_MODEL_FIELDS):
        return None, f'The OBSO fields cannot be set together with the type {new_type}'
    return changes, None


def _edit_entry(entry, changes, username, now):
    """Apply the changes to one entry (unsaved). Returns False if the entry must be skipped."""
    final_type = changes.get('type', entry.type)
    is_obso = final_type == AnnotationEntry.TYPE_OBSO
    applicable = {f: v for f, v in changes.items() if is_obso or f not in OBSO_MODEL_FIELDS}
    if not applicable:
        return False  # only OBSO fields to change, on an entry that is not OBSO
    if is_obso and not applicable.get('obso_product', entry.obso_product):
        return False  # converted to OBSO without any product

    was_auto = entry.text_is_auto
    for field, value in applicable.items():
        setattr(entry, field, value)
    if is_obso and 'text' not in changes and (was_auto or not entry.text):
        entry.text = entry.obso_label()  # generated text follows the edited details
    if not is_obso:
        for field in OBSO_MODEL_FIELDS:
            setattr(entry, field, None if field == 'obso_eol_date' else '')
    entry.edited_by = username
    entry.edited_at = now
    return True


def _run_chunk(log, ids, changes, note):
    """Process one chunk; returns the number of entries really changed. Called inside a transaction."""
    now = timezone.now()
    entries = list(AnnotationEntry.objects.select_for_update().filter(id__in=ids))

    if log.action == AnnotationBulkLog.ACTION_EDIT:
        entries = [e for e in entries if _edit_entry(e, changes, log.username, now)]
        AnnotationEntry.objects.bulk_update(entries, EDITABLE_FIELDS + ['edited_by', 'edited_at'], batch_size=100)

    elif log.action in (AnnotationBulkLog.ACTION_RESOLVE, AnnotationBulkLog.ACTION_REOPEN):
        resolve = log.action == AnnotationBulkLog.ACTION_RESOLVE
        target = AnnotationEntry.STATUS_RESOLVED if resolve else AnnotationEntry.STATUS_OPEN
        entries = [e for e in entries if e.status != target]
        AnnotationEntry.objects.filter(id__in=[e.id for e in entries]).update(
            status=target,
            resolved_by=log.username if resolve else '',
            resolved_at=now if resolve else None,
            resolution_note=note if resolve else '',
        )

    elif log.action == AnnotationBulkLog.ACTION_DELETE:
        # The full content is kept in the log, in the same transaction as the delete
        AnnotationDeletedEntry.objects.bulk_create(
            [AnnotationDeletedEntry(log=log, SERVER_ID=e.SERVER_ID, data=e.to_history()) for e in entries],
            batch_size=200)
        AnnotationEntry.objects.filter(id__in=[e.id for e in entries]).delete()

    sync_annotation_cache(e.SERVER_ID for e in entries)
    return len(entries)


def run_bulk_action(log, entry_ids, changes=None, note=''):
    """Run the action of `log` on the entries, one transaction per chunk. Returns the number of entries changed.

    The progress is stored on the log row, in the transaction of the chunk: it always matches the data.

    If a chunk fails, the previous ones stay applied and log.count is the exact number of entries processed.
    """
    done = 0
    for start in range(0, len(entry_ids), CHUNK_SIZE):
        chunk = entry_ids[start:start + CHUNK_SIZE]
        with transaction.atomic():
            # Write first: on SQLite, a transaction that reads before writing fails if another one writes meanwhile
            AnnotationBulkLog.objects.filter(pk=log.pk).update(processed=F('processed') + len(chunk))
            changed = _run_chunk(log, chunk, changes, note)
            AnnotationBulkLog.objects.filter(pk=log.pk).update(count=F('count') + changed)
        done += changed
    return done
