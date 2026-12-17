import csv, io, json, os, re, shutil, subprocess
from . import privop
from datetime import datetime

KEA_CONF = "/etc/kea/kea-dhcp4.conf"
STATE_FILE = "/etc/kea/dhcp_state.json"
BACKUPS_DIR = "/etc/kea/backups"
LEASES_FILE = "/var/lib/kea/kea-leases4.csv"
RENEW_TIMER = 900          # T1 gravado no kea-dhcp4.conf (renew-timer)
REBIND_TIMER = 1800        # T2 (rebind-timer)

def detectar_interface_interna():
    out = subprocess.run(["ip", "-o", "-4", "addr", "show"], capture_output=True, text=True).stdout
    for linha in out.splitlines():
        if "192.168.100.10" in linha:
            return linha.split()[1]
    return "enp0s8"

def _estado_inicial():
    return {
        "interface": detectar_interface_interna(),
        "subnet": "192.168.100.0/24",
        "pool_inicio": "192.168.100.100",
        "pool_fim": "192.168.100.150",
        "valid_lifetime": 3600,
        "dns_server": "192.168.100.10",
        "domain_name": "empresa.test",
        "reservations": []
    }

def carregar_estado_dhcp():
    os.makedirs(BACKUPS_DIR, exist_ok=True)
    if not os.path.exists(STATE_FILE):
        est = _estado_inicial()
        aplicar_estado_dhcp(est, salvar_snapshot=False)
        return est
    return json.load(open(STATE_FILE, encoding="utf-8"))

