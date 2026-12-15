from django.conf import settings
from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
from django.utils.dateparse import parse_date

class Server(models.Model):
    APP_DESCRIPTION = models.CharField(max_length=100, null=True, blank=True)
    APP_MANAGER = models.CharField(max_length=100, null=True, blank=True)
    APP_CRITICALITY = models.CharField(max_length=100, null=True, blank=True)
    APP_ITCLUSTER = models.CharField(max_length=100, null=True, blank=True)
    APP_OWNERBUSINESSLINE = models.CharField(max_length=100, null=True, blank=True)
    APP_PRODUCTIONMANAGER = models.CharField(max_length=100, null=True, blank=True)
    APP_PRODUCTIONDOMAINMANAGER = models.CharField(max_length=100, null=True, blank=True)
    APP_VITALAPP = models.CharField(max_length=100, null=True, blank=True)
    APP_NAME_VALUE = models.CharField(max_length=100, null=True, blank=True)
    APP_SECPROFILE = models.CharField(max_length=100, null=True, blank=True)
    APP_BAMPLUS_MANAGER_EMAIL = models.CharField(max_length=100, null=True, blank=True)
    APP_BAMPLUS_EMAIL = models.CharField(max_length=100, null=True, blank=True)
    APP_BAMPLUS_BUSINESSLINEOWNER_EMAIL = models.CharField(max_length=100, null=True, blank=True)
    APP_BAMPLUS_DEVELOPMENTMANAGER_EMAIL = models.CharField(max_length=100, null=True, blank=True)
    APP_BAMPLUS_INFRASTRUCTUREMANAGER_EMAIL = models.CharField(max_length=100, null=True, blank=True)
    CAPSULE_PRODUCT = models.CharField(max_length=100, null=True, blank=True)
    ECOSYSTEM = models.CharField(max_length=100, null=True, blank=True)
    SUBSCRIPTION_OWNER = models.CharField(max_length=100, null=True, blank=True)
    SUBSCRIPTION_STATE = models.CharField(max_length=100, null=True, blank=True)
    APP_SUPPORTGROUP_EMAIL = models.CharField(max_length=100, null=True, blank=True)
    APP_SUPPORTGROUP_NAME = models.CharField(max_length=100, null=True, blank=True)
    OPENSTACK_LINKS = models.CharField(max_length=100, null=True, blank=True)
    OPENSTACK_HOST = models.CharField(max_length=100, null=True, blank=True)
    OPENSTACK_POWERSTATE = models.CharField(max_length=100, null=True, blank=True)
    REGION = models.CharField(max_length=100, null=True, blank=True)
    ASSETGEN_CABINET = models.CharField(max_length=100, null=True, blank=True)
    CITY = models.CharField(max_length=100, null=True, blank=True)
    COUNTRY = models.CharField(max_length=100, null=True, blank=True)
    DECOMREQ = models.CharField(max_length=100, null=True, blank=True)
    ENVIRONMENT = models.CharField(max_length=100, null=True, blank=True)
    FQDN = models.CharField(max_length=100, null=True, blank=True)
    INFRAVERSION = models.CharField(max_length=100, null=True, blank=True)
    IPADDRESS = models.CharField(max_length=100, null=True, blank=True)
    LIVE_STATUS = models.CharField(max_length=100, null=True, blank=True)
    MANUFACTURER = models.CharField(max_length=100, null=True, blank=True)
    MODEL = models.CharField(max_length=100, null=True, blank=True)
    VLAN = models.CharField(max_length=100, null=True, blank=True)
    NETMASK = models.CharField(max_length=100, null=True, blank=True)
    NETWORKID = models.CharField(max_length=100, null=True, blank=True)
    NETWORKNAME = models.CharField(max_length=100, null=True, blank=True)
    OS = models.CharField(max_length=100, null=True, blank=True)
    OSFAMILY = models.CharField(max_length=100, null=True, blank=True)
    OSFULLVERSION = models.CharField(max_length=100, null=True, blank=True)
    OSSHORTNAME = models.CharField(max_length=100, null=True, blank=True)
    PAAS_COMMENT = models.CharField(max_length=100, null=True, blank=True)
    PAAS_PHASE = models.CharField(max_length=100, null=True, blank=True)
    PAAS_REQUESTER = models.CharField(max_length=100, null=True, blank=True)
    PERIMETER = models.CharField(max_length=100, null=True, blank=True)
    PAMELA_PRODUCT = models.CharField(max_length=100, null=True, blank=True)
    PROVISIONNINGREQ = models.CharField(max_length=100, null=True, blank=True)
    SERIAL = models.CharField(max_length=100, null=True, blank=True)
    SNOW_STATUS = models.CharField(max_length=100, null=True, blank=True)
    SNOW_SUPPORTGROUP = models.CharField(max_length=100, null=True, blank=True)
    SUBPERIMETER = models.CharField(max_length=100, null=True, blank=True)
    VMTYPE = models.CharField(max_length=100, null=True, blank=True)
    SNOW_DATACENTER = models.CharField(max_length=100, null=True, blank=True)
    SERVER_ID = models.CharField(max_length=100, db_index=True)
    SERVER_IP = models.CharField(max_length=100, null=True, blank=True)
    MACHINE_TYPE = models.CharField(max_length=100, null=True, blank=True)
    SERVER_ORPHAN = models.CharField(max_length=100, null=True, blank=True)
    VPIC_CLUSTER = models.CharField(max_length=100, null=True, blank=True)
    VPIC_DATACENTER = models.CharField(max_length=100, null=True, blank=True)
    VPIC_DATASTORE = models.CharField(max_length=100, null=True, blank=True)
    VPIC_HOST = models.CharField(max_length=100, null=True, blank=True)
    VPIC_OWNER = models.CharField(max_length=100, null=True, blank=True)
    VPIC_POWERSTATE = models.CharField(max_length=100, null=True, blank=True)
    VPIC_RESOURCEPOOL = models.CharField(max_length=100, null=True, blank=True)
    VPIC_VCNAME = models.CharField(max_length=100, null=True, blank=True)
    VPIC_VMGROUPS = models.CharField(max_length=100, null=True, blank=True)
    OBSO_HW_ENDOFEXTENDEDDATE = models.CharField(max_length=100, null=True, blank=True)
    OBSO_HWPURCHASEDATE = models.CharField(max_length=100, null=True, blank=True)
    PARKPLACEENDON = models.CharField(max_length=100, null=True, blank=True)
    PARKPLACESTARTON = models.CharField(max_length=100, null=True, blank=True)
    PAMELA_DATACENTER = models.CharField(max_length=100, null=True, blank=True)
    ASSETGEN_ROOM = models.CharField(max_length=100, null=True, blank=True)
    TECHFAMILY = models.CharField(max_length=100, null=True, blank=True)
    SUBTECHFAMILY = models.CharField(max_length=100, null=True, blank=True)
    APP_ITCONTINUITYCRITICALITY = models.CharField(max_length=100, null=True, blank=True)
    SNOW_APPLICATION_VALUE = models.CharField(max_length=100, null=True, blank=True)
    SNOW_APPLICATION_AUID = models.CharField(max_length=100, null=True, blank=True)
    SNOW_APPLICATION_NAME = models.CharField(max_length=100, null=True, blank=True)
    PAMELA_VPIC_CLUSTER = models.CharField(max_length=110, null=True, blank=True)
    AFFINITY = models.CharField(max_length=110, null=True, blank=True)
    SHORT_ENVIRONMENT = models.CharField(max_length=110, null=True, blank=True)
    HYPERVISOR = models.CharField(max_length=110, null=True, blank=True)
    OPENSTACK_INFRA = models.CharField(max_length=110, null=True, blank=True)
    RAM = models.CharField(max_length=100, null=True, blank=True)
    DISK = models.CharField(max_length=100, null=True, blank=True)
    CPU = models.CharField(max_length=100, null=True, blank=True)
    IDRAC_NAME = models.CharField(max_length=100, null=True, blank=True)
    IDRAC_IP = models.CharField(max_length=100, null=True, blank=True)
    SUBSCRIPTION_ID = models.CharField(max_length=100, null=True, blank=True)
    APP_AUID_VALUE = models.CharField(max_length=100, null=True, blank=True)
    DOMAIN = models.CharField(max_length=100, null=True, blank=True)
    PAMELA_ADDM_LASTSEEN = models.CharField(max_length=100, null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=['SERVER_ID']),
            models.Index(fields=['OSSHORTNAME']),
            models.Index(fields=['SERIAL']),
            models.Index(fields=['MODEL']),
            models.Index(fields=['PAMELA_PRODUCT']),
            models.Index(fields=['SNOW_DATACENTER']),
            models.Index(fields=['ENVIRONMENT']),
            models.Index(fields=['REGION']),
            models.Index(fields=['PAMELA_DATACENTER']),
            models.Index(fields=['SNOW_STATUS']),
            models.Index(fields=['SERVER_ID', 'APP_NAME_VALUE']),
        ]

    def __str__(self):
        return self.SERVER_ID
      

