"""Rotas do Console N2."""
from django.conf import settings
from django.contrib import admin
from django.urls import include, path, re_path
from django.views.static import serve

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('painel.urls')),
    # O servidor de desenvolvimento só serve estáticos com DEBUG ligado; aqui eles
    # saem direto da pasta do app (CSS/JS do próprio console, sem upload de usuários).
    re_path(r'^static/(?P<path>.*)$', serve, {'document_root': str(settings.BASE_DIR / 'painel' / 'static')}),
]
