from django.urls import path
from . import views

urlpatterns = [
    path("", views.dashboard_view, name="home"),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("dashboard/", views.dashboard_view, name="dashboard"),
    path("visao-geral/", views.visao_geral_view, name="visao_geral"),
    path("servicos/", views.servicos_view, name="servicos"),
    path("servicos/<str:service_name>/<str:action>/", views.controlar_servico_view, name="controlar_servico"),
    path("arquivos/", views.arquivos_view, name="arquivos"),
    path("dns/", views.dns_view, name="dns"),
    path("dhcp/", views.dhcp_view, name="dhcp"),
    path("lab/", views.lab_view, name="lab"),
    path("backup/", views.backup_view, name="backup"),
    path("email/", views.email_view, name="email"),
    path("ssh/", views.terminal_ssh_view, name="terminal_ssh"),
    path("ssh/hostname/", views.gerir_hostname_ssh_view, name="gerir_hostname_ssh"),
    path("ssh/config/", views.ssh_config_view, name="ssh_config"),
    path("perfis/", views.gerir_perfis_view, name="gerir_perfis"),
    path("auditoria/", views.auditoria_view, name="auditoria"),
    path("logs/", views.logs_view, name="logs"),
    path("api/logs/", views.api_logs_view, name="api_logs"),
    path("api/metrics/", views.api_metrics_view, name="api_metrics"),
    path("api/metricas/", views.api_metricas_view, name="api_metricas"),
    path("api/teste-http/", views.api_teste_http, name="api_teste_http"),
]