def validar_reserva_dhcp(mac, ip, hostname, reservas_existentes, ignorar_mac=None):
    mac = mac.strip().lower().replace("-", ":")
    ip = ip.strip()
    hostname = re.sub(r"[^a-zA-Z0-9-]", "", hostname.strip().lower()) or "cliente-dhcp"
    if not re.match(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$", mac):
        return False, "Endereco MAC invalido (use formato aa:bb:cc:dd:ee:ff).", None
    partes = ip.split(".")
    if len(partes) != 4 or not all(p.isdigit() and 0 <= int(p) <= 255 for p in partes):
        return False, "Endereco IPv4 invalido.", None
    oct4 = int(partes[3])
    if not ip.startswith("192.168.100.") or oct4 < 2 or oct4 > 254:
        return False, "O IP deve pertencer a sub-rede 192.168.100.0/24 (.2 a .254).", None
    if oct4 == 10:
        return False, "Conflito: 192.168.100.10 pertence ao servidor Debian.", None
    if 100 <= oct4 <= 150:
        return False, "Conflito: o IP reservado deve ficar fora da faixa dinamica (.100 a .150).", None
    for r in reservas_existentes:
        if ignorar_mac and r["mac"] == ignorar_mac:
            continue        # a reserva que está sendo alterada não conflita consigo mesma
        if r["mac"] == mac:
            return False, f"Duplicidade: o MAC {mac} ja possui reserva ativa.", None
        if r["ip"] == ip:
            return False, f"Conflito: o IP {ip} ja esta reservado para {r["mac"]}.", None
    return True, "OK", {"mac": mac, "ip": ip, "hostname": hostname}

def aplicar_estado_dhcp(novo_estado, salvar_snapshot=True):
    os.makedirs(BACKUPS_DIR, exist_ok=True)
    ant = json.load(open(STATE_FILE, encoding="utf-8")) if os.path.exists(STATE_FILE) else None
    if salvar_snapshot and ant:
        snap = f"kea_snap_{datetime.now().strftime("%Y%m%d_%H%M%S")}.json"
        json.dump(ant, open(os.path.join(BACKUPS_DIR, snap), "w", encoding="utf-8"), indent=2)
    iface = detectar_interface_interna()
    novo_estado["interface"] = iface
    kea_cfg = {
        "Dhcp4": {
            "interfaces-config": {"interfaces": [iface]},
            "lease-database": {"type": "memfile", "persist": True, "name": LEASES_FILE},
            "valid-lifetime": int(novo_estado.get("valid_lifetime", 3600)),
            "renew-timer": RENEW_TIMER,
            "rebind-timer": REBIND_TIMER,
            "subnet4": [{
                "id": 1,
                "subnet": novo_estado["subnet"],
                "pools": [{"pool": f"{novo_estado["pool_inicio"]} - {novo_estado["pool_fim"]}"}],
                "option-data": [
                    {"name": "domain-name-servers", "data": novo_estado["dns_server"]},
                    {"name": "domain-name", "data": novo_estado["domain_name"]}
                ],
                "reservations": [
                    {"hw-address": r["mac"], "ip-address": r["ip"], "hostname": r["hostname"]}
                    for r in novo_estado.get("reservations", [])
                ]
            }]
        }
    }
    return _gravar_e_reiniciar(kea_cfg, novo_estado, iface)


def _texto_ou_none(caminho):
    try:
        with open(caminho, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def _trocar_arquivo(caminho, texto):
    """Grava em arquivo temporário na mesma pasta e troca por renomeação. Assim a troca funciona mesmo que o
    arquivo antigo pertença a outro usuário (basta a pasta ser do console) e nunca deixa um arquivo pela metade."""
    tmp = caminho + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(texto)
    os.replace(tmp, caminho)


def _gravar_e_reiniciar(kea_cfg, novo_estado, iface):
    """Valida a nova configuração, troca os dois arquivos (configuração do Kea e estado do console) e reinicia o serviço.
    Se qualquer etapa falhar depois da validação, os arquivos anteriores são restaurados: a configuração em disco e
    o estado do console nunca ficam em desacordo."""
    texto_conf = json.dumps(kea_cfg, indent=2)
    texto_estado = json.dumps(novo_estado, indent=2)
    tmp_conf = KEA_CONF + ".tmp"
    try:
        with open(tmp_conf, "w", encoding="utf-8") as f:
            f.write(texto_conf)
    except OSError as e:
        return False, f"Nao foi possivel preparar a configuracao do Kea ({e.strerror or e}). Nada foi alterado."
    kea_bin = shutil.which("kea-dhcp4") or "/usr/sbin/kea-dhcp4"
    chk = subprocess.run([kea_bin, "-t", tmp_conf], capture_output=True, text=True)
    if chk.returncode != 0:
        os.remove(tmp_conf)
        return False, f"Validacao Kea falhou: {(chk.stderr or chk.stdout).strip()}"
    os.remove(tmp_conf)
    conf_antiga = _texto_ou_none(KEA_CONF)
    estado_antigo = _texto_ou_none(STATE_FILE)
    try:
        _trocar_arquivo(KEA_CONF, texto_conf)
        _trocar_arquivo(STATE_FILE, texto_estado)
    except OSError as e:
        _restaurar(conf_antiga, estado_antigo)
        return False, f"Nao foi possivel gravar os arquivos ({e.strerror or e}). A configuracao anterior foi restaurada."
    r = privop.chamar("servico", "restart", "kea-dhcp4-server", timeout=30)
    if not r.get("ok"):
        _restaurar(conf_antiga, estado_antigo)
        privop.chamar("servico", "restart", "kea-dhcp4-server", timeout=30)
        return False, "O Kea nao reiniciou com a nova configuracao (%s). A configuracao anterior foi restaurada." % (r.get("msg") or "sem detalhe")
    return True, f"Configuracao Kea aplicada na interface {iface}."


def _restaurar(conf_antiga, estado_antigo):
    for caminho, texto in ((KEA_CONF, conf_antiga), (STATE_FILE, estado_antigo)):
        if texto is not None:
            try:
                _trocar_arquivo(caminho, texto)
            except OSError:
                pass


def _ler_concessoes():
    """Texto do arquivo de concessões. O diretório do Kea é restrito ao serviço: se o usuário do
    console não alcança o arquivo, a leitura (somente leitura) vai pelo helper privilegiado."""
    try:
        with open(LEASES_FILE, newline="", encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        if os.access(os.path.dirname(LEASES_FILE), os.X_OK):
            return ""
    except PermissionError:
        pass
    r = privop.chamar("kea-concessoes", timeout=20)
    return r.get("csv", "") if r.get("ok") else ""


def listar_concessoes_reais(reservas=None, renew_timer=RENEW_TIMER):
    """Concessões lidas do arquivo do Kea. Com `reservas`, cada linha diz se o endereço veio de reserva
    ou da faixa dinâmica, e mostra o último momento de obtenção/renovação e a próxima renovação (T1)."""
    texto = _ler_concessoes()
    if not texto.strip():
        return []
    agora = int(datetime.now().timestamp())
    por_mac_reservado = {r["mac"]: r["ip"] for r in (reservas or [])}
    ultima, ultima_positiva = {}, {}
    for row in csv.DictReader(io.StringIO(texto, newline="")):
        ip = row.get("address", "").strip()
        if not ip:
            continue
        ultima[ip] = row                                          # o arquivo é cronológico: a última linha vale
        if int(row.get("valid_lifetime", 0) or 0) > 0:
            ultima_positiva[ip] = row

    def montar(row):
        ip = row.get("address", "").strip()
        exp = int(row.get("expire", 0) or 0)
        st = int(row.get("state", 0) or 0)
        dur = int(row.get("valid_lifetime", 0) or 0)
        ativo = (st == 0 and exp > agora)
        mac = (row.get("hwaddr", "") or "").lower()
        obtida = exp - dur if (exp and dur) else 0
        return {
            "ip": ip,
            "mac": row.get("hwaddr", ""),
            "hostname": row.get("hostname", "") or "—",
            "validade": datetime.fromtimestamp(exp).strftime("%d/%m/%Y %H:%M:%S") if exp else "—",
            "estado": "Ativa" if ativo else "Expirada/Libertada",
            "obtida": datetime.fromtimestamp(obtida).strftime("%d/%m/%Y %H:%M:%S") if obtida else "—",
            "renova_em": datetime.fromtimestamp(obtida + renew_timer).strftime("%d/%m/%Y %H:%M:%S") if (ativo and obtida) else "—",
            "origem": "Reserva" if por_mac_reservado.get(mac) == ip else "Faixa dinâmica",
        }

    saida = []
    for ip, row in ultima.items():
        # No Kea 2.6.3 deste laboratório, a cada renovação (de endereço reservado e da faixa dinâmica) o arquivo recebe a linha da
        # concessão (valid_lifetime=3600) e uma linha de encerramento (valid_lifetime=0) com o instante da concessão, enquanto o
        # journal registra a renovação normal, sem nenhum DHCPRELEASE. Uma liberação explícita grava a mesma linha de encerramento,
        # então o arquivo não permite distinguir as duas coisas. A tela usa a última concessão com validade positiva e a data
        # de validade dela: o endereço aparece como ativo até vencer.
        positiva = ultima_positiva.get(ip)
        saida.append(montar(positiva if positiva is not None else row))
    return saida

def situacao_da_reserva(reserva, concessoes):
    """Distingue reserva (regra de configuração) de concessão (o que o Kea entregou e até quando)."""
    mac = reserva["mac"].lower()
    for c in concessoes:
        if c["mac"].lower() == mac and c["estado"] == "Ativa":
            igual = (c["ip"] == reserva["ip"])
            return {"ativa": True, "ip": c["ip"], "validade": c["validade"], "igual": igual,
                    "texto": ("Concessão ativa com o IP reservado, até %s" % c["validade"]) if igual
                    else "Concessão ativa com %s (outro IP), até %s" % (c["ip"], c["validade"])}
    return {"ativa": False, "ip": "", "validade": "", "igual": False, "texto": "Sem concessão ativa"}

def listar_snapshots_dhcp():
    os.makedirs(BACKUPS_DIR, exist_ok=True)
    return sorted([f for f in os.listdir(BACKUPS_DIR) if f.endswith(".json")], reverse=True)[:10]

def restaurar_snapshot_dhcp(nome_snap):
    caminho = os.path.join(BACKUPS_DIR, os.path.basename(nome_snap))
    if not os.path.isfile(caminho):
        return False, "Snapshot nao encontrado."
    return aplicar_estado_dhcp(json.load(open(caminho, encoding="utf-8")), salvar_snapshot=True)


def alterar_reserva_dhcp(estado, mac_original, mac, ip, hostname):
    """Altera uma reserva existente (MAC, IP e/ou nome). Devolve (ok, mensagem, novo_estado).
    Não grava nada: quem chama aplica o novo estado, o que gera snapshot, valida no Kea e reinicia."""
    mac_original = (mac_original or "").strip().lower().replace("-", ":")
    atual = next((r for r in estado["reservations"] if r["mac"] == mac_original), None)
    if atual is None:
        return False, "Reserva nao encontrada.", None
    ok, msg, nova = validar_reserva_dhcp(mac, ip, hostname, estado["reservations"], ignorar_mac=mac_original)
    if not ok:
        return False, msg, None
    if nova == atual:
        return False, "Nada a alterar: os valores informados sao iguais aos da reserva.", None
    novo_estado = dict(estado)
    novo_estado["reservations"] = [nova if r["mac"] == mac_original else r for r in estado["reservations"]]
    return True, "OK", novo_estado
