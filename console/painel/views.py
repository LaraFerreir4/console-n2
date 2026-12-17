import csv
import email
import hashlib
import ftplib
import imaplib
import io
import json
import logging
import os
import re
import smtplib
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from email.header import decode_header
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid, parsedate_to_datetime
from functools import wraps

import psutil
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import audit, privop, ssh_ops
from .dhcp_engine import carregar_estado_dhcp, validar_reserva_dhcp, aplicar_estado_dhcp, listar_concessoes_reais, listar_snapshots_dhcp, restaurar_snapshot_dhcp, alterar_reserva_dhcp, situacao_da_reserva, RENEW_TIMER, REBIND_TIMER
from .dns_engine import (
    carregar_estado_dns,
    validar_registro_dns,
    aplicar_estado_dns,
    listar_snapshots_dns,
    restaurar_snapshot_dns,
    consultar_dig_local,
)
from .metrics import get_system_metrics
from .models import EventoAuditoria, PerfilUsuario

log = logging.getLogger("painel.views")

STORAGE_DIR = '/srv/portal/arquivos' if os.path.exists('/srv/portal/arquivos') else os.path.expanduser('~/console/media_files')

RE_NOME_ARQUIVO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
EXT_PERMITIDAS = {"pdf", "txt", "png", "jpg", "jpeg"}
LIMITE_UPLOAD = 20 * 1024 * 1024
RE_EMAIL = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,200}\.?[A-Za-z0-9]$")

# Serviços que o painel pode operar. Nada fora desta lista chega ao systemctl.
SERVICOS_GERENCIADOS = [
    {'id': 'apache2', 'nome': 'Servidor Web (Apache)'},
    {'id': 'postfix', 'nome': 'Servidor SMTP (Postfix)'},
    {'id': 'dovecot', 'nome': 'Servidor IMAP/POP3 (Dovecot)'},
    {'id': 'ssh', 'nome': 'Acesso Remoto (SSH)'},
    {'id': 'vsftpd', 'nome': 'Servidor FTP (vsftpd)'},
    {'id': 'named', 'nome': 'DNS interno (BIND 9)'},
    {'id': 'kea-dhcp4-server', 'nome': 'DHCP (Kea)'},
]
ACOES_SERVICO = {'start': 'iniciar', 'stop': 'parar', 'restart': 'reiniciar'}
ESTADO_ESPERADO = {'start': 'active', 'restart': 'active', 'stop': 'inactive'}

# ==========================================
# 1. FUNÇÕES AUXILIARES E DECORADORES (TOPO)
# ==========================================

def registrar_operacao(request, descricao, status, detalhe=''):
    """Grava a operação na trilha de auditoria persistente (não só na sessão)."""
    audit.registrar(request, descricao, audit.resultado_para(descricao, status), tipo='acao', detalhe=detalhe)


def funcao_do_usuario(request):
    perfil = getattr(request.user, 'perfil', None)
    return perfil.funcao if perfil else 'LEITOR'


def requerer_perfil(perfis_permitidos):
    """Decorator para restringir acesso a views com base no perfil. A recusa é auditada."""
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(request, *args, **kwargs):
            perfil = getattr(request.user, 'perfil', None)
            funcao_codigo = perfil.funcao if perfil else 'LEITOR'

            if funcao_codigo not in perfis_permitidos:
                nome_perfil = perfil.get_funcao_display() if perfil else 'Sem Perfil'
                messages.error(request, f"Acesso negado: O perfil '{nome_perfil}' não tem permissão para esta ação.")
                audit.registrar(request, f"Acesso negado à rota {request.path} (perfil {funcao_codigo})", 'negado', tipo='acao')
                return redirect('dashboard')

            return view_func(request, *args, **kwargs)
        return _wrapped_view
    return decorator

def formatar_data_pt(data_str):
    """Converte datas RFC2822 para o formato 'Qua, 11 nov 2026 00:00'."""
    if not data_str:
        return ""
    try:
        dt = parsedate_to_datetime(data_str)
        dias = {'Mon': 'Seg', 'Tue': 'Ter', 'Wed': 'Qua', 'Thu': 'Qui', 'Fri': 'Sex', 'Sat': 'Sáb', 'Sun': 'Dom'}
        meses = {'Jan': 'jan', 'Feb': 'fev', 'Mar': 'mar', 'Apr': 'abr', 'May': 'mai', 'Jun': 'jun', 
                 'Jul': 'jul', 'Aug': 'ago', 'Sep': 'set', 'Oct': 'out', 'Nov': 'nov', 'Dec': 'dez'}
        
        dia_sem = dias.get(dt.strftime('%a'), dt.strftime('%a'))
        mes_nome = meses.get(dt.strftime('%b'), dt.strftime('%b'))
        return f"{dia_sem}, {dt.day:02d} {mes_nome} {dt.year} {dt.strftime('%H:%M')}"
    except Exception:
        return data_str

def testar_http_apache(url="http://site.empresa.test/"):
    """Testa o Apache, calculando a latência em milissegundos."""
    inicio = time.time()
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Console-N2-Monitor'})
        with urllib.request.urlopen(req, timeout=5) as resp:
            duracao_ms = round((time.time() - inicio) * 1000, 2)
            status_code = resp.getcode()
            status_texto = f"{status_code} OK"
            sucesso = True
    except urllib.error.HTTPError as e:
        duracao_ms = round((time.time() - inicio) * 1000, 2)
        status_code = e.code
        status_texto = f"{e.code} {e.reason}"
        sucesso = False
    except Exception:
        duracao_ms = round((time.time() - inicio) * 1000, 2)
        status_code = 0
        status_texto = "Servidor Indisponível"
        sucesso = False

    return {
        'status_code': status_code,
        'status_texto': status_texto,
        'latencia_ms': duracao_ms,
        'instante': datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
        'sucesso': sucesso
    }



# ==========================================
# 2. AUTENTICAÇÃO E VISÃO GERAL
# ==========================================

