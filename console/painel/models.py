from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone


class PerfilUsuario(models.Model):
    PERFIS = (
        ('ADMIN', 'Administrador'),
        ('OPERADOR', 'Operador'),
        ('LEITOR', 'Leitor'),
    )

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='perfil')
    funcao = models.CharField(max_length=10, choices=PERFIS, default='LEITOR')

    def __str__(self):
        return f"{self.user.username} - {self.get_funcao_display()}"


class EventoAuditoriaErro(Exception):
    """Tentativa de alterar ou apagar um evento já gravado."""


class EventoAuditoriaQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise EventoAuditoriaErro("A trilha de auditoria é somente de acréscimo.")

    def delete(self):
        raise EventoAuditoriaErro("A trilha de auditoria é somente de acréscimo.")


class EventoAuditoria(models.Model):
    """Um fato relevante ocorrido no console.

    Fica no banco 'auditoria' (ver painel.audit.AuditoriaRouter). O nome do usuário
    é texto, e não chave estrangeira, para sobreviver à exclusão da conta. Cada evento
    guarda o hash do anterior; alterar uma linha antiga quebra a cadeia, o que
    permite detectar a adulteração, mas não impede um administrador do banco de
    refazer toda a cadeia.
    """
    TIPOS = (('autenticacao', 'Autenticação'), ('consulta', 'Consulta'), ('acao', 'Ação'))
    RESULTADOS = (('sucesso', 'Sucesso'), ('falha', 'Falha'), ('negado', 'Negado'))

    instante = models.DateTimeField(default=timezone.now, db_index=True)
    usuario = models.CharField(max_length=150, blank=True, db_index=True)
    perfil = models.CharField(max_length=10, blank=True)
    tipo = models.CharField(max_length=12, choices=TIPOS, db_index=True)
    recurso = models.CharField(max_length=80, db_index=True)
    acao = models.CharField(max_length=240)
    resultado = models.CharField(max_length=8, choices=RESULTADOS, db_index=True)
    correlacao = models.CharField(max_length=36, db_index=True)
    origem = models.CharField(max_length=45, blank=True)
    detalhe = models.TextField(blank=True)
    hash_anterior = models.CharField(max_length=64)
    hash_evento = models.CharField(max_length=64, unique=True)

    objects = EventoAuditoriaQuerySet.as_manager()

    class Meta:
        ordering = ['-id']

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise EventoAuditoriaErro("Evento de auditoria já gravado não pode ser alterado.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise EventoAuditoriaErro("Evento de auditoria não pode ser apagado.")

    def __str__(self):
        return f"{self.instante:%Y-%m-%d %H:%M:%S} {self.usuario or '-'} {self.acao} [{self.resultado}]"
