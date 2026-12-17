import base64
import ctypes
import hmac
import json
import os
import re
import shutil
import subprocess
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn

HOST = "0.0.0.0"
PORT = int(os.environ.get("VBOX_AGENT_PORT", "9090"))
TOKEN = os.environ.get("VBOX_AGENT_TOKEN", "troque-este-token-secreto")
VBOXMANAGE = os.environ.get(
    "VBOXMANAGE_PATH",
    r"C:\Program Files\Oracle\VirtualBox\VBoxManage.exe",
)
# Rede interna onde os clones entram (a mesma do Debian e do Ubuntu cliente)
LAB_INTNET = os.environ.get("VBOX_LAB_INTNET", "lab")

# VMs protegidas contra qualquer alteracao ou exclusao via API
PROTECTED_VMS = {"DEBIAN-SERVIDOR", "UBUNTU-CLIENTE", "BASE-LINUX-v1"}
VM_NAME_RE = re.compile(r"^lab-[a-zA-Z0-9_-]{1,32}$")
BASE_NAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,48}$")
SNAP_NAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,32}$")

_METRICS_CACHE = {"ts": 0.0, "data": {}}


def get_host_metrics():
    """Coleta CPU, RAM e Disco reais do anfitriao Windows (com cache de 3s)."""
    now = time.time()
    if now - _METRICS_CACHE["ts"] < 3.0 and _METRICS_CACHE["data"]:
        return _METRICS_CACHE["data"]

    metrics = {
        "cpu_pct": 0.0,
        "ram_used_gb": 0.0,
        "ram_total_gb": 0.0,
        "ram_pct": 0.0,
        "disk_free_gb": 0.0,
        "disk_total_gb": 0.0,
        "cpus_logicos": os.cpu_count() or 0,
    }

    # Memoria RAM fisica via API Win32 (GlobalMemoryStatusEx)
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        mem = MEMORYSTATUSEX()
        mem.dwLength = ctypes.sizeof(mem)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem))
        total_gb = mem.ullTotalPhys / (1024 ** 3)
        avail_gb = mem.ullAvailPhys / (1024 ** 3)
        metrics["ram_total_gb"] = round(total_gb, 1)
        metrics["ram_used_gb"] = round(total_gb - avail_gb, 1)
        metrics["ram_pct"] = float(mem.dwMemoryLoad)
    except Exception:
        pass

    # Espaco em disco na unidade C:\
    try:
        usage = shutil.disk_usage("C:\\")
        metrics["disk_total_gb"] = round(usage.total / (1024 ** 3), 1)
        metrics["disk_free_gb"] = round(usage.free / (1024 ** 3), 1)
    except Exception:
        pass

    # Uso medio de CPU via CIM/WMI
    try:
        res = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average",
            ],
            capture_output=True,
            text=True,
            timeout=3,
        )
        val = res.stdout.strip().replace(",", ".")
        if val:
            metrics["cpu_pct"] = round(float(val), 1)
    except Exception:
        pass

    _METRICS_CACHE["ts"] = now
    _METRICS_CACHE["data"] = metrics
    return metrics


def run_vbox(args, timeout=60):
    """Executa VBoxManage com lista separada de argumentos (sem shell=True)."""
    if not os.path.exists(VBOXMANAGE):
        return False, f"VBoxManage nao encontrado em: {VBOXMANAGE}"
    try:
        proc = subprocess.run(
            [VBOXMANAGE] + args,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
        )
        saida = (proc.stdout + "\n" + proc.stderr).strip()
        return proc.returncode == 0, saida
    except subprocess.TimeoutExpired:
        return False, f"Timeout ({timeout}s) ao executar VBoxManage {' '.join(args)}."
    except Exception as exc:
        return False, f"Erro interno ao chamar VBoxManage: {exc}"


