"""Backup remoto do console: pacote local, rsync, SHA-256, retenção, agendamento e medição.

O pacote é criado e restaurado pelo helper privilegiado (privop), que valida o que
entra e o que sai do arquivo. Este módulo cuida do transporte, da integridade, da
política de retenção, do agendamento e das medidas de tempo e volume.
"""
import hashlib
import json
import os
import re
import shlex
import subprocess
import time
from datetime import datetime, timedelta

from django.conf import settings

from . import privop

BASE = str(settings.BASE_DIR)
CFG_FILE = os.path.join(BASE, "backup_state.json")
TMP_DIR = os.path.join(BASE, "backups_tmp")
MARCA_INICIO, MARCA_FIM = "# BEGIN console-n2-backup", "# END console-n2-backup"

RE_ARQUIVO = re.compile(r"^backup_n2_[0-9]{8}_[0-9]{6}\.tar\.gz$")
RE_USUARIO = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
RE_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
RE_DIR = re.compile(r"^/[A-Za-z0-9._/-]{1,200}$")

FREQUENCIAS = {
    "desligado": "Desligado",
    "horario": "A cada hora",
    "diario": "Todo dia",
    "semanal": "Toda semana (domingo)",
}
PADRAO = {
    "remote_user": "vboxuser",
    "remote_host": "192.168.100.20",
    "remote_dir": "/home/vboxuser/backups_n2",
    "backups": [],
    "retencao": 7,
    "agendamento": {"frequencia": "desligado", "hora": "02:00"},
}


def _ssh_opts():
    return [
        "ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new",
        "-o", "UserKnownHostsFile=%s" % settings.CONSOLE_KNOWN_HOSTS, "-o", "ConnectTimeout=10",
    ]


def _rsync_ssh():
    return " ".join(shlex.quote(p) for p in _ssh_opts())


def carregar_backup():
    os.makedirs(TMP_DIR, exist_ok=True)
    if not os.path.exists(CFG_FILE):
        est = json.loads(json.dumps(PADRAO))
        salvar_backup(est)
        return est
    with open(CFG_FILE, encoding="utf-8") as f:
        est = json.load(f)
    for chave, valor in PADRAO.items():
        est.setdefault(chave, json.loads(json.dumps(valor)))
    return est


def salvar_backup(est):
    tmp = CFG_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(est, f, indent=2, ensure_ascii=False)
    os.replace(tmp, CFG_FILE)


def calc_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def validar_destino(usuario, host, pasta):
    if not RE_USUARIO.fullmatch(usuario or ""):
        return False, "Usuário remoto inválido (letras minúsculas, números, '-' e '_')."
    if not RE_HOST.fullmatch(host or ""):
        return False, "Endereço remoto inválido."
    if not RE_DIR.fullmatch(pasta or "") or ".." in pasta.split("/"):
        return False, "Pasta remota inválida: informe um caminho absoluto sem '..'."
    return True, ""


def _destino(est):
    ok, msg = validar_destino(est.get("remote_user"), est.get("remote_host"), est.get("remote_dir"))
    if not ok:
        raise ValueError(msg)
    return "%s@%s" % (est["remote_user"], est["remote_host"]), est["remote_dir"]


def _ssh_remoto(est, comando, timeout=20):
    dest, _ = _destino(est)
    return subprocess.run(_ssh_opts() + [dest, comando], capture_output=True, text=True, timeout=timeout)


def testar_destino(est):
    try:
        _, rdir = _destino(est)
        res = _ssh_remoto(est, "mkdir -p %s && echo OK" % shlex.quote(rdir), timeout=15)
    except ValueError as e:
        return False, str(e)
    except subprocess.TimeoutExpired:
        return False, "Tempo esgotado ao contatar o servidor remoto."
    return res.returncode == 0, (res.stdout + res.stderr).strip()