class ServerStaging(models.Model):
    APP_DESCRIPTION = models.CharField(max_length=100, null=True, blank=True)
    APP_MANAGER = models.CharField(max_length=100, null=True, blank=True)
    APP_CRITICALITY = models.CharField(max_length=100, null=True, blank=True)
    APP_ITCLUSTER = models.CharField(max_length=100, null=True, blank=True)
    APP_OWNERBUSINESSLINE = models.CharField(max_length=100, null=True, blank=True)
    APP_PRODUCTIONMANAGER = models.CharField(max_length=100, null=True, blank=True)
    APP_PRODUCTIONDOMAINMANAGER = models.CharField(max_length=100, null=True, blank=True)
    APP_VITALAPP = models.CharField(max_length=100, null=True, blank=True)
    APP_NAME_VALUE = models.CharField(max_length=100, null=True, blank=True)
    APP_SECPROFILE = models.CharField(max_length=100, null=True, blank=True)
    APP_BAMPLUS_MANAGER_EMAIL = models.CharField(max_length=100, null=True, blank=True)
    APP_BAMPLUS_EMAIL = models.CharField(max_length=100, null=True, blank=True)
    APP_BAMPLUS_BUSINESSLINEOWNER_EMAIL = models.CharField(max_length=100, null=True, blank=True)
    APP_BAMPLUS_DEVELOPMENTMANAGER_EMAIL = models.CharField(max_length=100, null=True, blank=True)
    APP_BAMPLUS_INFRASTRUCTUREMANAGER_EMAIL = models.CharField(max_length=100, null=True, blank=True)
    CAPSULE_PRODUCT = models.CharField(max_length=100, null=True, blank=True)
    ECOSYSTEM = models.CharField(max_length=100, null=True, blank=True)
    SUBSCRIPTION_OWNER = models.CharField(max_length=100, null=True, blank=True)
    SUBSCRIPTION_STATE = models.CharField(max_length=100, null=True, blank=True)
    APP_SUPPORTGROUP_EMAIL = models.CharField(max_length=100, null=True, blank=True)
    APP_SUPPORTGROUP_NAME = models.CharField(max_length=100, null=True, blank=True)
    OPENSTACK_LINKS = models.CharField(max_length=100, null=True, blank=True)
    OPENSTACK_HOST = models.CharField(max_length=100, null=True, blank=True)
    OPENSTACK_POWERSTATE = models.CharField(max_length=100, null=True, blank=True)
    REGION = models.CharField(max_length=100, null=True, blank=True)
    ASSETGEN_CABINET = models.CharField(max_length=100, null=True, blank=True)
    CITY = models.CharField(max_length=100, null=True, blank=True)
    COUNTRY = models.CharField(max_length=100, null=True, blank=True)
    DECOMREQ = models.CharField(max_length=100, null=True, blank=True)
    ENVIRONMENT = models.CharField(max_length=100, null=True, blank=True)
    FQDN = models.CharField(max_length=100, null=True, blank=True)
    INFRAVERSION = models.CharField(max_length=100, null=True, blank=True)
    IPADDRESS = models.CharField(max_length=100, null=True, blank=True)
    LIVE_STATUS = models.CharField(max_length=100, null=True, blank=True)
    MANUFACTURER = models.CharField(max_length=100, null=True, blank=True)
    MODEL = models.CharField(max_length=100, null=True, blank=True)
    VLAN = models.CharField(max_length=100, null=True, blank=True)
    NETMASK = models.CharField(max_length=100, null=True, blank=True)
    NETWORKID = models.CharField(max_length=100, null=True, blank=True)
    NETWORKNAME = models.CharField(max_length=100, null=True, blank=True)
    OS = models.CharField(max_length=100, null=True, blank=True)
    OSFAMILY = models.CharField(max_length=100, null=True, blank=True)
    OSFULLVERSION = models.CharField(max_length=100, null=True, blank=True)
    OSSHORTNAME = models.CharField(max_length=100, null=True, blank=True)
    PAAS_COMMENT = models.CharField(max_length=100, null=True, blank=True)
    PAAS_PHASE = models.CharField(max_length=100, null=True, blank=True)
    PAAS_REQUESTER = models.CharField(max_length=100, null=True, blank=True)
    PERIMETER = models.CharField(max_length=100, null=True, blank=True)
    PAMELA_PRODUCT = models.CharField(max_length=100, null=True, blank=True)
    PROVISIONNINGREQ = models.CharField(max_length=100, null=True, blank=True)
    SERIAL = models.CharField(max_length=100, null=True, blank=True)
    SNOW_STATUS = models.CharField(max_length=100, null=True, blank=True)
    SNOW_SUPPORTGROUP = models.CharField(max_length=100, null=True, blank=True)
    SUBPERIMETER = models.CharField(max_length=100, null=True, blank=True)
    VMTYPE = models.CharField(max_length=100, null=True, blank=True)
    SNOW_DATACENTER = models.CharField(max_length=100, null=True, blank=True)
    SERVER_ID = models.CharField(max_length=100, db_index=True)
    SERVER_IP = models.CharField(max_length=100, null=True, blank=True)
    MACHINE_TYPE = models.CharField(max_length=100, null=True, blank=True)
    SERVER_ORPHAN = models.CharField(max_length=100, null=True, blank=True)
    VPIC_CLUSTER = models.CharField(max_length=100, null=True, blank=True)
    VPIC_DATACENTER = models.CharField(max_length=100, null=True, blank=True)
    VPIC_DATASTORE = models.CharField(max_length=100, null=True, blank=True)
    VPIC_HOST = models.CharField(max_length=100, null=True, blank=True)
    VPIC_OWNER = models.CharField(max_length=100, null=True, blank=True)
    VPIC_POWERSTATE = models.CharField(max_length=100, null=True, blank=True)
    VPIC_RESOURCEPOOL = models.CharField(max_length=100, null=True, blank=True)
    VPIC_VCNAME = models.CharField(max_length=100, null=True, blank=True)
    VPIC_VMGROUPS = models.CharField(max_length=100, null=True, blank=True)
    OBSO_HW_ENDOFEXTENDEDDATE = models.CharField(max_length=100, null=True, blank=True)
    OBSO_HWPURCHASEDATE = models.CharField(max_length=100, null=True, blank=True)
    PARKPLACEENDON = models.CharField(max_length=100, null=True, blank=True)
    PARKPLACESTARTON = models.CharField(max_length=100, null=True, blank=True)
    PAMELA_DATACENTER = models.CharField(max_length=100, null=True, blank=True)
    ASSETGEN_ROOM = models.CharField(max_length=100, null=True, blank=True)
    TECHFAMILY = models.CharField(max_length=100, null=True, blank=True)
    SUBTECHFAMILY = models.CharField(max_length=100, null=True, blank=True)
    APP_ITCONTINUITYCRITICALITY = models.CharField(max_length=100, null=True, blank=True)
    SNOW_APPLICATION_VALUE = models.CharField(max_length=100, null=True, blank=True)
    SNOW_APPLICATION_AUID = models.CharField(max_length=100, null=True, blank=True)
    SNOW_APPLICATION_NAME = models.CharField(max_length=100, null=True, blank=True)
    PAMELA_VPIC_CLUSTER = models.CharField(max_length=110, null=True, blank=True)
    AFFINITY = models.CharField(max_length=110, null=True, blank=True)
    SHORT_ENVIRONMENT = models.CharField(max_length=110, null=True, blank=True)
    HYPERVISOR = models.CharField(max_length=110, null=True, blank=True)
    OPENSTACK_INFRA = models.CharField(max_length=110, null=True, blank=True)
    RAM = models.CharField(max_length=100, null=True, blank=True)
    DISK = models.CharField(max_length=100, null=True, blank=True)
    CPU = models.CharField(max_length=100, null=True, blank=True)
    IDRAC_NAME = models.CharField(max_length=100, null=True, blank=True)
    IDRAC_IP = models.CharField(max_length=100, null=True, blank=True)
    SUBSCRIPTION_ID = models.CharField(max_length=100, null=True, blank=True)
    APP_AUID_VALUE = models.CharField(max_length=100, null=True, blank=True)
    DOMAIN = models.CharField(max_length=100, null=True, blank=True)
    PAMELA_ADDM_LASTSEEN = models.CharField(max_length=100, null=True, blank=True)

    class Meta:
        managed = False