def login_view(request):
    if request.user.is_authenticated:
        return redirect('dashboard')
    if request.method == 'POST':
        username = (request.POST.get('username') or '').strip()[:150]
        password = request.POST.get('password') or ''
        origem = audit.ip_origem(request)

        falhas = audit.falhas_de_login_recentes(username, origem, settings.CONSOLE_LOGIN_JANELA_S)
        if falhas >= settings.CONSOLE_LOGIN_MAX_FALHAS:
            audit.registrar(request, 'Login bloqueado por excesso de tentativas', 'negado',
                            tipo='autenticacao', recurso='login', usuario=username)
            minutos = max(1, settings.CONSOLE_LOGIN_JANELA_S // 60)
            messages.error(request, f"Muitas tentativas sem sucesso. Aguarde {minutos} minutos e tente de novo.")
            return render(request, 'painel/login.html', status=429)

        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            request.session['login_em'] = time.time()
            audit.registrar(request, 'Login', 'sucesso', tipo='autenticacao', recurso='login')
            return redirect('dashboard')
        audit.registrar(request, 'Login com credenciais inválidas', 'falha',
                        tipo='autenticacao', recurso='login', usuario=username)
        messages.error(request, "Utilizador ou palavra-passe inválidos.")
    return render(request, 'painel/login.html')


def logout_view(request):
    if request.user.is_authenticated:
        audit.registrar(request, 'Logout', 'sucesso', tipo='autenticacao', recurso='logout')
    logout(request)
    return redirect('login')


@login_required(login_url='login')
def dashboard_view(request):
    perfil = getattr(request.user, 'perfil', None)
    funcao = perfil.get_funcao_display() if perfil else 'Sem Perfil'
    teste_http = testar_http_apache()
    operacoes = audit.operacoes_recentes(request.user.get_username())

    context = {
        'funcao': funcao,
        'teste_http': teste_http,
        'operacoes_recentes': operacoes,
    }
    return render(request, 'painel/dashboard.html', context)


@login_required(login_url='login')
def visao_geral_view(request):
    return redirect('dashboard')


# ==========================================
# 3. SSH: OPERAÇÕES PREDEFINIDAS
# ==========================================

ARQ_HOSTNAME_ORIGINAL = os.path.join(str(settings.BASE_DIR), 'hostname_original.json')


@login_required(login_url='login')
def terminal_ssh_view(request):
    funcao_codigo = funcao_do_usuario(request)
    perfil = getattr(request.user, 'perfil', None)
    can_execute = funcao_codigo in ['ADMIN', 'OPERADOR']
    is_admin = funcao_codigo == 'ADMIN'

    resultado = None
    teste = None
    host_info = None

    if request.method == 'POST':
        acao = request.POST.get('acao', '').strip()
        if not can_execute:
            messages.error(request, "Permissão negada: O perfil Leitor não executa operações SSH.")
            registrar_operacao(request, "Operação SSH bloqueada (Leitor)", "falha")
        elif acao == 'operacao':
            chave = request.POST.get('operacao', '').strip()
            if chave not in ssh_ops.OPERACOES:
                messages.error(request, "Operação desconhecida.")
                registrar_operacao(request, "Operação SSH recusada (fora da lista)", "falha")
            else:
                rotulo = ssh_ops.OPERACOES[chave][0]
                ok, texto = ssh_ops.executar_operacao(chave)
                resultado = {'rotulo': rotulo, 'ok': ok, 'texto': texto}
                registrar_operacao(request, f"Operação SSH '{rotulo}'", "sucesso" if ok else "falha")
        elif acao == 'testar':
            teste = ssh_ops.testar_conexao()
            registrar_operacao(request, "Teste de conexão SSH por chave", "sucesso" if teste['ok'] else "falha",
                               detalhe=teste.get('detalhe', ''))
        elif acao == 'identificar':
            host_info = ssh_ops.identificar_host()
            registrar_operacao(request, "Identificação do host SSH", "sucesso" if host_info.get('impressao') else "falha")
        else:
            messages.error(request, "Ação inválida.")

    codigo, hostname_atual = ssh_ops.executar(['hostnamectl', '--static'], timeout=5)
    if codigo != 0 or not hostname_atual:
        hostname_atual = "Desconhecido"

    cfg = ssh_ops.estado_configuracao() if is_admin else None
    context = {
        'funcao': perfil.get_funcao_display() if perfil else 'Sem Perfil',
        'can_execute': can_execute,
        'is_admin': is_admin,
        'operacoes': [(k, v[0]) for k, v in ssh_ops.OPERACOES.items()],
        'resultado': resultado,
        'teste': teste,
        'host_info': host_info,
        'hostname_atual': hostname_atual,
        'cfg': cfg,
    }
    return render(request, 'painel/ssh.html', context)


def _hostname_original():
    try:
        with open(ARQ_HOSTNAME_ORIGINAL, encoding='utf-8') as f:
            return json.load(f).get('nome')
    except (OSError, ValueError):
        return None


@login_required(login_url='login')
@requerer_perfil(['ADMIN'])
@require_POST
def gerir_hostname_ssh_view(request):
    acao = request.POST.get('acao')
    if acao == 'alterar':
        novo_nome = request.POST.get('novo_nome', '').strip()
        if not ssh_ops.validar_hostname(novo_nome):
            messages.error(request, "Erro: Nome inválido! Use apenas letras, números e hífens.")
            registrar_operacao(request, "Alteração de hostname recusada (nome inválido)", "falha")
            return redirect('terminal_ssh')

        if _hostname_original() is None:
            cod, atual = ssh_ops.executar(['hostnamectl', '--static'], timeout=8)
            if cod == 0 and atual:
                with open(ARQ_HOSTNAME_ORIGINAL, 'w', encoding='utf-8') as f:
                    json.dump({'nome': atual, 'quando': datetime.now().isoformat(timespec='seconds')}, f)
        ok, msg = ssh_ops.alterar_hostname(novo_nome)
        cod, lido = ssh_ops.executar(['hostnamectl', '--static'], timeout=8)
        if ok and lido == novo_nome:
            messages.success(request, f"Hostname alterado para '{novo_nome}' e confirmado por nova consulta SSH.")
            registrar_operacao(request, f"Hostname alterado para '{novo_nome}'", "sucesso")
        else:
            messages.error(request, f"Falha ao alterar o hostname: {msg or 'o nome lido depois não confere'}")
            registrar_operacao(request, "Falha ao alterar hostname por SSH", "falha")

    elif acao == 'restaurar':
        nome_original = _hostname_original()
        if not nome_original:
            messages.error(request, "Não há nome original registrado: o hostname ainda não foi alterado pelo painel.")
            registrar_operacao(request, "Restauração de hostname sem registro do original", "falha")
            return redirect('terminal_ssh')
        ok, msg = ssh_ops.alterar_hostname(nome_original)
        cod, lido = ssh_ops.executar(['hostnamectl', '--static'], timeout=8)
        if ok and lido == nome_original:
            os.remove(ARQ_HOSTNAME_ORIGINAL)
            messages.success(request, f"Hostname restaurado para '{nome_original}' e confirmado.")
            registrar_operacao(request, f"Hostname restaurado para '{nome_original}'", "sucesso")
        else:
            messages.error(request, f"Falha ao restaurar: {msg or 'o nome lido depois não confere'}")
            registrar_operacao(request, "Falha ao restaurar hostname", "falha")
    return redirect('terminal_ssh')


@login_required(login_url='login')
@requerer_perfil(['ADMIN'])
@require_POST
def ssh_config_view(request):
    """Altera MaxAuthTries do OpenSSH: valida o sshd, aplica, confirma nova conexão e desfaz se falhar."""
    acao = request.POST.get('acao', '').strip()
    if acao == 'aplicar':
        ok, msg = ssh_ops.aplicar_maxauthtries(request.POST.get('valor', ''))
        registrar_operacao(request, f"Configuração SSH MaxAuthTries={request.POST.get('valor', '')[:4]}", 'sucesso' if ok else 'falha', detalhe=msg)
    elif acao == 'restaurar':
        ok, msg = ssh_ops.restaurar_configuracao()
        registrar_operacao(request, "Restauração da configuração SSH", 'sucesso' if ok else 'falha', detalhe=msg)
    else:
        ok, msg = False, "Ação inválida."
    (messages.success if ok else messages.error)(request, msg)
    return redirect('terminal_ssh')


# ==========================================
# 4. SERVIÇOS
# ==========================================

def estado_servico(servico):
    try:
        res = subprocess.run(['systemctl', 'is-active', servico], capture_output=True, text=True, timeout=5)
        return res.stdout.strip() or 'unknown'
    except (OSError, subprocess.TimeoutExpired):
        return 'unknown'


@login_required(login_url='login')
def servicos_view(request):
    perfil = getattr(request.user, 'perfil', None)
    funcao_codigo = perfil.funcao if perfil else 'LEITOR'
    can_manage = funcao_codigo in ['ADMIN', 'OPERADOR']

    lista_servicos = []
    for s in SERVICOS_GERENCIADOS:
        status = estado_servico(s['id'])
        lista_servicos.append({'id': s['id'], 'nome': s['nome'], 'ativo': status == 'active', 'status_raw': status})

    context = {
        'funcao': perfil.get_funcao_display() if perfil else 'Sem Perfil',
        'can_manage': can_manage,
        'servicos': lista_servicos,
    }
    return render(request, 'painel/servicos.html', context)


@login_required(login_url='login')
@requerer_perfil(['ADMIN', 'OPERADOR'])
@require_POST
def controlar_servico_view(request, service_name, action):
    permitidos = {s['id'] for s in SERVICOS_GERENCIADOS}
    if service_name not in permitidos or action not in ACOES_SERVICO:
        messages.error(request, "Serviço ou ação fora da lista permitida.")
        registrar_operacao(request, "Controle de serviço recusado (fora da lista)", "falha",
                           detalhe=f"servico={service_name[:40]} acao={action[:20]}")
        return redirect('servicos')

    # parar o SSH tira o canal de administração remota: só o Administrador faz isso
    if service_name == 'ssh' and action == 'stop' and funcao_do_usuario(request) != 'ADMIN':
        messages.error(request, "Acesso negado: só o Administrador pode parar o SSH.")
        registrar_operacao(request, "Parada do SSH negada (perfil sem permissão)", "falha")
        return redirect('servicos')

    res = privop.chamar('servico', action, service_name, timeout=70)
    if not res.get('ok'):
        messages.error(request, f"Erro ao controlar serviço: {res.get('msg') or 'sem detalhe'}")
        registrar_operacao(request, f"Falha ao executar '{action}' em '{service_name}'", "falha", detalhe=res.get('msg', ''))
        return redirect('servicos')
    time.sleep(0.8)
    atual = estado_servico(service_name)
    if atual == ESTADO_ESPERADO[action] or (action == 'stop' and atual in {'inactive', 'failed'}):
        messages.success(request, f"Serviço {service_name}: {ACOES_SERVICO[action]} concluído (estado atual: {atual}).")
        registrar_operacao(request, f"Serviço '{service_name}': {action}", "sucesso")
    else:
        messages.warning(request, f"O comando foi aceito, mas {service_name} está '{atual}', e não '{ESTADO_ESPERADO[action]}'.")
        registrar_operacao(request, f"Serviço '{service_name}': {action} sem o estado esperado ({atual})", "falha")
    return redirect('servicos')


# ==========================================
# 5. CONTAS DO SISTEMA (via helper privilegiado)
# ==========================================

CONTAS_SISTEMA_PROTEGIDAS = {'root', 'vboxuser', 'aluno', 'admin', 'administrador', 'suporte', 'ftpuser',
                             'www-data', 'daemon', 'nobody'}


def provisionar_conta_sistema(username, password):
    """Cria a conta Linux, define a senha e prepara o Maildir. Tudo pelo helper, sem sudo amplo."""
    if username in CONTAS_SISTEMA_PROTEGIDAS:
        return False, "Conta protegida do sistema."
    r = privop.chamar('conta-provisionar', username, entrada=password + "\n", timeout=30)
    return bool(r.get('ok')), r.get('msg', 'Sem resposta do helper.')


def remover_conta_sistema(username):
    """Remove a conta Linux criada pelo console. Contas do sistema são preservadas."""
    if username in CONTAS_SISTEMA_PROTEGIDAS:
        return True, "Conta protegida preservada."
    r = privop.chamar('conta-remover', username, timeout=30)
    return bool(r.get('ok')), r.get('msg', 'Sem resposta do helper.')


# ==========================================
# 6. ARQUIVOS (FTP + Apache) E E-MAIL
# ==========================================

@login_required(login_url='login')
def arquivos_view(request):
    perfil = getattr(request.user, 'perfil', None)
    funcao_codigo = perfil.funcao if perfil else 'LEITOR'
    can_edit = funcao_codigo in ['ADMIN', 'OPERADOR']

    ftp_host = settings.CONSOLE_FTP_HOST
    ftp_user = settings.CONSOLE_FTP_USUARIO
    ftp_pass = settings.CONSOLE_FTP_SENHA
    dir_apache = '/srv/portal/arquivos'
    host_ip = request.get_host().split(':')[0]
    os.makedirs(dir_apache, exist_ok=True)

    if request.method == 'POST':
        acao = request.POST.get('acao', 'upload').strip()

        # 1. UPLOAD VIA FTPLIB + VERIFICAÇÃO SHA256SUM
        if acao == 'upload':
            if not can_edit:
                messages.error(request, "Permissão negada: O perfil 'Leitor' não pode enviar arquivos.")
                registrar_operacao(request, "Upload FTP bloqueado (Leitor)", "falha")
                return redirect('arquivos')

            ficheiro = request.FILES.get('arquivo')
            if not ficheiro:
                messages.error(request, "Selecione um arquivo válido para transferir.")
                return redirect('arquivos')

            nome_seguro = os.path.basename(ficheiro.name).replace(' ', '_')
            extensao = nome_seguro.rsplit('.', 1)[-1].lower() if '.' in nome_seguro else ''
            if not RE_NOME_ARQUIVO.fullmatch(nome_seguro) or extensao not in EXT_PERMITIDAS:
                messages.error(request, "Nome ou tipo não permitido: use letras, números, ponto, hífen ou sublinhado, "
                                        "com extensão pdf, txt, png ou jpg.")
                registrar_operacao(request, "Upload FTP recusado (nome ou tipo não permitido)", "falha")
                return redirect('arquivos')
            if ficheiro.size > LIMITE_UPLOAD:
                messages.error(request, "Arquivo acima do limite de 20 MB.")
                registrar_operacao(request, f"Upload FTP recusado (acima de 20 MB): '{nome_seguro}'", "falha")
                return redirect('arquivos')
            conteudo_bytes = ficheiro.read()
            hash_origem = hashlib.sha256(conteudo_bytes).hexdigest()

            try:
                with ftplib.FTP() as ftp:
                    ftp.connect(ftp_host, 21, timeout=5)
                    ftp.login(ftp_user, ftp_pass)
                    ftp.voidcmd('TYPE I')

                    ftp.storbinary(f'STOR {nome_seguro}', io.BytesIO(conteudo_bytes))

                    buffer_remoto = io.BytesIO()
                    ftp.retrbinary(f'RETR {nome_seguro}', buffer_remoto.write)
                    hash_ftp = hashlib.sha256(buffer_remoto.getvalue()).hexdigest()

                caminho_disco = os.path.join(dir_apache, nome_seguro)
                res_sha = subprocess.run(['sha256sum', caminho_disco], capture_output=True, text=True, timeout=3)
                hash_sistema = res_sha.stdout.split()[0] if res_sha.returncode == 0 else hash_ftp

                integro = (hash_origem == hash_ftp == hash_sistema)
                request.session['ultima_auditoria_ftp'] = {
                    'ficheiro': nome_seguro,
                    'origem': hash_origem,
                    'destino': hash_sistema,
                    'integro': integro,
                }

                if integro:
                    messages.success(request, f"Arquivo '{nome_seguro}' enviado via FTP e validado via sha256sum!")
                    registrar_operacao(request, f"Upload FTP '{nome_seguro}' (SHA-256 OK)", "sucesso")
                else:
                    if os.path.exists(caminho_disco):
                        os.remove(caminho_disco)
                    messages.error(request, f"Falha de integridade SHA-256 em '{nome_seguro}'! Arquivo corrompido descartado.")
                    registrar_operacao(request, f"Falha SHA-256 no upload '{nome_seguro}'", "falha")

            except Exception as e:
                messages.error(request, f"Erro na transferência FTP (vsftpd): {str(e)}")
                registrar_operacao(request, f"Erro FTP no envio de '{nome_seguro}'", "falha")

            return redirect('arquivos')

        # 2. AUDITAR SHA256SUM DE ARQUIVO EXISTENTE
        elif acao == 'verificar_hash':
            nome_arquivo = os.path.basename(request.POST.get('nome_arquivo', '').strip())
            if nome_arquivo and not RE_NOME_ARQUIVO.fullmatch(nome_arquivo):
                messages.error(request, 'Nome de arquivo inválido.')
                registrar_operacao(request, 'Operação de arquivo recusada (nome inválido)', 'falha')
                return redirect('arquivos')
            caminho_disco = os.path.join(dir_apache, nome_arquivo)

            if nome_arquivo and os.path.isfile(caminho_disco):
                try:
                    res_sha = subprocess.run(['sha256sum', caminho_disco], capture_output=True, text=True, timeout=3)
                    hash_disco = res_sha.stdout.split()[0]

                    with ftplib.FTP() as ftp:
                        ftp.connect(ftp_host, 21, timeout=5)
                        ftp.login(ftp_user, ftp_pass)
                        ftp.voidcmd('TYPE I')
                        buffer_ftp = io.BytesIO()
                        ftp.retrbinary(f'RETR {nome_arquivo}', buffer_ftp.write)
                        hash_ftp = hashlib.sha256(buffer_ftp.getvalue()).hexdigest()

                    integro = (hash_disco == hash_ftp)
                    request.session['ultima_auditoria_ftp'] = {
                        'ficheiro': nome_arquivo,
                        'origem': hash_disco,
                        'destino': hash_ftp,
                        'integro': integro,
                    }
                    if integro:
                        messages.success(request, f"Integridade sha256sum confirmada para '{nome_arquivo}'.")
                        registrar_operacao(request, f"Verificação SHA-256 '{nome_arquivo}' OK", "sucesso")
                    else:
                        messages.error(request, f"Divergência de hash detectada em '{nome_arquivo}'!")
                        registrar_operacao(request, f"Divergência SHA-256 em '{nome_arquivo}'", "falha")
                except Exception as e:
                    messages.error(request, f"Erro ao verificar '{nome_arquivo}': {str(e)}")

            return redirect('arquivos')

        # 3. EXCLUIR ARQUIVO VIA FTPLIB
        elif acao == 'excluir':
            if not can_edit:
                messages.error(request, "Permissão negada: O perfil 'Leitor' não pode excluir arquivos.")
                registrar_operacao(request, "Exclusão FTP bloqueada (Leitor)", "falha")
                return redirect('arquivos')

            nome_arquivo = os.path.basename(request.POST.get('nome_arquivo', '').strip())
            if nome_arquivo and not RE_NOME_ARQUIVO.fullmatch(nome_arquivo):
                messages.error(request, 'Nome de arquivo inválido.')
                registrar_operacao(request, 'Operação de arquivo recusada (nome inválido)', 'falha')
                return redirect('arquivos')
            if nome_arquivo:
                try:
                    with ftplib.FTP() as ftp:
                        ftp.connect(ftp_host, 21, timeout=5)
                        ftp.login(ftp_user, ftp_pass)
                        ftp.delete(nome_arquivo)
                    messages.success(request, f"Arquivo '{nome_arquivo}' excluído via FTP.")
                    registrar_operacao(request, f"Arquivo '{nome_arquivo}' excluído via FTP", "sucesso")
                except Exception as e:
                    messages.error(request, f"Erro ao excluir '{nome_arquivo}' via FTP: {str(e)}")
                    registrar_operacao(request, f"Falha ao excluir '{nome_arquivo}'", "falha")

            return redirect('arquivos')

        # 4. DOWNLOAD DE ARQUIVO VIA FTPLIB
        elif acao == 'download':
            nome_arquivo = os.path.basename(request.POST.get('nome_arquivo', '').strip())
            if nome_arquivo and not RE_NOME_ARQUIVO.fullmatch(nome_arquivo):
                messages.error(request, 'Nome de arquivo inválido.')
                registrar_operacao(request, 'Operação de arquivo recusada (nome inválido)', 'falha')
                return redirect('arquivos')
            if nome_arquivo:
                try:
                    with ftplib.FTP() as ftp:
                        ftp.connect(ftp_host, 21, timeout=5)
                        ftp.login(ftp_user, ftp_pass)
                        ftp.voidcmd('TYPE I')
                        buffer_ftp = io.BytesIO()
                        ftp.retrbinary(f'RETR {nome_arquivo}', buffer_ftp.write)

                    registrar_operacao(request, f"Download FTP '{nome_arquivo}'", "sucesso")
                    response = HttpResponse(buffer_ftp.getvalue(), content_type='application/octet-stream')
                    response['Content-Disposition'] = f'attachment; filename="{nome_arquivo}"'
                    return response
                except Exception as e:
                    messages.error(request, f"Erro ao baixar '{nome_arquivo}' via FTP: {str(e)}")
                    registrar_operacao(request, f"Falha no download de '{nome_arquivo}'", "falha")

            return redirect('arquivos')

    auditoria_sha256 = request.session.pop('ultima_auditoria_ftp', None)

    res_vsftpd = subprocess.run(['systemctl', 'is-active', 'vsftpd'], capture_output=True, text=True)
    vsftpd_ativo = (res_vsftpd.stdout.strip() == 'active')

    arquivos_lista = []
    try:
        for nome in sorted(os.listdir(dir_apache)):
            caminho = os.path.join(dir_apache, nome)
            if os.path.isfile(caminho):
                tamanho_bytes = os.path.getsize(caminho)
                if tamanho_bytes < 1024:
                    tamanho_fmt = f"{tamanho_bytes} B"
                elif tamanho_bytes < 1024 * 1024:
                    tamanho_fmt = f"{tamanho_bytes / 1024:.1f} KB"
                else:
                    tamanho_fmt = f"{tamanho_bytes / (1024 * 1024):.2f} MB"

                with open(caminho, 'rb') as f_bin:
                    sha256_val = hashlib.sha256(f_bin.read()).hexdigest()

                arquivos_lista.append({
                    'nome': nome,
                    'tamanho': tamanho_fmt,
                    'sha256': sha256_val,
                    'url_apache': f"http://{host_ip}/arquivos/{nome}",
                })
    except Exception as e:
        messages.error(request, f"Erro ao ler /srv/portal/arquivos: {str(e)}")

    context = {
        'funcao': perfil.get_funcao_display() if perfil else 'Sem Perfil',
        'can_edit': can_edit,
        'arquivos': arquivos_lista,
        'vsftpd_ativo': vsftpd_ativo,
        'auditoria_sha256': auditoria_sha256,
        'url_diretorio_apache': f"http://{host_ip}/arquivos/",
    }
    return render(request, 'painel/arquivos.html', context)


@login_required(login_url='login')
def email_view(request):
    perfil = getattr(request.user, 'perfil', None)
    funcao_codigo = perfil.funcao if perfil else 'LEITOR'
    can_send = funcao_codigo in ['ADMIN', 'OPERADOR']

    # Vincula dinamicamente à conta do utilizador autenticado no Django
    usuario_imap = request.user.username
    senha_imap = settings.CONSOLE_IMAP_SENHA
    host_servidor = '127.0.0.1'
    usuario_email = f"{usuario_imap}@empresa.test"
    caixa_entrada = []
    caixa_saida = []

    def extrair_mensagens(imap_conn, pasta):
        lista = []
        status, _ = imap_conn.select(pasta, readonly=True)
        if status == 'OK':
            _, data = imap_conn.search(None, 'ALL')
            email_ids = data[0].split()
            if email_ids:
                ultimos_ids = email_ids[-15:]
                ids_batch = b','.join(ultimos_ids)
                _, fetch_data = imap_conn.fetch(ids_batch, '(BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE)])')

                for response_part in reversed(fetch_data):
                    if isinstance(response_part, tuple):
                        msg_obj = email.message_from_bytes(response_part[1])
                        subject_raw = msg_obj.get('Subject', 'Sem Assunto')
                        subject_headers = decode_header(subject_raw)
                        subject = ""
                        for sub, encoding in subject_headers:
                            if isinstance(sub, bytes):
                                subject += sub.decode(encoding or 'utf-8', errors='ignore')
                            else:
                                subject += sub

                        data_raw = msg_obj.get('Date', '')
                        lista.append({
                            'remetente': msg_obj.get('From', 'Desconhecido'),
                            'destinatario': msg_obj.get('To', 'Desconhecido'),
                            'assunto': subject or 'Sem Assunto',
                            'data': formatar_data_pt(data_raw),
                        })
        return lista

    try:
        imap_read = imaplib.IMAP4(host_servidor, 143)
        imap_read.login(usuario_imap, senha_imap)

        pasta_saida = 'Sent'
        status_list, mailboxes = imap_read.list()
        if status_list == 'OK' and mailboxes:
            for mb in mailboxes:
                mb_str = mb.decode('utf-8', errors='ignore')
                if 'Enviados' in mb_str:
                    pasta_saida = 'Enviados'
                    break
                elif 'INBOX.Sent' in mb_str:
                    pasta_saida = 'INBOX.Sent'
                    break

        caixa_entrada = extrair_mensagens(imap_read, 'INBOX')
        caixa_saida = extrair_mensagens(imap_read, pasta_saida)
        imap_read.logout()
    except Exception as e:
        print(f"Erro ao ler caixas IMAP de {usuario_imap}: {e}")

    if request.method == 'POST':
        if not can_send:
            messages.error(request, "Permissão negada: O perfil 'Leitor' não pode enviar e-mails.")
            registrar_operacao(request, "Envio de e-mail bloqueado (Leitor)", "falha")
            return redirect('email')

        # Remetente fixo vinculado à conta logada
        remetente = usuario_email
        destinatario = request.POST.get('destinatario', '').strip()
        assunto = (request.POST.get('assunto', '').strip() or 'Sem Assunto').replace('\r', ' ').replace('\n', ' ')[:200]
        mensagem = request.POST.get('mensagem', '').strip()

        if destinatario and not RE_EMAIL.fullmatch(destinatario):
            messages.error(request, "Destinatário inválido: informe um único endereço, como suporte@empresa.test.")
            registrar_operacao(request, "Envio de e-mail recusado (destinatário inválido)", "falha")
            return redirect('email')

        if destinatario and mensagem:
            msg = MIMEText(mensagem, 'plain', 'utf-8')
            msg['Subject'] = assunto
            msg['From'] = remetente
            msg['To'] = destinatario
            msg['Date'] = formatdate(localtime=True)
            msg['Message-ID'] = make_msgid(domain='empresa.test')

            smtp_sucesso = False
            try:
                with smtplib.SMTP(host_servidor, 25, timeout=5) as server:
                    server.send_message(msg)
                smtp_sucesso = True
            except Exception as e:
                messages.error(request, f"Erro SMTP (Envio falhou): {str(e)}")
                registrar_operacao(request, f"Falha SMTP ao enviar para '{destinatario}'", "falha")
                return redirect('email')

            if smtp_sucesso:
                try:
                    imap_store = imaplib.IMAP4(host_servidor, 143)
                    imap_store.login(usuario_imap, senha_imap)
                    pasta_dest = 'Sent'
                    status_list, mailboxes = imap_store.list()
                    if status_list == 'OK' and mailboxes:
                        for mb in mailboxes:
                            mb_str = mb.decode('utf-8', errors='ignore')
                            if 'Enviados' in mb_str:
                                pasta_dest = 'Enviados'
                                break
                            elif 'INBOX.Sent' in mb_str:
                                pasta_dest = 'INBOX.Sent'
                                break

                    st_sel, _ = imap_store.select(pasta_dest)
                    if st_sel != 'OK':
                        imap_store.create(pasta_dest)
                        imap_store.select(pasta_dest)

                    imap_store.append(pasta_dest, '\\Seen', imaplib.Time2Internaldate(time.time()), msg.as_bytes())
                    imap_store.logout()
                    messages.success(request, f"E-mail enviado de {remetente} para {destinatario}!")
                    registrar_operacao(request, f"E-mail enviado para '{destinatario}'", "sucesso")
                except Exception as e_imap:
                    messages.warning(request, f"E-mail entregue via SMTP, mas falhou ao salvar na Caixa de Saída: {str(e_imap)}")
                    registrar_operacao(request, "E-mail enviado por SMTP, falha de cópia IMAP", "falha")

        return redirect('email')

    context = {
        'funcao': perfil.get_funcao_display() if perfil else 'Sem Perfil',
        'can_send': can_send,
        'usuario_email': usuario_email,
        'caixa_entrada': caixa_entrada,
        'caixa_saida': caixa_saida,
    }
    return render(request, 'painel/email.html', context)


# ==========================================
# 7. USUÁRIOS, LOGS, MÉTRICAS, DNS E DHCP
# ==========================================

@login_required(login_url='login')
@requerer_perfil(['ADMIN'])
def gerir_perfis_view(request):
    perfil = getattr(request.user, 'perfil', None)

    if request.method == 'POST':
        acao = request.POST.get('acao', '').strip()

        # 1. CRIAR UTILIZADOR (DJANGO + LINUX + MAILDIR)
        if acao == 'criar':
            username = request.POST.get('username', '').strip().lower()
            email_user = request.POST.get('email', '').strip()
            password = request.POST.get('password', '').strip()
            funcao_nova = request.POST.get('funcao', 'LEITOR').strip()

            nome_valido = username.replace('_', '').replace('-', '').isalnum()
            if not username or len(username) < 3 or not nome_valido or not username[0].isalpha():
                messages.error(request, "Nome inválido: comece com uma letra e use pelo menos 3 caracteres (letras, números, '-' ou '_').")
                registrar_operacao(request, "Criação de utilizador falhou (nome inválido)", "falha")
            elif username in CONTAS_SISTEMA_PROTEGIDAS:
                messages.error(request, f"O nome '{username}' é reservado pelo sistema.")
            elif len(password) < 8 or ':' in password or password.lower() == username:
                messages.error(request, "A palavra-passe deve ter pelo menos 8 caracteres, sem dois-pontos, e diferente do nome.")
                registrar_operacao(request, "Criação de utilizador falhou (senha fraca)", "falha")
            elif funcao_nova not in ['ADMIN', 'OPERADOR', 'LEITOR']:
                messages.error(request, "Perfil de acesso inválido.")
            elif User.objects.filter(username=username).exists():
                messages.error(request, f"O utilizador '{username}' já existe no sistema.")
                registrar_operacao(request, f"Criação de '{username}' bloqueada (já existe)", "falha")
            else:
                ok_sistema, msg_sistema = provisionar_conta_sistema(username, password)
                if not ok_sistema:
                    messages.error(request, f"Falha ao criar conta no Debian: {msg_sistema}")
                    registrar_operacao(request, f"Erro ao provisionar '{username}' no Linux", "falha")
                    return redirect('gerir_perfis')

                novo_user = User.objects.create_user(
                    username=username,
                    email=email_user or f"{username}@empresa.test",
                    password=password
                )
                if funcao_nova == 'ADMIN':
                    novo_user.is_staff = True
                    novo_user.save()

                PerfilUsuario.objects.update_or_create(
                    user=novo_user,
                    defaults={'funcao': funcao_nova}
                )
                messages.success(
                    request,
                    f"Utilizador '{username}' ({funcao_nova}) criado no painel e sincronizado com o Debian/Maildir!"
                )
                registrar_operacao(request, f"Utilizador '{username}' criado ({funcao_nova} + Linux/Maildir)", "sucesso")

        # 2. ALTERAR PERFIL DE UTILIZADOR EXISTENTE
        elif acao == 'alterar_perfil':
            user_id = request.POST.get('user_id')
            nova_funcao = request.POST.get('nova_funcao', '').strip()
            alvo = User.objects.filter(id=user_id).first()

            if not alvo or nova_funcao not in ['ADMIN', 'OPERADOR', 'LEITOR']:
                messages.error(request, "Dados inválidos para alteração de perfil.")
            elif alvo.id == request.user.id and nova_funcao != 'ADMIN':
                messages.error(request, "Não pode remover o perfil Administrador da sua própria conta ativa.")
                registrar_operacao(request, "Auto-rebaixamento de Admin bloqueado", "falha")
            else:
                alvo.is_staff = (nova_funcao == 'ADMIN')
                alvo.save()
                PerfilUsuario.objects.update_or_create(
                    user=alvo,
                    defaults={'funcao': nova_funcao}
                )
                messages.success(request, f"Perfil de '{alvo.username}' atualizado para {nova_funcao}.")
                registrar_operacao(request, f"Perfil de '{alvo.username}' alterado para {nova_funcao}", "sucesso")

        # 3. EXCLUIR UTILIZADOR (DJANGO + LINUX)
        elif acao == 'excluir':
            user_id = request.POST.get('user_id')
            alvo = User.objects.filter(id=user_id).first()

            if not alvo:
                messages.error(request, "Utilizador não encontrado.")
            elif alvo.id == request.user.id or alvo.username in CONTAS_SISTEMA_PROTEGIDAS:
                messages.error(request, "Operação bloqueada: Não é permitido excluir esta conta protegida.")
                registrar_operacao(request, f"Exclusão de '{alvo.username}' bloqueada", "falha")
            else:
                nome_removido = alvo.username
                ok_rm, msg_rm = remover_conta_sistema(nome_removido)
                if not ok_rm:
                    messages.error(request, f"Falha ao remover a conta no Debian: {msg_rm}")
                    registrar_operacao(request, f"Exclusão de '{nome_removido}' falhou no Linux", "falha")
                    return redirect('gerir_perfis')
                alvo.delete()
                messages.success(request, f"Utilizador '{nome_removido}' removido do painel. {msg_rm}")
                registrar_operacao(request, f"Utilizador '{nome_removido}' excluído (Painel + Linux)", "sucesso")

        return redirect('gerir_perfis')

    utilizadores = User.objects.select_related('perfil').all().order_by('id')
    context = {
        'funcao': perfil.get_funcao_display() if perfil else 'Administrador',
        'utilizadores': utilizadores,
    }
    return render(request, 'painel/perfis.html', context)


def obter_logs_sistema(log_type='syslog', busca='', max_linhas=100):
    """Lê os logs gerais, de autenticação, de pacotes ou filtrados por serviço."""
    log_file_map = {
        'syslog': '/var/log/syslog',
        'auth': '/var/log/auth.log',
        'dpkg': '/var/log/dpkg.log',
    }

    servicos_journal = {
        'apache2': ['journalctl', '-u', 'apache2', '-n', str(max_linhas), '--no-pager'],
        'vsftpd': ['journalctl', '-u', 'vsftpd', '-n', str(max_linhas), '--no-pager'],
        'postfix': ['journalctl', '-u', 'postfix', '-n', str(max_linhas), '--no-pager'],
        'dovecot': ['journalctl', '-u', 'dovecot', '-n', str(max_linhas), '--no-pager'],
        'console': ['journalctl', '-u', 'console', '-n', str(max_linhas), '--no-pager'],
        'ssh': ['journalctl', '-u', 'ssh', '-n', str(max_linhas), '--no-pager'],
        'named': ['journalctl', '-u', 'named', '-n', str(max_linhas), '--no-pager'],
        'kea-dhcp4-server': ['journalctl', '-u', 'kea-dhcp4-server', '-n', str(max_linhas), '--no-pager'],
    }

    lines = []

    if log_type in log_file_map:
        target_file = log_file_map[log_type]
        if os.path.exists(target_file):
            try:
                with open(target_file, 'r', encoding='utf-8', errors='ignore') as f:
                    lines = [l.rstrip('\n') for l in f.readlines()[-max_linhas:]]
            except PermissionError:
                lines = ["Erro de permissão: O utilizador do Django não tem acesso a ler este arquivo."]
            except Exception as e:
                lines = [f"Erro ao ler arquivo de logs: {str(e)}"]
        else:
            try:
                cmd = (
                    ["journalctl", "_COMM=sshd", "_COMM=sudo", "_COMM=su", "_COMM=login", "-n", str(max_linhas), "--no-pager"]
                    if log_type == 'auth'
                    else ["journalctl", "-n", str(max_linhas), "--no-pager"]
                )
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
                output = res.stdout if res.stdout else res.stderr
                lines = output.strip().split('\n') if output.strip() else ["Nenhum registo retornado."]
            except Exception as e:
                lines = [f"Erro ao consultar journalctl: {str(e)}"]

    elif log_type in servicos_journal:
        try:
            res = subprocess.run(servicos_journal[log_type], capture_output=True, text=True, timeout=5)
            output = res.stdout if res.stdout else res.stderr
            if output and "-- No entries --" not in output:
                lines = [l for l in output.strip().split('\n') if l.strip()]

            # Complementa com logs em arquivo do Apache ou vsftpd, se existirem
            if log_type == 'apache2' and os.path.exists('/var/log/apache2/error.log'):
                with open('/var/log/apache2/error.log', 'r', encoding='utf-8', errors='ignore') as f:
                    erros_apache = [f"[error.log] {l.rstrip()}" for l in f.readlines()[-40:]]
                    lines.extend(erros_apache)
            elif log_type == 'vsftpd' and os.path.exists('/var/log/vsftpd.log'):
                with open('/var/log/vsftpd.log', 'r', encoding='utf-8', errors='ignore') as f:
                    logs_ftp = [f"[vsftpd.log] {l.rstrip()}" for l in f.readlines()[-50:]]
                    lines.extend(logs_ftp)

            if not lines:
                lines = [f"Nenhum registo encontrado para o serviço '{log_type}'."]
        except Exception as e:
            lines = [f"Erro ao consultar logs do serviço '{log_type}': {str(e)}"]
    else:
        lines = ["Categoria de log inválida."]

    if busca:
        termo = busca.lower()
        lines = [l for l in lines if termo in l.lower()]

    lines.reverse()
    return lines[:max_linhas]


@login_required(login_url='login')
def logs_view(request):
    perfil = getattr(request.user, 'perfil', None)
    log_type = request.GET.get('type', 'syslog')
    lines = obter_logs_sistema(log_type=log_type)

    context = {
        'funcao': perfil.get_funcao_display() if perfil else 'Sem Perfil',
        'log_type': log_type,
        'log_lines': lines,
    }
    return render(request, 'painel/logs.html', context)


@login_required(login_url='login')
def api_logs_view(request):
    log_type = request.GET.get('type', 'syslog')
    busca = request.GET.get('busca', '').strip()
    lines = obter_logs_sistema(log_type=log_type, busca=busca)

    return JsonResponse({
        'lines': lines,
        'log_type': log_type,
        'total': len(lines),
        'hora': datetime.now().strftime("%H:%M:%S"),
    })


@login_required(login_url='login')
def api_metrics_view(request):
    """Retorna as métricas completas de hardware para os cartões do topo."""
    metrics = get_system_metrics()
    return JsonResponse(metrics)


@login_required(login_url='login')
def api_metricas_view(request):
    """Retorna amostras instantâneas de CPU/RAM para o Chart.js."""
    cpu_amostra = psutil.cpu_percent(interval=None)
    ram_amostra = psutil.virtual_memory().percent
    hora_atual = datetime.now().strftime("%H:%M:%S")
    return JsonResponse({'cpu': cpu_amostra, 'ram': ram_amostra, 'hora': hora_atual})


@login_required(login_url='login')
def api_teste_http(request):
    """Endpoint chamado pelo JavaScript/AJAX para atualizar o status do Apache."""
    dados = testar_http_apache()
    return JsonResponse(dados)


@login_required(login_url='login')
def dns_view(request):
    perfil = getattr(request.user, 'perfil', None)
    funcao_codigo = perfil.funcao if perfil else 'LEITOR'
    is_admin = (funcao_codigo == 'ADMIN')

    estado_dns = carregar_estado_dns()
    resultado_dig = None

    if request.method == 'POST':
        acao = request.POST.get('acao', '').strip()

        if acao == 'testar_dig':
            fqdn = request.POST.get('fqdn', 'site.empresa.test').strip()
            tipo = request.POST.get('tipo_dig', 'A').strip()
            if not re.fullmatch(r'[A-Za-z0-9._-]{1,253}', fqdn) or tipo not in {'A', 'AAAA', 'MX', 'NS', 'PTR', 'SOA', 'TXT', 'CNAME'}:
                messages.error(request, 'Consulta recusada: nome ou tipo inválido.')
                registrar_operacao(request, 'Consulta DNS recusada (entrada inválida)', 'falha')
                return redirect('dns')
            resultado_dig = consultar_dig_local(fqdn, tipo)
            registrar_operacao(request, f"Consulta DNS {tipo} {fqdn}", 'sucesso')

        elif acao in {'adicionar', 'editar', 'remover', 'restaurar'}:
            if not is_admin:
                messages.error(request, "Permissão negada: Apenas Administradores podem alterar registos DNS.")
                registrar_operacao(request, f"Alteração DNS '{acao}' bloqueada", "falha")
                return redirect('dns')

            if acao == 'adicionar':
                zona = request.POST.get('zona', 'DIRETA').strip()
                nome = request.POST.get('nome', '').strip()
                tipo = request.POST.get('tipo', 'A').strip()
                valor = request.POST.get('valor', '').strip()
                prio = request.POST.get('prioridade', '').strip()

                ok, msg, reg_validado = validar_registro_dns(zona, nome, tipo, valor, prio, estado_dns['records'])
                if not ok:
                    messages.error(request, msg)
                    registrar_operacao(request, f"Registo DNS inválido recusado ({nome})", "falha")
                else:
                    novo_id = max([r['id'] for r in estado_dns['records']], default=0) + 1
                    reg_validado['id'] = novo_id
                    estado_dns['records'].append(reg_validado)
                    ok_ap, msg_ap = aplicar_estado_dns(estado_dns, salvar_snapshot=True)
                    if ok_ap:
                        messages.success(request, f"Registo '{nome}' ({tipo}) criado. {msg_ap}")
                        registrar_operacao(request, f"Registo DNS '{nome}' ({tipo}) adicionado", "sucesso")
                    else:
                        messages.error(request, msg_ap)
                        registrar_operacao(request, f"Falha ao aplicar DNS '{nome}'", "falha")

            elif acao == 'editar':
                try:
                    reg_id = int(request.POST.get('reg_id', 0))
                except ValueError:
                    messages.error(request, 'Identificador de registro inválido.')
                    registrar_operacao(request, 'Alteração de registro DNS recusada (id inválido)', 'falha')
                    return redirect('dns')
                alvo = next((r for r in estado_dns['records'] if r['id'] == reg_id), None)
                if alvo is None:
                    messages.error(request, 'Registro não encontrado.')
                    registrar_operacao(request, f'Alteração de registro DNS recusada (#{reg_id} inexistente)', 'falha')
                    return redirect('dns')
                novo_valor = request.POST.get('valor', '').strip()
                prio = request.POST.get('prioridade', alvo.get('prioridade') or '')
                ok, msg, reg_validado = validar_registro_dns(alvo['zona'], alvo['nome'], alvo['tipo'], novo_valor, prio,
                                                            estado_dns['records'], ignorar_id=reg_id)
                if not ok:
                    messages.error(request, msg)
                    registrar_operacao(request, f"Alteração do registro DNS #{reg_id} recusada (valor inválido)", "falha", detalhe=msg)
                else:
                    valor_antigo = alvo['valor']
                    reg_validado['id'] = reg_id
                    estado_dns['records'] = [reg_validado if r['id'] == reg_id else r for r in estado_dns['records']]
                    ok_ap, msg_ap = aplicar_estado_dns(estado_dns, salvar_snapshot=True)
                    if ok_ap:
                        messages.success(request, f"Registro '{alvo['nome']}' ({alvo['tipo']}) alterado. {msg_ap}")
                        registrar_operacao(request, f"Registo DNS #{reg_id} '{alvo['nome']}' alterado", "sucesso",
                                           detalhe=f"valor {valor_antigo} -> {reg_validado['valor']}")
                    else:
                        messages.error(request, msg_ap)
                        registrar_operacao(request, f"Falha ao aplicar a alteração do DNS #{reg_id}", "falha", detalhe=msg_ap)

            elif acao == 'remover':
                try:
                    reg_id = int(request.POST.get('reg_id', 0))
                except ValueError:
                    messages.error(request, 'Identificador de registro inválido.')
                    registrar_operacao(request, 'Remoção de registro DNS recusada (id inválido)', 'falha')
                    return redirect('dns')
                estado_dns['records'] = [r for r in estado_dns['records'] if r['id'] != reg_id]
                ok_ap, msg_ap = aplicar_estado_dns(estado_dns, salvar_snapshot=True)
                if ok_ap:
                    messages.success(request, f"Registo removido. {msg_ap}")
                    registrar_operacao(request, f"Registo DNS #{reg_id} removido", "sucesso")
                else:
                    messages.error(request, msg_ap)

            elif acao == 'restaurar':
                snap = request.POST.get('snapshot', '').strip()
                ok_r, msg_r = restaurar_snapshot_dns(snap)
                if ok_r:
                    messages.success(request, f"Snapshot '{snap}' restaurado! {msg_r}")
                    registrar_operacao(request, f"Zona DNS restaurada ({snap})", "sucesso")
                else:
                    messages.error(request, msg_r)
                    registrar_operacao(request, f"Falha ao restaurar zona DNS ({snap})", "falha")

            return redirect('dns')

    res_bind = subprocess.run(['systemctl', 'is-active', 'named'], capture_output=True, text=True)
    bind_ativo = (res_bind.stdout.strip() == 'active')

    res_logs = subprocess.run(['journalctl', '-u', 'named', '-n', '15', '--no-pager'], capture_output=True, text=True)
    logs_bind = res_logs.stdout.strip() if res_logs.returncode == 0 else "Sem logs recentes."

    context = {
        'funcao': perfil.get_funcao_display() if perfil else 'Sem Perfil',
        'is_admin': is_admin,
        'bind_ativo': bind_ativo,
        'serial_atual': estado_dns['serial'],
        'records': estado_dns['records'],
        'snapshots': listar_snapshots_dns(),
        'resultado_dig': resultado_dig,
        'logs_bind': logs_bind,
    }
    return render(request, 'painel/dns.html', context)


@login_required(login_url="login")
def dhcp_view(request):
    perfil = getattr(request.user, "perfil", None)
    is_admin = ((perfil.funcao if perfil else "LEITOR") == "ADMIN")
    est = carregar_estado_dhcp()
    if request.method == "POST":
        acao = request.POST.get("acao", "").strip()
        if not is_admin:
            messages.error(request, "Permissao negada: Apenas Administradores alteram reservas DHCP.")
            registrar_operacao(request, f"Alteração DHCP '{acao}' negada", "falha")
            return redirect("dhcp")
        if acao == "adicionar_reserva":
            ok, msg, res_v = validar_reserva_dhcp(request.POST.get("mac", ""), request.POST.get("ip", ""), request.POST.get("hostname", ""), est["reservations"])
            if not ok:
                messages.error(request, msg)
                registrar_operacao(request, "Reserva DHCP recusada (validação)", "falha", detalhe=msg)
            else:
                est["reservations"].append(res_v)
                ok_a, msg_a = aplicar_estado_dhcp(est, True)
                messages.success(request, msg_a) if ok_a else messages.error(request, msg_a)
                registrar_operacao(request, f"Reserva DHCP {res_v['mac']} -> {res_v['ip']}", "sucesso" if ok_a else "falha")
        elif acao == "alterar_reserva":
            mac_orig = request.POST.get("mac_original", "").strip().lower()
            ok, msg, novo = alterar_reserva_dhcp(est, mac_orig, request.POST.get("mac", ""), request.POST.get("ip", ""), request.POST.get("hostname", ""))
            if not ok:
                messages.error(request, msg)
                registrar_operacao(request, "Alteração de reserva DHCP recusada", "falha", detalhe=msg)
            else:
                antes = next(r for r in est["reservations"] if r["mac"] == mac_orig)
                depois = next(r for r in novo["reservations"] if r not in est["reservations"])
                ok_a, msg_a = aplicar_estado_dhcp(novo, True)
                if ok_a:
                    sit = situacao_da_reserva(antes, listar_concessoes_reais(est["reservations"]))
                    aviso = (" Há concessão ativa de %s até %s: o cliente mantém esse endereço até renovar (a renovação começa em %d s) "
                             "e só então recebe o da nova reserva." % (sit["ip"], sit["validade"], RENEW_TIMER)) if sit["ativa"] else ""
                    messages.success(request, msg_a + aviso)
                else:
                    messages.error(request, msg_a + " A configuração anterior foi preservada.")
                registrar_operacao(request, f"Reserva DHCP alterada {antes['mac']} {antes['ip']} -> {depois['mac']} {depois['ip']}", "sucesso" if ok_a else "falha")
        elif acao == "remover_reserva":
            mac_rem = request.POST.get("mac", "").strip().lower()
            removida = next((r for r in est["reservations"] if r["mac"] == mac_rem), None)
            est["reservations"] = [r for r in est["reservations"] if r["mac"] != mac_rem]
            ok_a, msg_a = aplicar_estado_dhcp(est, True)
            if ok_a and removida is not None:
                sit = situacao_da_reserva(removida, listar_concessoes_reais([removida]))
                if sit["ativa"]:
                    msg_a += (" A concessão ativa de %s continua válida até %s: remover a reserva não a revoga." % (sit["ip"], sit["validade"]))
            messages.success(request, msg_a) if ok_a else messages.error(request, msg_a)
            registrar_operacao(request, f"Reserva DHCP removida ({mac_rem[:17]})", "sucesso" if ok_a else "falha")
        elif acao == "restaurar":
            ok_r, msg_r = restaurar_snapshot_dhcp(request.POST.get("snapshot", "").strip())
            messages.success(request, msg_r) if ok_r else messages.error(request, msg_r)
            registrar_operacao(request, "Snapshot DHCP restaurado", "sucesso" if ok_r else "falha")
        return redirect("dhcp")
    concessoes = listar_concessoes_reais(est["reservations"])
    reservas_vista = [dict(r, situacao=situacao_da_reserva(r, concessoes)) for r in est["reservations"]]
    kea_ativo = (subprocess.run(["systemctl", "is-active", "kea-dhcp4-server"], capture_output=True, text=True).stdout.strip() == "active")
    logs_kea = subprocess.run(["journalctl", "-u", "kea-dhcp4-server", "-n", "15", "--no-pager"], capture_output=True, text=True).stdout.strip()
    return render(request, "painel/dhcp.html", {"funcao": perfil.get_funcao_display() if perfil else "Sem Perfil", "is_admin": is_admin, "kea_ativo": kea_ativo, "estado": est, "concessoes": concessoes, "reservas": reservas_vista, "renew_timer": RENEW_TIMER, "rebind_timer": REBIND_TIMER, "snapshots": listar_snapshots_dhcp(), "logs_kea": logs_kea})



# ==========================================
# 8. LABORATÓRIO VIRTUAL (VDI)
# ==========================================

RE_AGENTE_URL = re.compile(r"^http://(10\.0\.2\.2|127\.0\.0\.1|localhost|192\.168\.\d{1,3}\.\d{1,3}):\d{2,5}/?$")


@login_required(login_url="login")
def lab_view(request):
    from .lab_engine import (carregar_lab, salvar_lab, chamar_agente, criar_vm_lab, remover_registo_lab,
                             achar_alocacao, pode_operar, token_efetivo, PERFIS_HW, EM_ANDAMENTO,
                             reconciliar, reservar_para_ligar, definir_reserva, sincronizar_com_host,
                             consumo_instancias, instrucoes_acesso, limites, reservado, metricas_host)
    perfil = getattr(request.user, "perfil", None)
    func_cod = perfil.funcao if perfil else "LEITOR"
    pode_gerir = (func_cod in {"ADMIN", "OPERADOR"})
    usuario = request.user.get_username()
    est = carregar_lab()
    if request.method == "POST":
        acao = request.POST.get("acao", "").strip()
        if acao == "config_agente":
            if func_cod != "ADMIN":
                messages.error(request, "Permissao negada: apenas Administradores alteram o agente.")
                registrar_operacao(request, "Alteração do agente VirtualBox negada", "falha")
                return redirect("lab")
            url = request.POST.get("agent_url", est["agent_url"]).strip()
            if not RE_AGENTE_URL.fullmatch(url):
                messages.error(request, "URL do agente recusada: use http://<IP da rede do laboratório>:<porta>.")
                registrar_operacao(request, "URL do agente VirtualBox recusada", "falha")
                return redirect("lab")
            est["agent_url"] = url.rstrip("/")
            base = request.POST.get("base_vm", est["base_vm"]).strip()
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,60}", base):
                messages.error(request, "Nome da VM base inválido.")
                return redirect("lab")
            est["base_vm"] = base
            novo_token = request.POST.get("token", "").strip()
            if novo_token and not settings.CONSOLE_LAB_TOKEN:
                est["token"] = novo_token
            salvar_lab(est)
            messages.success(request, "Parametros do agente VirtualBox atualizados.")
            registrar_operacao(request, "Parâmetros do agente VirtualBox atualizados", "sucesso")
            return redirect("lab")
        if not pode_gerir:
            messages.error(request, "Permissao negada: Perfil Leitor apenas visualiza o laboratorio.")
            registrar_operacao(request, "Ação no laboratório negada (Leitor)", "falha")
            return redirect("lab")
        if acao == "criar_vm":
            slug_in = request.POST.get("slug", "")
            ok, msg = criar_vm_lab(usuario, slug_in, request.POST.get("perfil_hw", "LEVE"), request.POST.get("ttl", 60), assincrono=True)
            messages.success(request, msg) if ok else messages.error(request, msg)
            registrar_operacao(request, f"Provisionamento VDI ({slug_in[:30]})", "sucesso" if ok else "falha", detalhe=msg or "")
        elif acao in {"iniciar", "desligar", "snapshot", "destruir"}:
            nome_vm = request.POST.get("nome_vm", "").strip()
            aloc = achar_alocacao(est, nome_vm)
            if aloc is None:
                messages.error(request, "A VM não está registrada neste console.")
                registrar_operacao(request, f"Lab VDI {acao}: VM não registrada ({nome_vm[:40]})", "falha")
            elif not pode_operar(usuario, func_cod, aloc):
                messages.error(request, "Acesso negado: a instância pertence a outro usuário.")
                registrar_operacao(request, f"Lab VDI {acao} negado: {nome_vm} é de {aloc.get('owner')}", "falha")
            elif aloc["estado"] in EM_ANDAMENTO or (aloc["estado"] == "incompleta" and acao != "destruir"):
                messages.error(request, "A instância ainda não está disponível (estado: %s)." % aloc["estado"])
                registrar_operacao(request, f"Lab VDI {acao} recusado: {nome_vm} em estado {aloc['estado']}", "falha")
            else:
                snap = request.POST.get("snap", "snap-aula")
                if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", snap):
                    snap = "snap-aula"
                if acao == "iniciar":
                    ok_r, msg_r = reservar_para_ligar(nome_vm, metricas_host(est))
                    if not ok_r:
                        messages.error(request, "Sem capacidade para ligar: " + msg_r)
                        registrar_operacao(request, f"Lab VDI iniciar recusado (capacidade): {nome_vm}", "falha", detalhe=msg_r)
                        return redirect("lab")
                res = chamar_agente(est, {"acao": acao, "nome": nome_vm, "snap": snap})
                if res.get("ok"):
                    if acao == "destruir":
                        remover_registo_lab(nome_vm)
                    elif acao == "desligar":
                        definir_reserva(nome_vm, False)
                    messages.success(request, res.get("msg"))
                    registrar_operacao(request, f"Lab VDI {acao}: {nome_vm}", "sucesso")
                else:
                    if acao == "iniciar":
                        definir_reserva(nome_vm, False)
                    messages.error(request, res.get("msg"))
                    registrar_operacao(request, f"Falha Lab VDI {acao}: {nome_vm}", "falha", detalhe=res.get("msg", ""))
        return redirect("lab")
    try:
        reconciliar()                   # resolve tarefas deixadas no meio por uma queda do console
    except Exception:
        pass
    est = carregar_lab()
    resp_vms = chamar_agente(est, {"acao": "listar"})
    agente_ok = resp_vms.get("ok", False)
    estados_host = {v.get("nome"): v.get("estado", "Desconhecido") for v in resp_vms.get("vms", []) if isinstance(v, dict)}
    if agente_ok:
        sincronizar_com_host(estados_host)
        est = carregar_lab()
    ligadas = [a["nome"] for a in est["alocacoes"] if estados_host.get(a["nome"]) == "running"]
    medido = consumo_instancias(est, ligadas) if (agente_ok and ligadas) else {}
    alocacoes = est.get("alocacoes", [])
    for a in alocacoes:
        a["estado_atual"] = estados_host.get(a["nome"], "Desconhecido" if not agente_ok else "Ausente no Host")
        a["minha"] = (a.get("owner") == usuario) or func_cod == "ADMIN"
        a["medido"] = medido.get(a["nome"])
        a["acesso"] = instrucoes_acesso(est, a) if (a["minha"] and a["estado"] == "disponivel") else None
        a["em_andamento"] = a["estado"] in EM_ANDAMENTO
    tarefas = [t for t in reversed(est.get("tarefas", [])) if func_cod == "ADMIN" or t.get("owner") == usuario][:8]
    cpus_res, ram_res = reservado(est)
    cap = {"limites": limites(est), "cpus_reservadas": cpus_res, "ram_reservada": ram_res,
           "metricas": resp_vms.get("host_metrics") if agente_ok else None}
    est_visivel = {k: v for k, v in est.items() if k not in {"token", "alocacoes", "tarefas"}}
    est_visivel["token_definido"] = bool(token_efetivo(est))
    est_visivel["token_no_ambiente"] = bool(settings.CONSOLE_LAB_TOKEN)
    return render(request, "painel/lab.html", {"funcao": perfil.get_funcao_display() if perfil else "Sem Perfil", "is_admin": (func_cod == "ADMIN"), "pode_gerir": pode_gerir, "agente_ok": agente_ok, "agente_erro": None if agente_ok else resp_vms.get("msg"), "estado": est_visivel, "alocacoes": alocacoes, "perfis_hw": PERFIS_HW, "tarefas": tarefas, "capacidade": cap, "atualizar": any(a["em_andamento"] for a in alocacoes)})


