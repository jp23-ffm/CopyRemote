"""Read-only check of the inventory date filters (_apply_char_date_filter) on the current database.

Run from the project root:
    python manage.py shell -c "exec(open('check_date_filter_pg.py', encoding='utf-8').read())"

For each date field of field_labels.json, compares the rows selected by the SQL filter with the same
filter computed in Python, and lists the value formats the filter does not understand.
"""
import re
from collections import Counter

from django.db import connection
from inventory.models import Server
from inventory.views import _apply_char_date_filter, get_field_labels

DMY = re.compile(r'^\d{2}\.\d{2}\.\d{4}$')
ISO_T = re.compile(r'^\d{4}-\d{2}-\d{2}T')


def to_iso(value):
    """Same parsing as the SQL CASE: dd.mm.yyyy or yyyy-mm-ddT..., anything else is ignored."""
    if value and DMY.match(value):
        return f'{value[6:10]}-{value[3:5]}-{value[0:2]}'
    if value and ISO_T.match(value):
        return value[:10]
    return None


def shape(value):
    if value is None:
        return 'NULL'
    return re.sub(r'\d', '9', value)[:30] or "''"


with connection.cursor() as cursor:
    print('vendor:', connection.vendor, '| server version:', connection.pg_version if connection.vendor == 'postgresql' else '-')
    if connection.vendor == 'postgresql':
        cursor.execute('SHOW standard_conforming_strings')
        print('standard_conforming_strings:', cursor.fetchone()[0])
        cursor.execute("SELECT datcollate FROM pg_database WHERE datname = current_database()")
        print('collation:', cursor.fetchone()[0])

date_fields = [k for k, v in get_field_labels()['fields'].items() if v.get('fieldtype') == 'date']
all_ok = True
for field in date_fields:
    # Compared as (SERVER_ID, value) multisets: does not rely on the id column
    rows = list(Server.objects.values_list('SERVER_ID', field))
    parsed = [(sid, value, to_iso(value)) for sid, value in rows]
    unknown = Counter(shape(value) for sid, value, iso in parsed if iso is None)
    known = sorted(iso for sid, value, iso in parsed if iso)
    print(f'\n== {field}: {len(rows)} rows, {len(known)} recognised dates'
          + (f' ({known[0]} .. {known[-1]})' if known else ''))
    if unknown:
        print('   not recognised (ignored by the filter):', unknown.most_common(8))

    if not known:
        continue
    middle = known[len(known) // 2]
    for lookup, bound in (('gte', middle), ('lte', middle), ('gte', known[0]), ('lte', known[-1])):
        sql_rows = Counter(_apply_char_date_filter(Server.objects.all(), field, lookup, bound).values_list('SERVER_ID', field))
        py_rows = Counter((sid, value) for sid, value, iso in parsed
                          if iso and (iso >= bound if lookup == 'gte' else iso <= bound))
        ok = sql_rows == py_rows
        all_ok &= ok
        print(f'   {lookup} {bound}: SQL {sum(sql_rows.values())} rows / expected {sum(py_rows.values())} -> {"OK" if ok else "MISMATCH"}')

print('\nRESULT:', 'all date filters match' if all_ok else 'MISMATCH found, see above')
