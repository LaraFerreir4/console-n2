"""Operações do módulo SSH (enunciado 5.3).

Tudo o que o painel pede ao Debian por SSH sai de uma lista fechada de operações.
Não existe campo de comando livre: o painel escolhe a operação pelo identificador
e os argumentos, quando há, passam por validação própria.
"""
import re
import shlex
import subprocess
import time

from django.conf import settings

from . import privop

# identificador -> (rótulo, argv fixo executado no servidor)
OPERACOES = {
    "hostname": ("Nome do host", ["hostnamectl", "--static"]),
    "sistema": ("Sistema operacional", ["grep", "PRETTY_NAME", "/etc/os-release"]),
    "tempo_ligado": ("Tempo ligado", ["uptime", "-p"]),
    "estado_ssh": ("Estado do serviço SSH", ["systemctl", "is-active", "ssh"]),
    "portas": ("Portas TCP em escuta", ["ss", "-ltn"]),
    "rede": ("Endereços de rede", ["ip", "-br", "addr"]),
    "disco": ("Uso do disco", ["df", "-h", "/"]),
    "memoria": ("Memória", ["free", "-m"]),
    "sessoes": ("Sessões abertas", ["who"]),
    "ultimos_acessos": ("Últimos acessos", ["last", "-n", "5", "-w"]),
}

RE_HOSTNAME = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
TIMEOUT_S = 10


def _base(timeout_conexao=5):
    return [
        "ssh",
        "-i", settings.CONSOLE_SSH_CHAVE,
        "-o", "BatchMode=yes",
        # grava a chave do servidor no primeiro contato e recusa qualquer mudança depois
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "UserKnownHostsFile=%s" % settings.CONSOLE_KNOWN_HOSTS,
        "-o", "ConnectTimeout=%d" % timeout_conexao,
        "%s@%s" % (settings.CONSOLE_SSH_USUARIO, settings.CONSOLE_SSH_HOST),
    ]


def executar(argv, timeout=TIMEOUT_S):
    """Roda um argv fixo no servidor. Devolve (código, saída)."""
    try:
        r = subprocess.run(_base() + [shlex.join(argv)], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "Tempo limite de %d s excedido." % timeout
    except OSError as e:
        return 127, "ssh indisponível: %s" % e
    return r.returncode, (r.stdout or r.stderr).strip()


def executar_operacao(chave):
    if chave not in OPERACOES:
        return False, "Operação desconhecida."
    rotulo, argv = OPERACOES[chave]
    codigo, texto = executar(argv)
    return codigo == 0 or (chave == "estado_ssh" and bool(texto)), texto or "(sem saída)"


def testar_conexao():
    """Conexão por chave, com medida de latência. Também confirma a identidade do servidor."""
    inicio = time.time()
    codigo, texto = executar(["id", "-un"], timeout=8)
    ms = round((time.time() - inicio) * 1000)
    if codigo == 0:
        return {"ok": True, "latencia_ms": ms, "usuario": texto, "detalhe": "Autenticado por chave como %s." % texto}
    if "REMOTE HOST IDENTIFICATION HAS CHANGED" in texto or "Host key verification failed" in texto:
        return {"ok": False, "latencia_ms": ms, "detalhe": "A identidade do servidor mudou em relação à registrada. Conexão recusada por segurança."}
    return {"ok": False, "latencia_ms": ms, "detalhe": texto or "Sem resposta do servidor SSH."}


def identificar_host():
    """Nome do host e impressão digital da chave ed25519 anunciada pelo servidor."""
    saida = {"hostname": None, "impressao": None, "registrada": False}
    codigo, texto = executar(["hostnamectl", "--static"], timeout=6)
    if codigo == 0:
        saida["hostname"] = texto
    try:
        scan = subprocess.run(["ssh-keyscan", "-t", "ed25519", "-T", "4", settings.CONSOLE_SSH_HOST],
                              capture_output=True, text=True, timeout=8)
        if scan.stdout.strip():
            fp = subprocess.run(["ssh-keygen", "-lf", "-"], input=scan.stdout, capture_output=True, text=True, timeout=5)
            saida["impressao"] = fp.stdout.strip() or None
        achada = subprocess.run(["ssh-keygen", "-F", settings.CONSOLE_SSH_HOST, "-f", settings.CONSOLE_KNOWN_HOSTS],
                                capture_output=True, text=True, timeout=5)
        saida["registrada"] = achada.returncode == 0 and bool(achada.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        pass
    return saida


def validar_hostname(nome):
    return bool(nome) and len(nome) <= 63 and bool(RE_HOSTNAME.fullmatch(nome))


def alterar_hostname(novo):
    if not validar_hostname(novo):
        return False, "Nome inválido: use letras, números e hífens (sem hífen nas pontas)."
    r = subprocess.run(_base() + [shlex.join(["sudo", "-n", "/usr/local/sbin/console-privop", "hostname-alterar", novo])],
                       capture_output=True, text=True, timeout=15)
    return r.returncode == 0, (r.stderr or r.stdout).strip()


# ---- configuração do OpenSSH (MaxAuthTries) ------------------------------------------
def estado_configuracao():
    r = privop.chamar("ssh-config", "estado", timeout=20)
    return r


def aplicar_maxauthtries(valor_bruto):
    """Valida, aplica pelo helper, confirma uma nova conexão e desfaz se ela falhar."""
    try:
        valor = int(str(valor_bruto).strip())
    except ValueError:
        return False, "Informe um número inteiro entre 1 e 10."
    if not 1 <= valor <= 10:
        return False, "O valor deve estar entre 1 e 10."
    antes = privop.chamar("ssh-config", "estado", timeout=20)
    aplicado = privop.chamar("ssh-config", "aplicar", str(valor), timeout=30)
    if not aplicado.get("ok"):
        return False, aplicado.get("msg", "Falha ao aplicar.")
    teste = testar_conexao()
    if teste["ok"]:
        return True, "MaxAuthTries alterado de %s para %d. Nova conexão por chave confirmada em %d ms." % (
            antes.get("maxauthtries", "?"), valor, teste["latencia_ms"])
    desfeito = privop.chamar("ssh-config", "restaurar", timeout=30)
    return False, ("Nova conexão falhou após a alteração (%s). Configuração anterior restaurada: %s"
                   % (teste["detalhe"], desfeito.get("msg", "sem retorno")))


def restaurar_configuracao():
    r = privop.chamar("ssh-config", "restaurar", timeout=30)
    if not r.get("ok"):
        return False, r.get("msg", "Falha ao restaurar.")
    teste = testar_conexao()
    if not teste["ok"]:
        return False, "Configuração restaurada, mas a conexão por chave falhou: %s" % teste["detalhe"]
    return True, "%s Nova conexão por chave confirmada." % r.get("msg", "Restaurado.")