# ==========================================
# 9. BACKUP REMOTO (serviço exclusivo)
# ==========================================

@login_required(login_url="login")
def backup_view(request):
    from .backup_engine import (carregar_backup, salvar_backup, testar_destino, executar_backup, verificar_integridade_remota,
                                restaurar_backup_1clique, remover_backup_remoto, validar_destino, aplicar_agendamento,
                                atualizar_politica, proxima_execucao, resumo_metricas, FREQUENCIAS)
    perfil = getattr(request.user, "perfil", None)
    func_cod = perfil.funcao if perfil else "LEITOR"
    pode_gerir = (func_cod in {"ADMIN", "OPERADOR"})
    est = carregar_backup()
    if request.method == "POST":
        acao = request.POST.get("acao", "").strip()
        if acao in {"config_destino", "config_agendamento", "config_retencao"}:
            if func_cod != "ADMIN":
                messages.error(request, "Permissao negada: apenas Administradores alteram a configuração do backup.")
                registrar_operacao(request, f"Configuração de backup negada ({acao})", "falha")
                return redirect("backup")
            if acao == "config_destino":
                usuario_r = request.POST.get("remote_user", "").strip()
                host_r = request.POST.get("remote_host", "").strip()
                dir_r = request.POST.get("remote_dir", "").strip()
                ok, msg = validar_destino(usuario_r, host_r, dir_r)
                if not ok:
                    messages.error(request, msg)
                    registrar_operacao(request, "Destino de backup recusado (inválido)", "falha", detalhe=msg)
                else:
                    anterior = f"{est['remote_user']}@{est['remote_host']}:{est['remote_dir']}"
                    est.update(remote_user=usuario_r, remote_host=host_r, remote_dir=dir_r)
                    salvar_backup(est)
                    messages.success(request, "Destino remoto de backup atualizado.")
                    registrar_operacao(request, "Destino de backup atualizado", "sucesso",
                                       detalhe=f"de {anterior} para {usuario_r}@{host_r}:{dir_r}")
            elif acao == "config_agendamento":
                freq = request.POST.get("frequencia", "desligado").strip()
                hora = request.POST.get("hora", "02:00").strip()
                if freq not in FREQUENCIAS:
                    ok, msg = False, "Frequência inválida."
                else:
                    ok, msg = aplicar_agendamento(freq, hora)
                (messages.success if ok else messages.error)(request, msg)
                registrar_operacao(request, f"Agendamento de backup: {freq} {hora}", "sucesso" if ok else "falha", detalhe=msg)
            else:
                ok, msg = atualizar_politica(request.POST.get("retencao", ""))
                (messages.success if ok else messages.error)(request, msg)
                registrar_operacao(request, "Retenção de backups alterada", "sucesso" if ok else "falha", detalhe=msg)
            return redirect("backup")
        if not pode_gerir:
            messages.error(request, "Permissao negada: Perfil Leitor apenas consulta backups.")
            registrar_operacao(request, "Ação de backup negada (Leitor)", "falha")
            return redirect("backup")
        if acao == "criar_backup":
            ok, msg = executar_backup()
            messages.success(request, msg) if ok else messages.error(request, msg)
            registrar_operacao(request, "Backup Remoto rsync + SHA-256", "sucesso" if ok else "falha", detalhe=msg)
        elif acao == "verificar":
            fname = request.POST.get("arquivo", "").strip()
            ok, msg = verificar_integridade_remota(fname)
            messages.success(request, f"Integridade OK: {msg}") if ok else messages.error(request, f"Falha na verificacao: {msg}")
            registrar_operacao(request, f"Verificacao SHA-256: {fname[:60]}", "sucesso" if ok else "falha")
        elif acao == "restaurar":
            if func_cod != "ADMIN":
                messages.error(request, "Permissao negada: apenas Administradores restauram um backup.")
                registrar_operacao(request, "Restauração de backup negada (Operador)", "falha")
                return redirect("backup")
            from django.contrib.sessions.models import Session
            fname = request.POST.get("arquivo", "").strip()
            ok, msg = restaurar_backup_1clique(fname)
            if ok and request.session.session_key and not Session.objects.filter(session_key=request.session.session_key).exists():
                request.session._session_key = None
                login(request, request.user)
                request.session['login_em'] = time.time()
            messages.success(request, msg) if ok else messages.error(request, msg)
            registrar_operacao(request, f"Restauracao 1-Clique: {fname[:60]}", "sucesso" if ok else "falha", detalhe=msg)
        elif acao == "remover":
            fname = request.POST.get("arquivo", "").strip()
            ok, msg = remover_backup_remoto(fname)
            messages.success(request, msg) if ok else messages.error(request, msg)
            registrar_operacao(request, f"Remocao Backup: {fname[:60]}", "sucesso" if ok else "falha")
        return redirect("backup")
    destino_ok, destino_msg = testar_destino(est)
    agenda = est.get("agendamento", {"frequencia": "desligado", "hora": "02:00"})
    proxima = proxima_execucao(agenda["frequencia"], agenda["hora"])
    return render(request, "painel/backup.html", {
        "funcao": perfil.get_funcao_display() if perfil else "Sem Perfil",
        "is_admin": (func_cod == "ADMIN"), "pode_gerir": pode_gerir,
        "destino_ok": destino_ok, "destino_erro": None if destino_ok else destino_msg,
        "estado": est, "backups": est.get("backups", []),
        "agenda": agenda, "frequencias": list(FREQUENCIAS.items()),
        "proxima_execucao": proxima, "metricas": resumo_metricas(est),
    })