def listar_vms():
    ok_all, out_all = run_vbox(["list", "vms"], timeout=15)
    ok_run, out_run = run_vbox(["list", "runningvms"], timeout=15)
    if not ok_all:
        return False, out_all, []

    running = set()
    if ok_run:
        for line in out_run.splitlines():
            m = re.match(r'^"([^"]+)"', line.strip())
            if m:
                running.add(m.group(1))

    vms = []
    for line in out_all.splitlines():
        m = re.match(r'^"([^"]+)"\s+\{([^}]+)\}', line.strip())
        if m:
            nome, uuid = m.group(1), m.group(2)
            vms.append(
                {
                    "nome": nome,
                    "uuid": uuid,
                    "estado": "running" if nome in running else "poweroff",
                    "protegida": nome in PROTECTED_VMS,
                }
            )
    return True, "Inventario obtido.", vms


HOSTNAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,61}$")
INSTANCE_ID_RE = re.compile(r"^[0-9a-f-]{8,40}$")
OWNER_RE = re.compile(r"^[a-zA-Z0-9._-]{1,32}$")
MAX_NOMES_CONSUMO = 8


def args_configuracao(nome, cpus, memoria, porta_rdp):
    """Argumentos do modifyvm que colocam o clone na rede do laboratório e abrem o acesso remoto.
    Usado na clonagem e, de novo, na reconciliação (modifyvm é idempotente)."""
    return [
        "modifyvm", nome,
        "--cpus", str(cpus),
        "--memory", str(memoria),
        "--nic1", "intnet",
        "--intnet1", LAB_INTNET,
        "--macaddress1", "auto",
        "--vrde", "on",
        "--vrdeport", str(porta_rdp),
        "--vrdeauthtype", "null",
    ]


# Consumo por instância: o VirtualBox deste anfitrião não entregou amostras em `metrics query`, então o agente lê o
# processo da VM (VBoxHeadless.exe, ou VirtualBoxVM.exe quando aberta pela interface) pelo CIM do Windows. Duas leituras
# com 1 s de intervalo dão o tempo de CPU gasto; a memória é o conjunto de trabalho (RAM residente) do processo.
SCRIPT_PROCESSOS = (
    "$f = \"Name='VBoxHeadless.exe' OR Name='VirtualBoxVM.exe'\"\n"
    "$sw = [Diagnostics.Stopwatch]::StartNew()\n"
    "$a = @(Get-CimInstance Win32_Process -Filter $f)\n"
    "$t0 = $sw.Elapsed.TotalSeconds\n"
    "Start-Sleep -Milliseconds 1000\n"
    "$b = @(Get-CimInstance Win32_Process -Filter $f)\n"
    "$dt = $sw.Elapsed.TotalSeconds - $t0\n"
    "$inv = [Globalization.CultureInfo]::InvariantCulture\n"
    "foreach ($p in $b) {\n"
    "  $q = $a | Where-Object { $_.ProcessId -eq $p.ProcessId } | Select-Object -First 1\n"
    "  $c1 = ([double]$p.KernelModeTime + [double]$p.UserModeTime) / 1e7\n"
    "  $c0 = if ($q) { ([double]$q.KernelModeTime + [double]$q.UserModeTime) / 1e7 } else { -1 }\n"
    "  [string]::Format($inv, \"{0}`t{1}`t{2}`t{3}`t{4}`t{5}\", $p.ProcessId, $p.WorkingSetSize, $c0, $c1, $dt, $p.CommandLine)\n"
    "}\n"
)
_PROCESSOS_CACHE = {"ts": 0.0, "dados": None}


