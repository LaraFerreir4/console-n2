"""Laboratório virtual (VDI): admissão por recursos, reserva atômica, tarefas com estado,
reconciliação após interrupção, identidade do clone, propriedade e chamada ao agente.

Fluxo de uma solicitação:  reservada -> clonando -> personalizando -> disponivel
Falha:  a reserva é liberada e a tarefa fica registrada como "falhou".
Interrupção do console no meio do fluxo: `reconciliar` compara a reserva com o que o anfitrião tem.
"""
import getpass
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta

from django.conf import settings

CFG_FILE = os.path.join(str(settings.BASE_DIR), "lab_state.json")
_TRAVA = threading.Lock()
_ATIVAS = set()                 # operações que ESTE processo está executando agora

# Valores de política. O administrador pode sobrescrevê-los em lab_state.json (chave "limites").
# Memória e vCPU: o anfitrião tem 15,4 GB e, com Debian e Ubuntu ligados, cerca de 68% em uso;
# o laboratório recebe uma fatia fixa e uma margem mínima de RAM livre medida no anfitrião.
LIMITES_PADRAO = {
    "vms_total": 4,             # instâncias registradas (o disco continua ocupado até a exclusão)
    "vms_usuario": 2,
    "ram_mb": 3072,             # soma da RAM das instâncias com reserva ativa
    "vcpus": 4,                 # soma de vCPUs das instâncias com reserva ativa (vCPU não é núcleo físico)
    "ram_mb_usuario": 2048,
    "vcpus_usuario": 2,
    "margem_ram_mb": 1024,      # RAM livre mínima no anfitrião depois de admitir a instância
}
MAX_VMS_USER = LIMITES_PADRAO["vms_usuario"]        # nomes antigos, usados por telas e testes
MAX_VMS_TOTAL = LIMITES_PADRAO["vms_total"]

EM_ANDAMENTO = {"reservada", "clonando", "personalizando"}
GRACA_RECONCILIACAO_S = 330     # o agente espera até 300 s por uma clonagem; depois disso uma tarefa órfã é reconciliada
MAX_TAREFAS = 30

PERFIS_HW = {
    "LEVE": {"label": "Leve (1 vCPU / 1024 MB)", "cpus": 1, "ram": 1024},
    "PADRAO": {"label": "Padrao (2 vCPU / 2048 MB)", "cpus": 2, "ram": 2048},
}
RE_VM = re.compile(r"^lab-[a-z0-9-]{3,40}$")
_FMT = "%Y-%m-%d %H:%M:%S"


def agora():
    return datetime.now().strftime(_FMT)


def carregar_lab():
    if not os.path.exists(CFG_FILE):
        est = {"agent_url": "http://10.0.2.2:9090", "token": "", "base_vm": "BASE-LINUX-v1", "alocacoes": [], "tarefas": []}
        salvar_lab(est)
    with open(CFG_FILE, encoding="utf-8") as f:
        est = json.load(f)
    est.setdefault("alocacoes", [])
    est.setdefault("tarefas", [])
    for a in est["alocacoes"]:
        _normalizar(a)
    return est


def _normalizar(a):
    """Instâncias gravadas por versões anteriores não têm estado, vCPU, memória nem reserva."""
    if a.get("estado") in (None, "criada"):
        a["estado"] = "disponivel"
    elif a.get("estado") == "em criacao":
        a["estado"] = "clonando"
        a.setdefault("atualizada_em", "2000-01-01 00:00:00")
    if "cpus" not in a or "ram" not in a:
        hw = next((p for p in PERFIS_HW.values() if p["label"] == a.get("perfil")), PERFIS_HW["LEVE"])
        a["cpus"], a["ram"] = hw["cpus"], hw["ram"]
    a.setdefault("reserva_ativa", True)
    a.setdefault("atualizada_em", a.get("criada_em") or agora())
    return a