# ==========================================
# 10. AUDITORIA (consulta e exportação)
# ==========================================

def _celula_csv(valor):
    """Neutraliza fórmulas de planilha em campos de texto exportados."""
    texto = "" if valor is None else str(valor)
    return "'" + texto if texto[:1] in {"=", "+", "-", "@", "\t", "\r"} else texto


@login_required(login_url="login")
@requerer_perfil(["ADMIN", "OPERADOR"])
def auditoria_view(request):
    funcao_codigo = funcao_do_usuario(request)
    perfil = getattr(request.user, "perfil", None)
    is_admin = funcao_codigo == "ADMIN"
    usuario_atual = request.user.get_username()

    qs = EventoAuditoria.objects.using("auditoria").all()
    if not is_admin:                      # Operador vê somente as próprias ações
        qs = qs.filter(usuario=usuario_atual)

    f_usuario = request.GET.get("usuario", "").strip() if is_admin else ""
    f_tipo = request.GET.get("tipo", "").strip()
    f_resultado = request.GET.get("resultado", "").strip()
    f_busca = request.GET.get("q", "").strip()[:80]
    f_de = request.GET.get("de", "").strip()
    f_ate = request.GET.get("ate", "").strip()
    if f_usuario:
        qs = qs.filter(usuario=f_usuario)
    if f_tipo in {"autenticacao", "consulta", "acao"}:
        qs = qs.filter(tipo=f_tipo)
    if f_resultado in {"sucesso", "falha", "negado"}:
        qs = qs.filter(resultado=f_resultado)
    if f_busca:
        from django.db.models import Q
        qs = qs.filter(Q(acao__icontains=f_busca) | Q(recurso__icontains=f_busca) | Q(detalhe__icontains=f_busca) | Q(correlacao__startswith=f_busca))
    tz = timezone.get_current_timezone()
    try:
        if f_de:
            qs = qs.filter(instante__gte=datetime.strptime(f_de, "%Y-%m-%d").replace(tzinfo=tz))
        if f_ate:
            qs = qs.filter(instante__lt=datetime.strptime(f_ate, "%Y-%m-%d").replace(tzinfo=tz) + timedelta(days=1))
    except ValueError:
        messages.error(request, "Data inválida: use o formato AAAA-MM-DD.")

    if request.GET.get("exportar") == "csv":
        total = qs.count()
        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = 'attachment; filename="auditoria-%s.csv"' % datetime.now().strftime("%Y%m%d-%H%M%S")
        resp.write("﻿")
        w = csv.writer(resp)
        w.writerow(["id", "instante", "usuario", "perfil", "tipo", "recurso", "acao", "resultado", "correlacao", "origem", "detalhe"])
        for e in qs[:5000]:
            w.writerow([e.id, timezone.localtime(e.instante).strftime("%Y-%m-%d %H:%M:%S"), _celula_csv(e.usuario), e.perfil,
                        e.tipo, _celula_csv(e.recurso), _celula_csv(e.acao), e.resultado, e.correlacao, e.origem, _celula_csv(e.detalhe)])
        registrar_operacao(request, "Exportação da auditoria em CSV", "sucesso", detalhe=f"{min(total, 5000)} linha(s)")
        return resp

    integridade = None
    if is_admin and request.GET.get("verificar") == "1":
        ok, total, ruim = audit.verificar_cadeia()
        integridade = {"ok": ok, "total": total, "primeiro_erro": ruim}
        registrar_operacao(request, "Verificação da cadeia de hashes da auditoria", "sucesso" if ok else "falha",
                           detalhe=f"{total} eventos" + ("" if ok else f"; primeiro desvio no evento {ruim}"))

    pagina = Paginator(qs, 25).get_page(request.GET.get("p"))
    consulta = request.GET.copy()
    consulta.pop("p", None)
    consulta.pop("exportar", None)
    consulta.pop("verificar", None)
    contexto = {
        "funcao": perfil.get_funcao_display() if perfil else "Sem Perfil",
        "is_admin": is_admin,
        "pagina": pagina,
        "eventos": pagina.object_list,
        "filtros": {"usuario": f_usuario, "tipo": f_tipo, "resultado": f_resultado, "q": f_busca, "de": f_de, "ate": f_ate},
        "consulta": consulta.urlencode(),
        "usuarios": sorted(set(EventoAuditoria.objects.using("auditoria").values_list("usuario", flat=True).distinct())) if is_admin else [],
        "integridade": integridade,
    }
    return render(request, "painel/auditoria.html", contexto)
