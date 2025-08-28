"""
URL configuration for edutrack360 project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from django.urls import reverse_lazy
from core.views.view_common import (
    homepage, unified_login, logout_view, 
    admin_login, healthz, signup_view, 
    CustomPasswordResetView,
    CustomPasswordResetDoneView,
    CustomPasswordResetConfirmView,
    CustomPasswordResetCompleteView,
    
)
from django.contrib.auth import views as auth_views

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', homepage, name='homepage'),
    path('login/admin/', admin_login, name='admin_login'),

    path('login/user/', unified_login, name='login'),
    path('logout/', logout_view, name='logout'),
    path('signup/', signup_view, name='signup'),
    path('healthz/', healthz, name='healthz'),


    # --- DASHBOARD ROUTES ---
    path('dashboards/', include('core.urls.dashboards', namespace='dashboards')),  # Move dashboard URLs to a separate file
    
    # --- APP-SPECIFIC ROUTES ---
    path('cis/', include('core.urls.cis', namespace='cis')),
    path('siso/', include('core.urls.siso', namespace='siso')),
    path('school/', include('core.urls.school', namespace='school')),
    path('teacher/', include('core.urls.teacher', namespace='teacher')),

    # --- PASSWORD MANAGEMENT ---
    # Request password reset (enter email)
    path(
        'password-reset/',
        CustomPasswordResetView.as_view(),
        name='password_reset'
    ),

    # Password reset email sent confirmation
    path(
        'password-reset-done/',
        CustomPasswordResetDoneView.as_view(),
        name='password_reset_done'
    ),

    # Password reset form (from email link)
    path(
        'password-reset-confirm/<uidb64>/<token>/',
        CustomPasswordResetConfirmView.as_view(),
        name='password_reset_confirm'
    ),

    # Password reset complete (success page)
    path(
        'password-reset-complete/',
        CustomPasswordResetCompleteView.as_view(),
        name='password_reset_complete'
    ),
]


if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