class ServerGroupSummary(models.Model):

    # Pre-calculated table to optimize grouped display. Recalculated on each data import.

    SERVER_ID = models.CharField(max_length=255, unique=True, db_index=True)
    total_instances = models.PositiveIntegerField()
    constant_fields = models.JSONField(default=dict)  # Constant fields (JSON): {field_name: value}
    variable_fields = models.JSONField(default=dict)  # Variable fields (JSON): {field_name: {"count": 3, "preview": "val1 | val2 | val3"}}
    last_updated = models.DateTimeField(auto_now=True)
    
    @property
    def servers(self):
        return Server.objects.filter(hostname=self.SERVER_ID)  # All servers
        
    class Meta:
        indexes = [
            models.Index(fields=['total_instances']),
            models.Index(fields=['SERVER_ID', 'total_instances']),
        ]
        verbose_name = "Server Group Summary"
        verbose_name_plural = "Server Group Summaries"        
    

class ServerGroupSummaryStaging(models.Model):

    # Pre-calculated table to optimize grouped display. Recalculated on each data import.

    SERVER_ID = models.CharField(max_length=255, unique=True, db_index=True)
    total_instances = models.PositiveIntegerField()
    constant_fields = models.JSONField(default=dict)  # Constant fields (JSON): {field_name: value}
    variable_fields = models.JSONField(default=dict)  # Variable fields (JSON): {field_name: {"count": 3, "preview": "val1 | val2 | val3"}}
    last_updated = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False


