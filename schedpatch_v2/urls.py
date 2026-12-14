from django.urls import path
from . import views, views_campaigns

app_name = 'schedpatch_v2'

urlpatterns = [
    path('', views.server_view, name='server_view'),
    path('api/column-data/', views.api_column_data, name='api_column_data'),
    path('campaigns/calendar/', views_campaigns.calendar_data, name='campaign_calendar'),
    path('campaigns/', views_campaigns.campaign_list, name='campaign_list'),
    path('campaigns/save/', views_campaigns.campaign_save, name='campaign_save'),
    path('campaigns/<int:campaign_id>/delete/', views_campaigns.campaign_delete, name='campaign_delete'),
]
