from django.contrib import admin
from .models import PerfilUsuario, EventoAuditoria


@admin.register(PerfilUsuario)
class PerfilAdmin(admin.ModelAdmin):
    list_display = ('user', 'funcao')
    list_filter = ('funcao',)
    search_fields = ('user__username',)


@admin.register(EventoAuditoria)
class EventoAuditoriaAdmin(admin.ModelAdmin):
    """Somente leitura: nem o admin do Django altera ou apaga a trilha."""
    list_display = ('instante', 'usuario', 'perfil', 'tipo', 'recurso', 'acao', 'resultado')
    list_filter = ('tipo', 'resultado', 'perfil')
    search_fields = ('usuario', 'acao', 'recurso', 'correlacao')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
