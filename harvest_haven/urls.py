from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static

from harvest_haven.schema_views import (
    GatedSpectacularAPIView,
    GatedSpectacularSwaggerView,
)

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/schema/', GatedSpectacularAPIView.as_view(), name='api-schema'),
    path(
        'api/docs/',
        GatedSpectacularSwaggerView.as_view(url_name='api-schema'),
        name='api-docs',
    ),
    path('api/auth/', include('authentication.urls')),
    path('api/cycles/', include('cycles.urls')),
    path('api/members/', include('members.urls')),
    path('api/savings/', include('savings.urls')),
    path('api/dashboard/', include('dashboard.urls')),  # ← ADD THIS LINE
    path('api/notifications/', include('notifications.urls')),
    path('api/messages/', include('messaging.urls')),
    path('api/realtime/', include('realtime.urls')),
    path('api/mobile/', include('mobile_api.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)