class ServerAnnotation(models.Model):
    SERVER_ID = models.CharField(max_length=255, unique=True, db_index=True)
    notes = models.TextField(blank=True, help_text="Current annotation")
    type = models.CharField(max_length=50, null=True, blank=True, help_text="Type of annotation")
    servicenow = models.CharField(max_length=255, blank=True, help_text="ServiceNow RITM number")
    history = models.JSONField(default=list, help_text="Historical entries")
    updated_at = models.DateTimeField(auto_now=True)

    # notes/type/servicenow/history are a cache rebuilt from AnnotationEntry rows
    # (see sync_annotation_cache): AnnotationEntry is the source of truth.

    def add_entry(self, text, user, annotation_type, servicenow, obso=None):
        """Create an AnnotationEntry for this server and refresh this cache row."""
        entry = AnnotationEntry.create_for(self.SERVER_ID, text, user, annotation_type, servicenow, obso)
        sync_annotation_cache([self.SERVER_ID])
        if self.pk is None:  # the cache row was created by the sync
            self.pk = ServerAnnotation.objects.only('pk').get(SERVER_ID=self.SERVER_ID).pk
        self.refresh_from_db()
        return entry

    def get_history_display(self):
        if not self.history:
            return []

        normalized = [{**entry, 'status': entry.get('status', 'open')} for entry in self.history]
        return sorted(normalized, key=lambda x: (x['date'], x.get('id') or 0), reverse=True)

    def get_badges(self):
        """Counters for the annotation column: open (non-OBSO), open OBSO still supported, open OBSO past EOL, resolved."""
        today = timezone.localdate().isoformat()
        badges = {'open': 0, 'obso': 0, 'obso_expired': 0, 'resolved': 0}
        for entry in self.history or []:
            if entry.get('status', 'open') != 'open':
                badges['resolved'] += 1
            elif entry.get('type') == AnnotationEntry.TYPE_OBSO:
                eol = (entry.get('obso') or {}).get('eol_date')
                badges['obso_expired' if eol and eol < today else 'obso'] += 1
            else:
                badges['open'] += 1
        return badges

    def get_open_count(self):
        return sum(1 for entry in (self.history or []) if entry.get('status', 'open') == 'open')

    def get_last_open_entry(self):
        open_entries = [e for e in (self.history or []) if e.get('status', 'open') == 'open']
        if not open_entries:
            return None
        return sorted(open_entries, key=lambda x: x['date'], reverse=True)[0]

    def __str__(self):
        return f"{self.SERVER_ID} - {self.notes[:50] if self.notes else 'No annotation'}"

    class Meta:
        ordering = ['SERVER_ID']
        verbose_name = "Server Annotation"
        verbose_name_plural = "Server Annotations"
        
        indexes = [
            models.Index(fields=['type']),
            models.Index(fields=['updated_at']),
            models.Index(fields=['SERVER_ID', 'type']),
        ]