def executar_backup(origem="manual"):
    """Cria o pacote, envia por rsync, confere o SHA-256 no destino e aplica a retenção."""
    est = carregar_backup()
    try:
        dest, rdir = _destino(est)
    except ValueError as e:
        return False, str(e)
    inicio = time.time()
    os.makedirs(TMP_DIR, exist_ok=True)
    fname = "backup_n2_%s.tar.gz" % datetime.now().strftime("%Y%m%d_%H%M%S")
    tar_path = os.path.join(TMP_DIR, fname)
    sha_path = tar_path + ".sha256"

    r1 = privop.chamar("backup-criar", fname, timeout=120)
    if not r1.get("ok") or not os.path.exists(tar_path):
        return False, "Erro ao empacotar: %s" % r1.get("msg", "pacote não criado")
    tamanho = os.path.getsize(tar_path)
    digest = calc_sha256(tar_path)
    with open(sha_path, "w", encoding="utf-8") as f:
        f.write("%s  %s\n" % (digest, fname))

    try:
        _ssh_remoto(est, "mkdir -p %s && chmod 700 %s" % (shlex.quote(rdir), shlex.quote(rdir)), timeout=15)
        t_envio = time.time()
        r2 = subprocess.run(["rsync", "-az", "--chmod=F600", "-e", _rsync_ssh(), tar_path, sha_path, "%s:%s/" % (dest, rdir)],
                            capture_output=True, text=True, timeout=300)
        segundos_envio = round(time.time() - t_envio, 2)
        if r2.returncode != 0:
            return False, "Falha no rsync: %s" % r2.stderr.strip()
        r3 = _ssh_remoto(est, "cd %s && sha256sum -c %s" % (shlex.quote(rdir), shlex.quote(fname + ".sha256")))
        if r3.returncode != 0:
            return False, "Falha SHA-256 remota: %s" % (r3.stderr.strip() or r3.stdout.strip())
    except subprocess.TimeoutExpired:
        return False, "Tempo esgotado durante o envio do backup."
    finally:
        for p in (tar_path, sha_path):
            if os.path.exists(p):
                os.remove(p)

    est = carregar_backup()
    est["backups"].insert(0, {
        "arquivo": fname,
        "data": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "tamanho_kb": round(tamanho / 1024, 1),
        "tamanho_bytes": tamanho,
        "sha256": digest,
        "destino": "%s:%s" % (dest, rdir),
        "integridade": "Verificado (SHA-256 OK)",
        "origem": origem,
        "duracao_s": round(time.time() - inicio, 2),
        "envio_s": segundos_envio,
    })
    removidos = aplicar_retencao(est)
    salvar_backup(est)
    extra = (" Retenção: %d antigo(s) removido(s)." % len(removidos)) if removidos else ""
    return True, "Backup %s (%.1f KB) sincronizado via rsync e validado com SHA-256 em %.1f s.%s" % (
        fname, tamanho / 1024, est["backups"][0]["duracao_s"], extra)


def aplicar_retencao(est):
    """Mantém os N backups mais recentes. Remove do destino e do registro os excedentes."""
    manter = max(1, int(est.get("retencao") or 1))
    excedentes = est["backups"][manter:]
    removidos = []
    for b in excedentes:
        nome = b.get("arquivo", "")
        if not RE_ARQUIVO.fullmatch(nome):
            continue
        try:
            _, rdir = _destino(est)
            r = _ssh_remoto(est, "rm -f %s %s" % (shlex.quote("%s/%s" % (rdir, nome)), shlex.quote("%s/%s.sha256" % (rdir, nome))), timeout=15)
            if r.returncode == 0:
                removidos.append(nome)
        except (ValueError, subprocess.TimeoutExpired):
            continue
    est["backups"] = [b for b in est["backups"] if b.get("arquivo") not in removidos]
    return removidos


