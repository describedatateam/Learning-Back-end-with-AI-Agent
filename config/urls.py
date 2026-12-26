"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path

from learn.accounts import signup
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from learn import pwa
from learn.accounts import signup
from learn.views import case_study, portfolio_public

urlpatterns = [
    path('admin/', admin.site.urls),
    path('sw.js', pwa.service_worker, name='service_worker'),
    path('manifest.webmanifest', pwa.manifest, name='manifest'),
    path('offline/', pwa.offline, name='offline'),
    path('.well-known/assetlinks.json', pwa.assetlinks, name='assetlinks'),
    path('accounts/login/', auth_views.LoginView.as_view(redirect_authenticated_user=True), name='login'),
    path('accounts/logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('accounts/signup/', signup, name='signup'),
    path('i18n/', include('django.conf.urls.i18n')),
    path('api/', include('core.api_urls')),
    path('learn/', include('learn.urls')),
    path('p/<slug:handle>/', portfolio_public, name='portfolio_public'),
    path('case-study/', case_study, name='case_study'),
    path('', include('core.urls')),
]