class AnnotationEntry(models.Model):
    """One annotation on a server (open or resolved). Source of truth for annotations."""

    STATUS_OPEN = 'open'
    STATUS_RESOLVED = 'resolved'
    STATUS_CHOICES = [(STATUS_OPEN, 'Open'), (STATUS_RESOLVED, 'Resolved')]

    TYPE_OBSO = 'OBSO'
    TYPE_OTHER = 'OTHER'
    PREDEFINED_TYPES = ['ERROR', 'INFO', 'WARNING', TYPE_OBSO, TYPE_OTHER]

    OBSO_CATEGORIES = [
        ('OS', 'OS'),
        ('SOFTWARE', 'Software'),
        ('DATABASE', 'Database'),
        ('MIDDLEWARE', 'Middleware'),
        ('HARDWARE', 'Hardware'),
        ('FIRMWARE', 'Firmware'),
    ]
    OBSO_FIELDS = ['category', 'product', 'version', 'eol_date', 'target']

    SERVER_ID = models.CharField(max_length=255, db_index=True)
    type = models.CharField(max_length=50, blank=True, default='')
    text = models.TextField(blank=True, default='')
    servicenow = models.CharField(max_length=255, blank=True, default='')
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_OPEN)
    # Usernames, not FKs: legacy history entries only stored the username
    created_by = models.CharField(max_length=150, blank=True, default='')
    created_at = models.DateTimeField(default=timezone.now)
    resolved_by = models.CharField(max_length=150, blank=True, default='')
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolution_note = models.TextField(blank=True, default='', help_text="Optional comment given when resolving")
    edited_by = models.CharField(max_length=150, blank=True, default='')
    edited_at = models.DateTimeField(null=True, blank=True)

    # OBSO-only fields (obsolescence of an OS, software, database...)
    obso_category = models.CharField(max_length=20, choices=OBSO_CATEGORIES, blank=True, default='')
    obso_product = models.CharField(max_length=255, blank=True, default='')
    obso_version = models.CharField(max_length=100, blank=True, default='')
    obso_eol_date = models.DateField(null=True, blank=True, help_text="End of support / end of life")
    obso_target = models.CharField(max_length=255, blank=True, default='', help_text="Target version / remediation")

    class Meta:
        ordering = ['-created_at', '-id']
        verbose_name = "Annotation Entry"
        verbose_name_plural = "Annotation Entries"
        indexes = [
            models.Index(fields=['SERVER_ID', 'status']),
            models.Index(fields=['type', 'status']),
            models.Index(fields=['created_at']),
            models.Index(fields=['obso_eol_date']),
        ]

    def __str__(self):
        return f"{self.SERVER_ID} [{self.type}] {self.text[:50]}"

    @property
    def is_obso(self):
        return self.type == self.TYPE_OBSO

    @property
    def text_is_auto(self):
        """True for an OBSO entry whose text was generated from its details (shown once, as details)."""
        return self.is_obso and self.text == self.obso_label()

    @property
    def is_eol_passed(self):
        return bool(self.obso_eol_date and self.obso_eol_date < timezone.localdate())

    @classmethod
    def normalize_type(cls, annotation_type, text):
        """Map a free type (API, CSV, legacy custom type) to OTHER, keeping it as a text prefix."""
        annotation_type = (annotation_type or '').strip()
        text = (text or '').strip()
        if annotation_type.upper() in cls.PREDEFINED_TYPES:
            return annotation_type.upper(), text
        if annotation_type:
            return cls.TYPE_OTHER, f"[{annotation_type}] {text}".strip()
        return '', text

    @classmethod
    def build(cls, server_id, text, username, annotation_type, servicenow, obso=None, created_at=None):
        """Unsaved entry; obso is a dict with OBSO_FIELDS keys (ignored unless type is OBSO)."""
        annotation_type, text = cls.normalize_type(annotation_type, text)
        entry = cls(
            SERVER_ID=server_id,
            type=annotation_type,
            text=text,
            servicenow=(servicenow or '').strip(),
            created_by=username or 'Unknown',
            created_at=created_at or timezone.now(),
        )
        if annotation_type == cls.TYPE_OBSO and obso:
            entry.obso_category = obso.get('category') or ''
            entry.obso_product = (obso.get('product') or '').strip()[:255]
            entry.obso_version = (obso.get('version') or '').strip()[:100]
            eol = obso.get('eol_date') or None
            entry.obso_eol_date = parse_date(eol) if isinstance(eol, str) else eol
            entry.obso_target = (obso.get('target') or '').strip()[:255]
            if not entry.text:
                entry.text = entry.obso_label()
        return entry

    @classmethod
    def create_for(cls, server_id, text, user, annotation_type, servicenow, obso=None):
        username = user.username if user else 'Unknown'
        entry = cls.build(server_id, text, username, annotation_type, servicenow, obso)
        entry.save()
        return entry

    def obso_label(self):
        """Short human label, e.g. 'OS Windows Server 2012 R2 (EOL 2023-10-10)'."""
        parts = [self.get_obso_category_display() if self.obso_category else '',
                 self.obso_product, self.obso_version]
        label = ' '.join(p for p in parts if p)
        if self.obso_eol_date:
            label += f" (EOL {self.obso_eol_date.isoformat()})"
        return label.strip()

    def set_status(self, status, user=None, note=''):
        """Resolve (with an optional comment) or reopen; returns False if the status was already the requested one."""
        if status not in (self.STATUS_OPEN, self.STATUS_RESOLVED) or self.status == status:
            return False
        self.status = status
        if status == self.STATUS_RESOLVED:
            self.resolved_by = user.username if user else 'Unknown'
            self.resolved_at = timezone.now()
            self.resolution_note = (note or '').strip()
        else:
            self.resolved_by = ''
            self.resolved_at = None
            self.resolution_note = ''
        self.save(update_fields=['status', 'resolved_by', 'resolved_at', 'resolution_note'])
        sync_annotation_cache([self.SERVER_ID])
        return True

    def apply_edit(self, text, user, annotation_type, servicenow, obso=None, resolution_note=None):
        """Edit type/text/RITM/OBSO details (and the resolution comment of a resolved entry), then sync the cache."""
        edited = self.build(self.SERVER_ID, text, self.created_by, annotation_type, servicenow, obso)
        self.type, self.text, self.servicenow = edited.type, edited.text, edited.servicenow
        for field in ('obso_category', 'obso_product', 'obso_version', 'obso_eol_date', 'obso_target'):
            setattr(self, field, getattr(edited, field))  # cleared when the type is no longer OBSO
        if resolution_note is not None and self.status == self.STATUS_RESOLVED:
            self.resolution_note = resolution_note.strip()
        self.edited_by = user.username if user else 'Unknown'
        self.edited_at = timezone.now()
        self.save()
        sync_annotation_cache([self.SERVER_ID])

    def to_history(self):
        """Entry as stored in the ServerAnnotation.history cache (legacy keys kept for the API)."""
        data = {
            'id': self.id,
            'text': self.text,
            'user': self.created_by,
            'date': self.created_at.isoformat(),
            'type': self.type,
            'servicenow': self.servicenow,
            'status': self.status,
            'resolved_by': self.resolved_by,
            'resolved_at': self.resolved_at.isoformat() if self.resolved_at else '',
            'resolution_note': self.resolution_note,
            'edited_by': self.edited_by,
            'edited_at': self.edited_at.isoformat() if self.edited_at else '',
        }
        if self.is_obso:
            data['obso'] = {
                'category': self.obso_category,
                'product': self.obso_product,
                'version': self.obso_version,
                'eol_date': self.obso_eol_date.isoformat() if self.obso_eol_date else '',
                'target': self.obso_target,
            }
            data['text_is_auto'] = self.text_is_auto  # the modal then shows the details only
        return data


