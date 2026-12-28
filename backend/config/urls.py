from django.contrib import admin
from django.urls import include, path

from chat.views import HealthCheckView, LoginView, MeView, RegisterView

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/health/', HealthCheckView.as_view(), name='health-check'),
    path('api/auth/register/', RegisterView.as_view(), name='auth-register'),
    path('api/auth/login/', LoginView.as_view(), name='auth-login'),
    path('api/auth/me/', MeView.as_view(), name='auth-me'),
    path('api/chat/', include('chat.urls')),
]