def ler_processos_vm():
    """Lista os processos de VM do anfitrião: [{pid, ram_mb, cpu_s, dt, cmd}], ou None se o PowerShell falhar.
    O resultado fica em cache por 5 s para a tela do laboratório não disparar uma leitura a cada recarga."""
    agora = time.time()
    if _PROCESSOS_CACHE["dados"] is not None and agora - _PROCESSOS_CACHE["ts"] < 5.0:
        return _PROCESSOS_CACHE["dados"]
    codificado = base64.b64encode(SCRIPT_PROCESSOS.encode("utf-16-le")).decode("ascii")
    try:
        res = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", codificado],
                             capture_output=True, text=True, timeout=20, shell=False)
    except Exception:
        return None
    if res.returncode != 0:
        return None
    procs = interpretar_processos(res.stdout)
    _PROCESSOS_CACHE["ts"] = agora
    _PROCESSOS_CACHE["dados"] = procs
    return procs


def interpretar_processos(texto):
    """Cada linha: pid, bytes do conjunto de trabalho, CPU (s) antes, CPU (s) depois, intervalo (s), linha de comando,
    separados por tabulação. CPU antes = -1 quando o processo surgiu entre as duas leituras."""
    procs = []
    for linha in texto.splitlines():
        partes = linha.rstrip("\r").split("\t", 5)
        if len(partes) < 6:
            continue
        try:
            pid = int(partes[0])
            ws = float(partes[1].replace(",", "."))
            c0 = float(partes[2].replace(",", "."))
            c1 = float(partes[3].replace(",", "."))
            dt = float(partes[4].replace(",", "."))
        except ValueError:
            continue
        procs.append({"pid": pid, "ram_mb": ws / (1024.0 * 1024.0),
                      "cpu_s": (c1 - c0) if c0 >= 0 else None, "dt": dt, "cmd": partes[5]})
    return procs


def processos_da_vm(procs, nome):
    """Os processos cuja linha de comando traz `--comment <nome>` (o VBoxManage startvm grava o nome da VM aí).
    Cada VM aparece com três: o lançador e dois filhos do endurecimento do VirtualBox (`-suplib-2ndchild`,
    `-suplib-3rdchild`). A VM de fato roda no último; os outros ficam com poucos MB e quase nenhuma CPU."""
    padrao = re.compile(r'--comment\s+"?%s"?(\s|$)' % re.escape(nome))
    return [p for p in procs if padrao.search(p["cmd"])]


def consumo_das_vms(nomes):
    """{nome: {cpu_pct, ram_mb}} das VMs ligadas, somando os processos de cada VM. cpu_pct é a parcela da CPU
    TOTAL do anfitrião (todos os processadores lógicos), ou None se nenhum processo tinha leitura anterior;
    ram_mb é a memória residente somada. VM sem processo (desligada) fica de fora."""
    procs = ler_processos_vm()
    if procs is None:
        return {}
    cpus = os.cpu_count() or 1
    medidas = {}
    for n in nomes:
        do_vm = processos_da_vm(procs, n)
        if not do_vm:
            continue
        m = {"cpu_pct": None, "ram_mb": int(round(sum(p["ram_mb"] for p in do_vm)))}
        com_cpu = [p for p in do_vm if p["cpu_s"] is not None and p["dt"] > 0]
        if com_cpu:
            taxa = sum(p["cpu_s"] / p["dt"] for p in com_cpu)
            m["cpu_pct"] = round(max(0.0, taxa / cpus * 100.0), 1)
        medidas[n] = m
    return medidas


def propriedades_n2(saida):
    """Lê `guestproperty enumerate`: {/N2/chave: valor}."""
    props = {}
    for linha in saida.splitlines():
        m = re.match(r"^Name: (/N2/[a-z-]+), value: (.*), timestamp: \d+, flags:", linha.strip())
        if m:
            props[m.group(1)] = m.group(2)
    return props


def validar_vm_alvo(nome):
    if not nome or nome in PROTECTED_VMS or not VM_NAME_RE.match(nome):
        return False
    return True


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    """Permite responder pings de telemetria enquanto uma clonagem ocorre."""
    daemon_threads = True


class AgentHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {self.address_string()} - {fmt % args}")

    def send_json(self, status_code, payload):
        if isinstance(payload, dict) and payload.get("ok") and "host_metrics" not in payload:
            payload["host_metrics"] = get_host_metrics()
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.send_json(200, {"ok": True, "msg": "Agente VirtualBox N2 ativo."})

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            data = json.loads(raw)
        except Exception:
            return self.send_json(400, {"ok": False, "msg": "JSON invalido."})

        # O console envia o token no cabecalho X-VBox-Token; o corpo fica como alternativa
        req_token = str(self.headers.get("X-VBox-Token") or data.get("token", ""))
        if not hmac.compare_digest(req_token, TOKEN):
            return self.send_json(403, {"ok": False, "msg": "Token de autenticacao invalido."})

        acao = str(data.get("acao", "")).strip().lower()

        if acao == "ping":
            return self.send_json(200, {"ok": True, "msg": "pong"})

        if acao in {"listar", "inventario", "status"}:
            ok, msg, vms = listar_vms()
            return self.send_json(200 if ok else 500, {"ok": ok, "msg": msg, "vms": vms})

        if acao in {"clonar", "provisionar"}:
            nome = str(data.get("nome", "")).strip()
            base = str(data.get("base", "BASE-LINUX-v1")).strip()
            cpus = max(1, min(4, int(data.get("cpus", 1) or 1)))
            # O console envia a memoria no campo "ram"; "memoria" continua aceito
            memoria = max(512, min(8192, int(data.get("memoria", data.get("ram", 1024)) or 1024)))
            porta_rdp = max(3390, min(3499, int(data.get("porta_rdp", data.get("vrde_port", 3391)) or 3391)))

            if not validar_vm_alvo(nome):
                return self.send_json(400, {"ok": False, "msg": f"Nome de VM invalido ou protegido: {nome}"})
            if not BASE_NAME_RE.match(base):
                return self.send_json(400, {"ok": False, "msg": f"Imagem base invalida: {base}"})

            ok, out = run_vbox(["clonevm", base, "--name", nome, "--register"], timeout=300)
            if not ok:
                return self.send_json(500, {"ok": False, "msg": out})

            ok_cfg, out_cfg = run_vbox(args_configuracao(nome, cpus, memoria, porta_rdp), timeout=30)
            if not ok_cfg:
                run_vbox(["unregistervm", nome, "--delete"], timeout=60)
                return self.send_json(500, {"ok": False, "msg": f"Falha ao configurar VM clonada: {out_cfg}"})

            return self.send_json(
                200,
                {
                    "ok": True,
                    "msg": f"VM {nome} clonada ({cpus} vCPU, {memoria} MB, RDP :{porta_rdp}).",
                    "vm": nome,
                    "rdp_port": porta_rdp,
                },
            )

        if acao == "consumo":
            nomes = data.get("nomes") if isinstance(data.get("nomes"), list) else []
            validos = [n for n in nomes[:MAX_NOMES_CONSUMO] if isinstance(n, str) and validar_vm_alvo(n)]
            medidas = consumo_das_vms(validos) if validos else {}
            return self.send_json(200, {"ok": True, "msg": "Consumo medido.", "consumo": medidas})

        nome = str(data.get("nome", "")).strip()
        if not validar_vm_alvo(nome):
            return self.send_json(403, {"ok": False, "msg": f"Operacao negada para a VM: {nome}"})

        if acao == "configurar":
            cpus = max(1, min(4, int(data.get("cpus", 1) or 1)))
            memoria = max(512, min(8192, int(data.get("memoria", data.get("ram", 1024)) or 1024)))
            porta_rdp = max(3390, min(3499, int(data.get("porta_rdp", data.get("vrde_port", 3391)) or 3391)))
            ok, out = run_vbox(args_configuracao(nome, cpus, memoria, porta_rdp), timeout=30)
            return self.send_json(200 if ok else 500, {"ok": ok, "msg": f"VM {nome} configurada ({cpus} vCPU, {memoria} MB, RDP :{porta_rdp})." if ok else out})

        if acao == "identidade":
            hostname = str(data.get("hostname", "")).strip().lower()
            instance_id = str(data.get("instance_id", "")).strip().lower()
            dono = str(data.get("owner", "")).strip()
            if not (HOSTNAME_RE.match(hostname) and INSTANCE_ID_RE.match(instance_id) and OWNER_RE.match(dono)):
                return self.send_json(400, {"ok": False, "msg": "Identidade invalida (hostname, instance_id ou dono fora do padrao)."})
            for chave, valor in (("/N2/hostname", hostname), ("/N2/instance-id", instance_id), ("/N2/owner", dono)):
                ok, out = run_vbox(["guestproperty", "set", nome, chave, valor], timeout=15)
                if not ok:
                    return self.send_json(500, {"ok": False, "msg": out})
            return self.send_json(200, {"ok": True, "msg": f"Identidade gravada em {nome} (propriedades /N2/* do convidado)."})

        if acao == "identidade_ler":
            ok, out = run_vbox(["guestproperty", "enumerate", nome, "--patterns", "/N2/*"], timeout=15)
            if not ok:
                return self.send_json(500, {"ok": False, "msg": out})
            return self.send_json(200, {"ok": True, "msg": "Propriedades lidas.", "propriedades": propriedades_n2(out)})

        if acao in {"ligar", "start", "iniciar"}:
            ok, out = run_vbox(["startvm", nome, "--type", "headless"], timeout=60)
            return self.send_json(200 if ok else 500, {"ok": ok, "msg": f"VM {nome} iniciada." if ok else out})

        if acao in {"desligar", "stop", "poweroff"}:
            ok, out = run_vbox(["controlvm", nome, "poweroff"], timeout=45)
            return self.send_json(200 if ok else 500, {"ok": ok, "msg": f"VM {nome} desligada." if ok else out})

        if acao == "acpi":
            ok, out = run_vbox(["controlvm", nome, "acpipowerbutton"], timeout=45)
            return self.send_json(200 if ok else 500, {"ok": ok, "msg": f"Sinal ACPI enviado para {nome}." if ok else out})

        if acao == "snapshot":
            snap = str(data.get("snapshot", "snap-aula")).strip()
            if not SNAP_NAME_RE.match(snap):
                return self.send_json(400, {"ok": False, "msg": "Nome de snapshot invalido."})
            ok, out = run_vbox(["snapshot", nome, "take", snap], timeout=60)
            return self.send_json(200 if ok else 500, {"ok": ok, "msg": f"Snapshot '{snap}' criado em {nome}." if ok else out})

        if acao == "restaurar_snapshot":
            snap = str(data.get("snapshot", "snap-aula")).strip()
            if not SNAP_NAME_RE.match(snap):
                return self.send_json(400, {"ok": False, "msg": "Nome de snapshot invalido."})
            run_vbox(["controlvm", nome, "poweroff"], timeout=30)
            time.sleep(1.0)
            ok, out = run_vbox(["snapshot", nome, "restore", snap], timeout=60)
            return self.send_json(200 if ok else 500, {"ok": ok, "msg": f"Snapshot '{snap}' restaurado em {nome}." if ok else out})

        if acao in {"destruir", "remover", "excluir"}:
            run_vbox(["controlvm", nome, "poweroff"], timeout=30)
            time.sleep(1.5)
            ok, out = run_vbox(["unregistervm", nome, "--delete"], timeout=90)
            return self.send_json(200 if ok else 500, {"ok": ok, "msg": f"VM {nome} removida do disco." if ok else out})

        return self.send_json(400, {"ok": False, "msg": f"Acao desconhecida: {acao}"})


if __name__ == "__main__":
    print(f"Agente VirtualBox N2 a escutar em {HOST}:{PORT} ...")
    server = ThreadingHTTPServer((HOST, PORT), AgentHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nAgente encerrado pelo utilizador.")
        server.server_close()