def sync_annotation_cache(server_ids, chunk_size=500):
    """Rebuild ServerAnnotation notes/type/servicenow/history from AnnotationEntry rows.

    notes/type/servicenow reflect the most recent entry (whatever its status), as before.
    """
    server_ids = list({sid for sid in server_ids if sid})
    now = timezone.now()
    for i in range(0, len(server_ids), chunk_size):
        chunk = server_ids[i:i + chunk_size]
        entries_by_server = {}
        for entry in AnnotationEntry.objects.filter(SERVER_ID__in=chunk).order_by('created_at', 'id'):
            entries_by_server.setdefault(entry.SERVER_ID, []).append(entry)
        existing = {a.SERVER_ID: a for a in ServerAnnotation.objects.filter(SERVER_ID__in=chunk)}

        to_create, to_update = [], []
        for sid in chunk:
            entries = entries_by_server.get(sid, [])
            annotation = existing.get(sid)
            if annotation is None:
                if not entries:
                    continue
                annotation = ServerAnnotation(SERVER_ID=sid)
                to_create.append(annotation)
            else:
                to_update.append(annotation)
            last = entries[-1] if entries else None
            annotation.history = [e.to_history() for e in entries]
            annotation.notes = last.text if last else ''
            annotation.type = last.type if last else None
            annotation.servicenow = last.servicenow if last else ''
            annotation.updated_at = now

        if to_create:
            ServerAnnotation.objects.bulk_create(to_create, batch_size=200)
        if to_update:
            ServerAnnotation.objects.bulk_update(
                to_update, ['notes', 'type', 'servicenow', 'history', 'updated_at'], batch_size=200)


