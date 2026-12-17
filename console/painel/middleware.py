import re
import time
import uuid

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect

from . import audit

# Chamadas de atualização automática (a cada poucos segundos) não entram na trilha.
_SEM_TRILHA = re.compile(r"^/(static/|api/metrics/|api/metricas/|api/teste-http/|favicon\.ico)")
_DEDUP_S = 60
_vistos = {}


class SessaoAbsolutaMiddleware:
    """Expiração absoluta da sessão, somada à expiração por inatividade do Django."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            inicio = request.session.get("login_em")
            agora = time.time()
            if inicio is None:
                request.session["login_em"] = agora
            elif agora - inicio > settings.CONSOLE_SESSAO_MAXIMA_S:
                nome = request.user.get_username()
                audit.registrar(request, "Sessão encerrada por expiração absoluta", "sucesso",
                                tipo="autenticacao", recurso="sessao", usuario=nome)
                logout(request)
                messages.error(request, "Sessão expirada. Entre novamente.")
                return redirect("login")
        return self.get_response(request)


class AuditoriaMiddleware:
    """Dá a cada requisição um identificador de correlação e registra as consultas.

    As ações com efeito (POST) são registradas pelas próprias views, com a descrição
    do que foi feito. Aqui entram as consultas (GET) e qualquer resposta 403.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.correlacao = str(uuid.uuid4())
        resposta = self.get_response(request)
        try:
            resposta["X-Correlacao"] = request.correlacao
            self._registrar(request, resposta)
        except Exception:
            pass
        return resposta

    def _registrar(self, request, resposta):
        if not request.user.is_authenticated or _SEM_TRILHA.match(request.path):
            return
        codigo = resposta.status_code
        if request.method == "GET" and codigo < 400 and not (300 <= codigo < 400):
            chave = (request.user.pk, request.path, request.GET.urlencode())
            agora = time.time()
            if agora - _vistos.get(chave, 0) < _DEDUP_S:
                return
            _vistos[chave] = agora
            if len(_vistos) > 2000:
                for k in [k for k, t in _vistos.items() if agora - t > _DEDUP_S]:
                    _vistos.pop(k, None)
            audit.registrar(request, f"Consulta {request.path}", "sucesso", tipo="consulta")
        elif codigo == 403:
            audit.registrar(request, f"Acesso proibido {request.method} {request.path}", "negado", tipo="acao")
        elif codigo >= 500:
            audit.registrar(request, f"Erro interno {request.method} {request.path}", "falha", tipo="acao")
