import uuid

from django.core.management.base import BaseCommand

from painel import audit
from painel.backup_engine import executar_backup


class Command(BaseCommand):
    help = "Executa o backup remoto agendado (chamado pelo crontab do console)."

    def handle(self, *args, **opcoes):
        ok, msg = executar_backup(origem="agendado")
        audit.gravar(usuario="agendador", perfil="", tipo="acao", recurso="backup",
                     acao="Backup remoto agendado", resultado="sucesso" if ok else "falha",
                     correlacao=str(uuid.uuid4()), detalhe=msg)
        self.stdout.write(("OK: " if ok else "FALHA: ") + msg)
        if not ok:
            raise SystemExit(1)