def limites(est):
    lim = dict(LIMITES_PADRAO)
    for k, v in (est.get("limites") or {}).items():
        if k in lim and isinstance(v, int) and v >= 0:
            lim[k] = v
    return lim


def token_efetivo(est):
    """O token do ambiente (console.env) tem prioridade sobre o do arquivo de estado."""
    return settings.CONSOLE_LAB_TOKEN or est.get("token", "")


def salvar_lab(est):
    tmp = CFG_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(est, f, indent=2, ensure_ascii=False)
    os.replace(tmp, CFG_FILE)


def chamar_agente(est, payload):
    req = urllib.request.Request(
        est["agent_url"], data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-VBox-Token": token_efetivo(est)}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        try:
            return json.loads(body)
        except Exception:
            return {"ok": False, "msg": "Erro HTTP %s no agente." % e.code}
    except Exception as e:
        return {"ok": False, "msg": "Falha de comunicacao com o agente VirtualBox (%s): %s" % (est["agent_url"], e)}


def achar_alocacao(est, nome_vm):
    return next((a for a in est.get("alocacoes", []) if a["nome"] == nome_vm), None)


def pode_operar(usuario, funcao, aloc):
    """Somente o proprietário ou um Administrador age sobre a instância."""
    return aloc is not None and (funcao == "ADMIN" or aloc.get("owner") == usuario)


# ---------------------------------------------------------------- admissão

def reservado(est, ignorar=None):
    """CPU e memória atribuídas às instâncias com reserva ativa (atribuído, não consumo medido)."""
    cpus = ram = 0
    for a in est.get("alocacoes", []):
        if a["nome"] != ignorar and a.get("reserva_ativa"):
            cpus += int(a.get("cpus", 0))
            ram += int(a.get("ram", 0))
    return cpus, ram


def avaliar_admissao(est, usuario, hw, ignorar=None, contar_instancia=True, metricas=None):
    """Decide se uma instância cabe. Devolve (ok, mensagem). `metricas` é o host_metrics do agente."""
    lim = limites(est)
    aloc = est.get("alocacoes", [])
    if contar_instancia:
        if len(aloc) >= lim["vms_total"]:
            return False, "Cota global atingida (%d VMs ativas no anfitriao)." % lim["vms_total"]
        if len([a for a in aloc if a["owner"] == usuario]) >= lim["vms_usuario"]:
            return False, "Cota por utilizador atingida (maximo %d VMs por operador)." % lim["vms_usuario"]
    cpus, ram = reservado(est, ignorar)
    cpus_u = sum(int(a.get("cpus", 0)) for a in aloc if a["owner"] == usuario and a.get("reserva_ativa") and a["nome"] != ignorar)
    ram_u = sum(int(a.get("ram", 0)) for a in aloc if a["owner"] == usuario and a.get("reserva_ativa") and a["nome"] != ignorar)
    if ram + hw["ram"] > lim["ram_mb"]:
        return False, "Sem memoria reservavel: %d MB reservados de %d MB; o perfil pede %d MB." % (ram, lim["ram_mb"], hw["ram"])
    if cpus + hw["cpus"] > lim["vcpus"]:
        return False, "Sem vCPUs reservaveis: %d reservadas de %d; o perfil pede %d." % (cpus, lim["vcpus"], hw["cpus"])
    if ram_u + hw["ram"] > lim["ram_mb_usuario"]:
        return False, "Cota por utilizador de memoria atingida (%d MB de %d MB)." % (ram_u + hw["ram"], lim["ram_mb_usuario"])
    if cpus_u + hw["cpus"] > lim["vcpus_usuario"]:
        return False, "Cota por utilizador de vCPUs atingida (%d de %d)." % (cpus_u + hw["cpus"], lim["vcpus_usuario"])
    if metricas and metricas.get("ram_total_gb"):
        livre = (float(metricas["ram_total_gb"]) - float(metricas.get("ram_used_gb", 0))) * 1024
        if livre - hw["ram"] < lim["margem_ram_mb"]:
            return False, ("O anfitriao tem %d MB de RAM livre; depois de %d MB para a instancia sobrariam menos que a margem de %d MB."
                           % (livre, hw["ram"], lim["margem_ram_mb"]))
    return True, "OK"


def metricas_host(est):
    r = chamar_agente(est, {"acao": "ping"})
    return r.get("host_metrics") if isinstance(r, dict) and r.get("ok") else None


# ---------------------------------------------------------------- tarefas

def _tarefa(est, operacao):
    return next((t for t in est["tarefas"] if t["id"] == operacao), None)


def _abrir_tarefa(est, operacao, vm, owner):
    est["tarefas"].append({"id": operacao, "tipo": "criar", "vm": vm, "owner": owner, "estado": "reservada",
                           "inicio": agora(), "fim": "", "msg": ""})
    est["tarefas"] = est["tarefas"][-MAX_TAREFAS:]


def _mudar(operacao, estado, msg="", final=False, liberar=False):
    """Atualiza instância e tarefa de uma vez, sob a trava."""
    with _TRAVA:
        est = carregar_lab()
        t = _tarefa(est, operacao)
        if t is not None:
            t["estado"] = estado
            if msg:
                t["msg"] = msg
            if final:
                t["fim"] = agora()
        if liberar:
            est["alocacoes"] = [a for a in est["alocacoes"] if a.get("operacao") != operacao]
        elif estado in EM_ANDAMENTO | {"disponivel", "incompleta"}:
            for a in est["alocacoes"]:
                if a.get("operacao") == operacao:
                    a["estado"] = estado
                    a["atualizada_em"] = agora()
        salvar_lab(est)


def solicitar_vm(usuario, nome_curto, perfil_key, ttl_min=60, metricas=None):
    """Valida, admite e RESERVA a capacidade antes de qualquer chamada de clonagem.
    Devolve (ok, mensagem, operacao). Duas solicitações simultâneas não passam dos limites."""
    slug = re.sub(r"[^a-z0-9-]", "", (nome_curto or "").strip().lower())
    if len(slug) < 3:
        return False, "Informe um identificador com pelo menos 3 caracteres (ex: aluno01).", None
    try:
        ttl = max(5, min(int(ttl_min), 480))
    except (TypeError, ValueError):
        ttl = 60
    nome_vm = "lab-%s" % slug
    hw = PERFIS_HW.get(perfil_key, PERFIS_HW["LEVE"])
    with _TRAVA:
        est = carregar_lab()
        if any(a["nome"] == nome_vm for a in est["alocacoes"]):
            return False, "Ja existe uma VM registada com o nome %s." % nome_vm, None
        ok, msg = avaliar_admissao(est, usuario, hw, metricas=metricas)
        if not ok:
            return False, msg, None
        usadas = {a["vrde_port"] for a in est["alocacoes"]}
        vrde_port = next((p for p in range(3391, 3400) if p not in usadas), None)
        if vrde_port is None:
            return False, "Sem porta de acesso remoto livre.", None
        operacao = str(uuid.uuid4())
        est["alocacoes"].append({
            "nome": nome_vm, "owner": usuario, "perfil": hw["label"], "cpus": hw["cpus"], "ram": hw["ram"],
            "vrde_port": vrde_port, "operacao": operacao, "estado": "reservada", "reserva_ativa": True,
            "expira_em": (datetime.now() + timedelta(minutes=ttl)).strftime("%Y-%m-%d %H:%M"),
            "criada_em": agora(), "atualizada_em": agora(),
            "identidade": {"hostname": nome_vm, "instance_id": operacao},
        })
        _abrir_tarefa(est, operacao, nome_vm, usuario)
        salvar_lab(est)
    return True, "Capacidade reservada para %s." % nome_vm, operacao


def executar_criacao(operacao):
    """Clona, personaliza a identidade e marca a instância como disponível. Devolve (ok, mensagem)."""
    _ATIVAS.add(operacao)
    try:
        est = carregar_lab()
        a = next((x for x in est["alocacoes"] if x.get("operacao") == operacao), None)
        if a is None:
            return False, "Reserva nao encontrada."
        _mudar(operacao, "clonando", "Clonando %s a partir de %s." % (a["nome"], est["base_vm"]))
        res = chamar_agente(est, {"acao": "clonar", "base": est["base_vm"], "nome": a["nome"],
                                  "cpus": a["cpus"], "ram": a["ram"], "vrde_port": a["vrde_port"]})
        if not res.get("ok"):
            msg = res.get("msg", "Erro ao clonar VM.")
            _mudar(operacao, "falhou", msg, final=True, liberar=True)
            return False, msg
        _mudar(operacao, "personalizando", "Gravando a identidade (hostname e instance-id) na instancia.")
        ident = chamar_agente(est, {"acao": "identidade", "nome": a["nome"], "hostname": a["identidade"]["hostname"],
                                    "instance_id": a["identidade"]["instance_id"], "owner": a["owner"]})
        aplicada = bool(ident.get("ok"))
        with _TRAVA:
            e2 = carregar_lab()
            for x in e2["alocacoes"]:
                if x.get("operacao") == operacao:
                    x["identidade_gravada"] = aplicada
            salvar_lab(e2)
        extra = "" if aplicada else " Identidade nao gravada: %s" % ident.get("msg", "sem resposta do agente")
        _mudar(operacao, "disponivel", (res.get("msg") or "VM criada.") + extra, final=True)
        return True, (res.get("msg") or "VM criada.") + extra
    finally:
        _ATIVAS.discard(operacao)


def criar_vm_lab(usuario, nome_curto, perfil_key, ttl_min=60, assincrono=False):
    """Solicita e cria uma instância. Com `assincrono`, devolve assim que a reserva é feita e a
    clonagem segue em segundo plano; o estado aparece na tela do laboratório."""
    metricas = metricas_host(carregar_lab())
    ok, msg, operacao = solicitar_vm(usuario, nome_curto, perfil_key, ttl_min, metricas=metricas)
    if not ok:
        return False, msg
    if assincrono:
        _ATIVAS.add(operacao)       # marca já, antes de a thread começar, para a reconciliação não pegar a tarefa
        threading.Thread(target=executar_criacao, args=(operacao,), daemon=True, name="lab-" + operacao[:8]).start()
        return True, "Solicitacao aceita: %s A clonagem segue em segundo plano; acompanhe o estado na tabela." % msg
    return executar_criacao(operacao)


def remover_registo_lab(nome_vm):
    with _TRAVA:
        est = carregar_lab()
        est["alocacoes"] = [a for a in est.get("alocacoes", []) if a["nome"] != nome_vm]
        salvar_lab(est)


# ---------------------------------------------------------------- reserva ao ligar e desligar

def reservar_para_ligar(nome_vm, metricas=None):
    """Ligar de novo uma instância sem reserva passa pela mesma admissão. Devolve (ok, mensagem)."""
    with _TRAVA:
        est = carregar_lab()
        a = achar_alocacao(est, nome_vm)
        if a is None:
            return False, "A VM nao esta registrada neste console."
        if not a.get("reserva_ativa"):
            ok, msg = avaliar_admissao(est, a["owner"], {"cpus": a["cpus"], "ram": a["ram"]}, ignorar=nome_vm,
                                       contar_instancia=False, metricas=metricas)
            if not ok:
                return False, msg
            a["reserva_ativa"] = True
            salvar_lab(est)
    return True, "OK"


def definir_reserva(nome_vm, ativa):
    with _TRAVA:
        est = carregar_lab()
        a = achar_alocacao(est, nome_vm)
        if a is not None and a.get("reserva_ativa") != ativa:
            a["reserva_ativa"] = ativa
            salvar_lab(est)


def sincronizar_com_host(estados_host):
    """A reserva de CPU e memória acompanha o estado real: ligada tem reserva, desligada a libera."""
    with _TRAVA:
        est = carregar_lab()
        mudou = False
        for a in est["alocacoes"]:
            if a["estado"] != "disponivel":
                continue
            st = estados_host.get(a["nome"])
            if st == "running" and not a.get("reserva_ativa"):
                a["reserva_ativa"], mudou = True, True
            elif st == "poweroff" and a.get("reserva_ativa"):
                a["reserva_ativa"], mudou = False, True
        if mudou:
            salvar_lab(est)


# ---------------------------------------------------------------- reconciliação

def _idade_s(texto):
    try:
        return (datetime.now() - datetime.strptime(texto, _FMT)).total_seconds()
    except (TypeError, ValueError):
        return 10 ** 9


def reconciliar():
    """Resolve tarefas que ficaram no meio por queda ou reinício do console.
    - VM existe no anfitrião: reaplica a configuração (idempotente) e libera como disponível;
    - VM não existe: a clonagem não aconteceu e a reserva é liberada.
    Só age sobre tarefas sem execução neste processo e mais velhas que a espera máxima do agente.
    Devolve a lista de mensagens do que foi resolvido."""
    with _TRAVA:
        est = carregar_lab()
        pend = [dict(a) for a in est["alocacoes"]
                if a["estado"] in EM_ANDAMENTO and a.get("operacao") not in _ATIVAS
                and _idade_s(a.get("atualizada_em")) > GRACA_RECONCILIACAO_S]
    if not pend:
        return []
    r = chamar_agente(est, {"acao": "listar"})
    if not r.get("ok"):
        return []                       # sem o agente não dá para decidir; tenta na próxima abertura da tela
    no_host = {v.get("nome") for v in r.get("vms", []) if isinstance(v, dict)}
    feitos = []
    for a in pend:
        if a["nome"] in no_host:
            cfg = chamar_agente(est, {"acao": "configurar", "nome": a["nome"], "cpus": a["cpus"], "ram": a["ram"],
                                      "vrde_port": a["vrde_port"]})
            if cfg.get("ok"):
                _mudar(a["operacao"], "disponivel", "Reconciliada: a VM existia no anfitriao e a configuracao foi reaplicada.", final=True)
                feitos.append("%s: disponivel apos reconciliacao" % a["nome"])
            else:
                _mudar(a["operacao"], "incompleta", "A VM existe no anfitriao mas a configuracao falhou: %s" % cfg.get("msg", ""), final=True)
                feitos.append("%s: incompleta (%s)" % (a["nome"], cfg.get("msg", "")))
        else:
            _mudar(a["operacao"], "falhou", "Reconciliada: a clonagem nao foi concluida; reserva liberada.", final=True, liberar=True)
            feitos.append("%s: reserva liberada" % a["nome"])
    return feitos


# ---------------------------------------------------------------- indicadores e acesso

def consumo_instancias(est, nomes_ligados):
    """Consumo MEDIDO de cada instância ligada (diferente do atribuído). {nome: {cpu_pct, ram_mb}}."""
    if not nomes_ligados:
        return {}
    r = chamar_agente(est, {"acao": "consumo", "nomes": sorted(nomes_ligados)})
    dados = r.get("consumo") if isinstance(r, dict) and r.get("ok") else None
    return dados if isinstance(dados, dict) else {}


def instrucoes_acesso(est, aloc):
    """Como abrir o desktop remoto: no computador físico e, por túnel SSH, a partir do Ubuntu."""
    host = urllib.parse.urlparse(est.get("agent_url", "")).hostname or "10.0.2.2"
    p = int(aloc["vrde_port"])
    try:
        usuario = getpass.getuser()
    except Exception:
        usuario = "usuario"
    return {
        "porta": p,
        "do_host": "mstsc /v:localhost:%d" % p,
        "tunel": "ssh -N -L %d:%s:%d %s@192.168.100.10" % (p, host, p, usuario),
        "cliente": "xfreerdp /v:localhost:%d /cert:ignore" % p,
    }