class AnnotationBulkLog(models.Model):
    """One bulk action run from the annotations summary page."""

    ACTION_EDIT = 'edit'
    ACTION_RESOLVE = 'resolve'
    ACTION_REOPEN = 'reopen'
    ACTION_DELETE = 'delete'
    ACTIONS = [(ACTION_EDIT, 'Edit'), (ACTION_RESOLVE, 'Resolve'), (ACTION_REOPEN, 'Reopen'), (ACTION_DELETE, 'Delete')]

    action = models.CharField(max_length=10, choices=ACTIONS)
    username = models.CharField(max_length=150)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    requested = models.IntegerField(default=0, help_text="Entries selected")
    processed = models.IntegerField(default=0, help_text="Progress: entries handled so far, skipped ones included")
    count = models.IntegerField(default=0, help_text="Entries really changed or deleted")
    filters = models.JSONField(default=dict, blank=True, help_text="Summary page filters, empty for a manual selection")
    details = models.JSONField(default=dict, blank=True, help_text="New values (edit) or comment (resolve)")
    error = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.username} {self.action} {self.count}"


class AnnotationDeletedEntry(models.Model):
    """Content of an annotation removed by a bulk delete (AnnotationEntry.to_history format)."""

    log = models.ForeignKey(AnnotationBulkLog, on_delete=models.CASCADE, related_name='deleted_entries')
    SERVER_ID = models.CharField(max_length=255, db_index=True)
    data = models.JSONField(default=dict)

    class Meta:
        ordering = ['SERVER_ID', 'id']


class ImportStatus(models.Model):
    date_import = models.DateTimeField(auto_now_add=True)
    success = models.BooleanField(default=False)
    message = models.TextField(blank=True, null=True)
    nb_entries_created = models.IntegerField(default=0)
    nb_groups_created = models.IntegerField(default=0)

    def __str__(self):
        return f"{'OK' if self.success else 'KO'} {self.date_import.strftime('%d.%m.%Y %H:%M')}"


class SnapshotStatus(models.Model):
    """Tracks each run of snapshot_field_counts."""
    date_import      = models.DateTimeField(auto_now_add=True)
    success          = models.BooleanField(default=False)
    message          = models.TextField(blank=True, null=True)
    snapshot_date    = models.DateField(null=True, blank=True)
    nb_rows_inserted = models.IntegerField(default=0)
    nb_fields        = models.IntegerField(default=0)
    nb_errors        = models.IntegerField(default=0)

    def __str__(self):
        return f"{'OK' if self.success else 'KO'} {self.date_import.strftime('%d.%m.%Y %H:%M')}"


class ServerHistoryImportStatus(models.Model):
    """Tracks each run of import_server_history."""
    date_import    = models.DateTimeField(auto_now_add=True)
    success        = models.BooleanField(default=False)
    message        = models.TextField(blank=True, null=True)
    import_date    = models.DateField(null=True, blank=True)   # valid_from used in this run
    dry_run        = models.BooleanField(default=False)
    nb_new         = models.IntegerField(default=0)
    nb_changed     = models.IntegerField(default=0)
    nb_disappeared = models.IntegerField(default=0)
    nb_closed      = models.IntegerField(default=0)
    nb_inserted    = models.IntegerField(default=0)

    def __str__(self):
        return f"{'OK' if self.success else 'KO'} {self.date_import.strftime('%d.%m.%Y %H:%M')}"