def verificar_integridade_remota(fname):
    if not RE_ARQUIVO.fullmatch(fname or ""):
        return False, "Arquivo inválido."
    est = carregar_backup()
    try:
        _, rdir = _destino(est)
        r = _ssh_remoto(est, "cd %s && sha256sum -c %s" % (shlex.quote(rdir), shlex.quote(fname + ".sha256")))
    except ValueError as e:
        return False, str(e)
    except subprocess.TimeoutExpired:
        return False, "Tempo esgotado ao verificar."
    ok = r.returncode == 0
    for b in est.get("backups", []):
        if b["arquivo"] == fname:
            b["integridade"] = "Verificado (SHA-256 OK)" if ok else "CORROMPIDO / FALHA SHA-256"
    salvar_backup(est)
    return ok, (r.stdout.strip() if ok else (r.stderr.strip() or r.stdout.strip()))


def restaurar_backup_1clique(fname):
    """Baixa, confere o hash e restaura pelo helper. Mede o tempo total de recuperação."""
    if not RE_ARQUIVO.fullmatch(fname or ""):
        return False, "Arquivo inválido."
    est = carregar_backup()
    try:
        dest, rdir = _destino(est)
    except ValueError as e:
        return False, str(e)
    inicio = time.time()
    os.makedirs(TMP_DIR, exist_ok=True)
    tar_path = os.path.join(TMP_DIR, fname)
    sha_path = tar_path + ".sha256"
    try:
        r1 = subprocess.run(["rsync", "-az", "-e", _rsync_ssh(), "%s:%s/%s" % (dest, rdir, fname),
                             "%s:%s/%s.sha256" % (dest, rdir, fname), TMP_DIR + "/"],
                            capture_output=True, text=True, timeout=300)
        if r1.returncode != 0:
            return False, "Falha ao transferir backup: %s" % r1.stderr.strip()
        r2 = subprocess.run(["sha256sum", "-c", fname + ".sha256"], cwd=TMP_DIR, capture_output=True, text=True, timeout=30)
        if r2.returncode != 0:
            return False, "Restauração abortada: hash SHA-256 divergente (arquivo corrompido)."
        from django.db import connections
        connections.close_all()
        r3 = privop.chamar("backup-restaurar", fname, timeout=180)
        connections.close_all()
        if not r3.get("ok"):
            return False, "Erro ao restaurar: %s" % r3.get("msg", "falha sem detalhe")
    except subprocess.TimeoutExpired:
        return False, "Tempo esgotado durante a restauração."
    finally:
        for p in (tar_path, sha_path):
            if os.path.exists(p):
                os.remove(p)
    segundos = round(time.time() - inicio, 2)
    est = carregar_backup()
    for b in est["backups"]:
        if b["arquivo"] == fname:
            b["restauracao_s"] = segundos
    salvar_backup(est)
    aviso = (" Avisos: " + "; ".join(r3["avisos"])) if r3.get("avisos") else ""
    return True, "Restauração concluída a partir de %s (SHA-256 validado, %d arquivo(s), %.1f s).%s" % (fname, r3.get("arquivos", 0), segundos, aviso)


def remover_backup_remoto(fname):
    if not RE_ARQUIVO.fullmatch(fname or ""):
        return False, "Arquivo inválido."
    est = carregar_backup()
    try:
        _, rdir = _destino(est)
        r = _ssh_remoto(est, "rm -f %s %s" % (shlex.quote("%s/%s" % (rdir, fname)), shlex.quote("%s/%s.sha256" % (rdir, fname))), timeout=15)
    except ValueError as e:
        return False, str(e)
    except subprocess.TimeoutExpired:
        return False, "Tempo esgotado ao remover."
    if r.returncode != 0:
        return False, "Não foi possível remover no servidor remoto: %s" % r.stderr.strip()
    est["backups"] = [b for b in est.get("backups", []) if b["arquivo"] != fname]
    salvar_backup(est)
    return True, "Backup %s removido do servidor remoto." % fname


