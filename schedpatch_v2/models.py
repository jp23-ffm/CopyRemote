from django.conf import settings
from django.db import models


class Campaign(models.Model):
    """Patching campaign shown in the calendar, on the row of its scope."""
    name = models.CharField(max_length=255)
    scope = models.CharField(max_length=50)  # key of a scope in campaigns_config.json
    criteria = models.JSONField(default=dict, blank=True)  # {field: [values]}, empty list = any value
    change_number = models.CharField(max_length=50, blank=True)  # ServiceNow change (CHG...)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['scope', 'name']

    def __str__(self):
        return self.name


class Wave(models.Model):
    PERIODICITY_WEEKLY = 'weekly'
    PERIODICITY_SPECIFIC = 'specific'
    PERIODICITY_CHOICES = [
        (PERIODICITY_WEEKLY, 'Weekly'),
        (PERIODICITY_SPECIFIC, 'Specific date'),
    ]

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name='waves')
    name = models.CharField(max_length=255)
    periodicity = models.CharField(max_length=20, choices=PERIODICITY_CHOICES)
    start_date = models.DateField()
    year = models.PositiveIntegerField()  # weekly: last year of the repetition

    class Meta:
        ordering = ['start_date', 'name']

    def __str__(self):
        return f'{self.campaign.name} / {self.name}'


class WaveDate(models.Model):
    """One row per day the wave runs (weekly waves are expanded when saved)."""
    wave = models.ForeignKey(Wave, on_delete=models.CASCADE, related_name='dates')
    date = models.DateField(db_index=True)

    class Meta:
        ordering = ['date']
        constraints = [models.UniqueConstraint(fields=['wave', 'date'], name='schedpatch_v2_wavedate_unique')]