class FieldSnapshot(models.Model):
    """Daily breakdown of a tracked field, optionally scoped to a filter value.

    Global rows: filter_field='', filter_value=''.
    Filtered rows: filter_field='REGION', filter_value='EU', etc.
    counts: {field_value: count, ...}
    """
    date = models.DateField(db_index=True)
    field_name = models.CharField(max_length=100)
    filter_field = models.CharField(max_length=100, default='')
    filter_value = models.CharField(max_length=255, default='')
    counts = models.JSONField()

    class Meta:
        unique_together = [('date', 'field_name', 'filter_field', 'filter_value')]
        indexes = [
            models.Index(fields=['field_name', 'filter_field', 'date']),
        ]
        verbose_name = "Field Snapshot"
        verbose_name_plural = "Field Snapshots"


class FieldSnapshotFiltered(models.Model):
    """Daily breakdown of a tracked field with up to two filter dimensions.

    Global: all filter columns = ''.
    Single filter: filter_field/filter_value set, filter_field2=filter_value2=''.
    Double filter: all four columns set (order from filter_combinations config).
    counts: {field_value: count, ...}
    """
    date = models.DateField(db_index=True)
    field_name = models.CharField(max_length=100)
    filter_field = models.CharField(max_length=100, default='')
    filter_value = models.CharField(max_length=255, default='')
    filter_field2 = models.CharField(max_length=100, default='')
    filter_value2 = models.CharField(max_length=255, default='')
    filter_field3 = models.CharField(max_length=100, default='')
    filter_value3 = models.CharField(max_length=255, default='')
    counts = models.JSONField()

    class Meta:
        unique_together = [('date', 'field_name', 'filter_field', 'filter_value', 'filter_field2', 'filter_value2', 'filter_field3', 'filter_value3')]
        indexes = [
            models.Index(fields=['field_name', 'filter_field', 'filter_field2', 'filter_field3', 'date']),
        ]
        verbose_name = "Field Snapshot (Filtered)"
        verbose_name_plural = "Field Snapshots (Filtered)"


class ServerHistory(models.Model):
    """SCD Type 2 history of the server inventory.

    Grain: (SERVER_ID, APP_NAME_VALUE). APP_NAME_VALUE is never NULL; use '' for servers with no app.
    Machine-level attributes (OSSHORTNAME, REGION, …) are duplicated across app-rows for
    the same server+period — this is intentional and enables clean deduplication.
    Compatible with SQLite (dev) and PostgreSQL (prod).
    """
    SERVER_ID       = models.CharField(max_length=255, db_index=True)
    APP_NAME_VALUE  = models.CharField(max_length=255, default='')  # '' = no app assigned

    # Grain: relation (can differ across apps on the same machine)
    APP_CRITICALITY       = models.CharField(max_length=64, null=True, blank=True)
    APP_OWNERBUSINESSLINE = models.CharField(max_length=128, null=True, blank=True)

    # Grain: machine (identical for all app-rows of the same server+period)
    ENVIRONMENT     = models.CharField(max_length=64, null=True, blank=True)
    INFRAVERSION    = models.CharField(max_length=64, null=True, blank=True)
    ECOSYSTEM       = models.CharField(max_length=64, null=True, blank=True)
    PERIMETER       = models.CharField(max_length=64, null=True, blank=True)
    OSSHORTNAME     = models.CharField(max_length=128, null=True, blank=True)
    OSFAMILY        = models.CharField(max_length=64, null=True, blank=True)
    PAMELA_PRODUCT  = models.CharField(max_length=128, null=True, blank=True)
    REGION          = models.CharField(max_length=64, null=True, blank=True)
    SNOW_DATACENTER = models.CharField(max_length=128, null=True, blank=True)
    MACHINE_TYPE    = models.CharField(max_length=64, null=True, blank=True)
    MANUFACTURER    = models.CharField(max_length=128, null=True, blank=True)
    MODEL           = models.CharField(max_length=128, null=True, blank=True)
    SNOW_SUPPORTGROUP = models.CharField(max_length=128, null=True, blank=True)
    SNOW_STATUS     = models.CharField(max_length=32, db_index=True, default='OPERATIONAL')

    # Measures — machine grain, additive (dedup by SERVER_ID before summing
    # when no relation-grain dimension is in the query)
    CPU = models.IntegerField(null=True)
    RAM = models.IntegerField(null=True)

    valid_from = models.DateField(db_index=True)
    valid_to   = models.DateField(null=True, blank=True, db_index=True)  # None = open

    class Meta:
        indexes = [
            models.Index(fields=['valid_from', 'valid_to'], name='inventory_sh_period_idx'),
            models.Index(fields=['APP_NAME_VALUE'],         name='inventory_sh_appname_idx'),
            models.Index(fields=['REGION'],                 name='inventory_sh_region_idx'),
            models.Index(fields=['ENVIRONMENT'],            name='inventory_sh_env_idx'),
            models.Index(fields=['OSSHORTNAME'],            name='inventory_sh_osname_idx'),
            models.Index(fields=['OSFAMILY'],               name='inventory_sh_osfamily_idx'),
            models.Index(fields=['INFRAVERSION'],           name='inventory_sh_infraversion_idx'),
            models.Index(fields=['SNOW_SUPPORTGROUP'],      name='inventory_sh_supportgroup_idx'),
        ]
        verbose_name = 'Server History'
        verbose_name_plural = 'Server History'