# ---- agendamento (crontab do usuário do console) ---------------------------------------
def linha_cron(frequencia, hora):
    """Monta a linha do crontab. Devolve None para 'desligado'."""
    if frequencia not in FREQUENCIAS or frequencia == "desligado":
        return None
    m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", hora or "")
    if not m:
        raise ValueError("Hora inválida: use HH:MM.")
    hh, mm = int(m.group(1)), int(m.group(2))
    quando = {"horario": "%d * * * *" % mm, "diario": "%d %d * * *" % (mm, hh), "semanal": "%d %d * * 0" % (mm, hh)}[frequencia]
    python = os.path.join(BASE, "venv", "bin", "python")
    return "%s cd %s && %s manage.py backup_agendado >> %s 2>&1" % (
        quando, shlex.quote(BASE), shlex.quote(python), shlex.quote(os.path.join(BASE, "backup_agendado.log")))


def _crontab_atual():
    r = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10)
    return r.stdout if r.returncode == 0 else ""


def montar_crontab(atual, linha):
    """Devolve o crontab com o bloco do console substituído (ou removido se linha for None)."""
    saida, dentro = [], False
    for l in atual.splitlines():
        if l.strip() == MARCA_INICIO:
            dentro = True
            continue
        if l.strip() == MARCA_FIM:
            dentro = False
            continue
        if not dentro:
            saida.append(l)
    if linha:
        saida += [MARCA_INICIO, linha, MARCA_FIM]
    return "\n".join(saida).strip("\n") + "\n" if saida else ""


def aplicar_agendamento(frequencia, hora):
    try:
        linha = linha_cron(frequencia, hora)
    except ValueError as e:
        return False, str(e)
    novo = montar_crontab(_crontab_atual(), linha)
    r = subprocess.run(["crontab", "-"], input=novo, capture_output=True, text=True, timeout=10)
    if r.returncode != 0:
        return False, "crontab recusou a configuração: %s" % r.stderr.strip()
    est = carregar_backup()
    est["agendamento"] = {"frequencia": frequencia, "hora": hora}
    salvar_backup(est)
    return True, "Agendamento: %s%s." % (FREQUENCIAS[frequencia], "" if frequencia in {"desligado", "horario"} else " às " + hora)


def proxima_execucao(frequencia, hora, agora=None):
    agora = agora or datetime.now()
    if frequencia == "desligado":
        return None
    hh, mm = (int(x) for x in hora.split(":"))
    if frequencia == "horario":
        c = agora.replace(minute=mm, second=0, microsecond=0)
        return c if c > agora else c + timedelta(hours=1)
    c = agora.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if frequencia == "diario":
        return c if c > agora else c + timedelta(days=1)
    dias = (6 - agora.weekday()) % 7   # domingo
    c = c + timedelta(days=dias)
    return c if c > agora else c + timedelta(days=7)


def atualizar_politica(retencao):
    try:
        n = int(retencao)
    except (TypeError, ValueError):
        return False, "A retenção deve ser um número inteiro."
    if not 1 <= n <= 60:
        return False, "A retenção deve ficar entre 1 e 60 backups."
    est = carregar_backup()
    est["retencao"] = n
    removidos = aplicar_retencao(est)
    salvar_backup(est)
    return True, "Retenção definida em %d backup(s)%s." % (n, (" (%d removido(s) do destino)" % len(removidos)) if removidos else "")


def resumo_metricas(est):
    bs = est.get("backups", [])
    if not bs:
        return {"total": 0}
    dur = [b["duracao_s"] for b in bs if "duracao_s" in b]
    rest = [b["restauracao_s"] for b in bs if "restauracao_s" in b]
    return {
        "total": len(bs),
        "volume_kb": round(sum(b.get("tamanho_kb", 0) for b in bs), 1),
        "duracao_media_s": round(sum(dur) / len(dur), 2) if dur else None,
        "restauracao_media_s": round(sum(rest) / len(rest), 2) if rest else None,
    }
