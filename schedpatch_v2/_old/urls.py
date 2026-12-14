from django.urls import path
from . import views

app_name = 'schedpatch_v2'

urlpatterns = [
    path('', views.server_view, name='server_view'),
    path('api/column-data/', views.api_column_data, name='api_column_data'),
]
