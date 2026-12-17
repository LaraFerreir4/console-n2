"""Auditoria persistente do console (enunciado 7.3).

Cada evento tem usuário, perfil, recurso, ação, instante, resultado, identificador
de correlação e, quando útil, detalhes já sanitizados. Senhas, tokens, chaves e
corpos de mensagens nunca entram: o que chega aqui passa por sanear().
"""
import hashlib
import logging
import re
import threading
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import EventoAuditoria

log = logging.getLogger("painel.audit")

_TRAVA = threading.Lock()
HASH_INICIAL = "0" * 64

_SEGREDOS = [
    # senha=..., token: ..., chave = ...
    (re.compile(r"(?i)\b(senha|password|passwd|pwd|token|secret|segredo|chave|apikey|api_key)\b(\s*[=:]\s*)\S+"), r"\1\2***"),
    # cabeçalhos e pares em JSON/URL
    (re.compile(r"(?i)([\"']?(?:senha|password|token|secret)[\"']?\s*[:=]\s*[\"'])[^\"']+"), r"\1***"),
    # blocos de chave privada
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S), "[chave privada omitida]"),
]
_NEGADO = re.compile(r"negad|bloquead|recusad|nao permitid|não permitid", re.I)


def sanear(texto, limite=600):
    """Remove segredos conhecidos e controla o tamanho. Sempre devolve texto."""
    if texto is None:
        return ""
    texto = str(texto)
    for padrao, subst in _SEGREDOS:
        texto = padrao.sub(subst, texto)
    texto = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", texto)
    return texto[:limite]


def codigo_perfil(user):
    if user is None or not getattr(user, "is_authenticated", False):
        return ""
    perfil = getattr(user, "perfil", None)
    return perfil.funcao if perfil else "LEITOR"


def ip_origem(request):
    remoto = request.META.get("REMOTE_ADDR", "")
    if getattr(settings, "CONSOLE_ATRAS_DE_PROXY", False) and remoto in {"127.0.0.1", "::1"}:
        # o Apache local acrescenta o endereço real no fim da lista
        xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if xff:
            return xff.split(",")[-1].strip()[:45]
    return remoto[:45]


def correlacao_da(request):
    cid = getattr(request, "correlacao", None)
    if not cid:
        cid = str(uuid.uuid4())
        try:
            request.correlacao = cid
        except Exception:
            pass
    return cid


def _hash(anterior, e):
    base = "|".join([
        anterior, e.instante.isoformat(), e.usuario, e.perfil, e.tipo, e.recurso,
        e.acao, e.resultado, e.correlacao, e.origem, e.detalhe,
    ])
    return hashlib.sha256(base.encode("utf-8")).hexdigest()


def gravar(*, usuario, perfil, tipo, recurso, acao, resultado, correlacao, origem="", detalhe=""):
    """Grava um evento encadeado. Nunca levanta exceção para o chamador."""
    try:
        e = EventoAuditoria(
            instante=timezone.now(),
            usuario=sanear(usuario, 150), perfil=perfil or "", tipo=tipo,
            recurso=sanear(recurso, 80), acao=sanear(acao, 240), resultado=resultado,
            correlacao=correlacao, origem=origem or "", detalhe=sanear(detalhe, 2000),
        )
        with _TRAVA, transaction.atomic(using="auditoria"):
            ultimo = EventoAuditoria.objects.using("auditoria").order_by("-id").values_list("hash_evento", flat=True).first()
            e.hash_anterior = ultimo or HASH_INICIAL
            e.hash_evento = _hash(e.hash_anterior, e)
            e.save(using="auditoria")
        return e
    except Exception:  # a falha de auditoria não pode derrubar a operação
        log.exception("falha ao gravar evento de auditoria")
        return None


def resultado_para(descricao, status):
    if status == "falha" and _NEGADO.search(descricao or ""):
        return "negado"
    return status if status in {"sucesso", "falha", "negado"} else "falha"


def registrar(request, acao, resultado="sucesso", *, tipo="acao", recurso=None, detalhe="", usuario=None):
    """Registra um evento a partir de uma requisição."""
    user = getattr(request, "user", None)
    if recurso is None:
        match = getattr(request, "resolver_match", None)
        recurso = (match.url_name if match and match.url_name else request.path)[:80]
    return gravar(
        usuario=usuario if usuario is not None else (user.get_username() if user is not None and user.is_authenticated else ""),
        perfil=codigo_perfil(user), tipo=tipo, recurso=recurso, acao=acao,
        resultado=resultado, correlacao=correlacao_da(request), origem=ip_origem(request), detalhe=detalhe,
    )


def operacoes_recentes(usuario, limite=5):
    """Últimas ações do usuário (não conta as simples consultas), no formato do painel."""
    linhas = (EventoAuditoria.objects.using("auditoria")
              .filter(usuario=usuario).exclude(tipo="consulta").order_by("-id")[:limite])
    saida = []
    for e in linhas:
        saida.append({
            "descricao": e.acao,
            "status": "sucesso" if e.resultado == "sucesso" else "falha",
            "hora": timezone.localtime(e.instante).strftime("%H:%M:%S"),
        })
    return saida


def falhas_de_login_recentes(usuario, origem, janela_s):
    """Quantas tentativas de login falharam para este usuário ou desta origem na janela."""
    desde = timezone.now() - timedelta(seconds=janela_s)
    base = EventoAuditoria.objects.using("auditoria").filter(
        tipo="autenticacao", acao__startswith="Login", resultado="falha", instante__gte=desde)
    por_usuario = base.filter(usuario=usuario).count() if usuario else 0
    por_origem = base.filter(origem=origem).count() if origem else 0
    return max(por_usuario, por_origem)


def verificar_cadeia():
    """Percorre a trilha em ordem e confere os hashes. Devolve (ok, total, id_do_primeiro_erro)."""
    anterior = HASH_INICIAL
    total = 0
    for e in EventoAuditoria.objects.using("auditoria").order_by("id").iterator(chunk_size=500):
        total += 1
        if e.hash_anterior != anterior or e.hash_evento != _hash(anterior, e):
            return False, total, e.id
        anterior = e.hash_evento
    return True, total, None


class AuditoriaRouter:
    """Envia o modelo EventoAuditoria ao banco 'auditoria'; o resto fica no padrão."""
    _app, _modelo = "painel", "eventoauditoria"

    def _e_auditoria(self, model):
        return model._meta.app_label == self._app and model._meta.model_name == self._modelo

    def db_for_read(self, model, **hints):
        return "auditoria" if self._e_auditoria(model) else None

    def db_for_write(self, model, **hints):
        return "auditoria" if self._e_auditoria(model) else None

    def allow_relation(self, obj1, obj2, **hints):
        return None

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        alvo = hints.get("target_db")
        if alvo:
            return db == alvo
        if app_label == self._app and model_name == self._modelo:
            return db == "auditoria"
        if db == "auditoria":
            return False
        return None
