import json, os, re, subprocess
from . import privop
from datetime import datetime

ZONES_DIR = "/etc/bind/zones"
BACKUPS_DIR = "/etc/bind/zones/backups"
STATE_FILE = "/etc/bind/zones/records_state.json"
FORWARD_FILE = "/etc/bind/zones/db.empresa.test"
REVERSE_FILE = "/etc/bind/zones/db.192.168.100"
DOMINIO = "empresa.test"
ZONA_REVERSA = "100.168.192.in-addr.arpa"
TIPOS_PERMITIDOS = {"A", "CNAME", "MX", "TXT", "PTR"}

def _proximo_serial(serial_atual=None):
    hoje = datetime.now().strftime("%Y%m%d")
    if serial_atual and str(serial_atual).startswith(hoje):
        seq = int(str(serial_atual)[8:]) + 1
        return f"{hoje}{seq:02d}"
    return f"{hoje}01"

def _estado_inicial():
    return {
        "serial": _proximo_serial(),
        "records": [
            {"id": 1, "zona": "DIRETA", "nome": "ns1", "tipo": "A", "valor": "192.168.100.10", "prioridade": None},
            {"id": 2, "zona": "DIRETA", "nome": "console", "tipo": "A", "valor": "192.168.100.10", "prioridade": None},
            {"id": 3, "zona": "DIRETA", "nome": "site", "tipo": "A", "valor": "192.168.100.10", "prioridade": None},
            {"id": 4, "zona": "DIRETA", "nome": "correio", "tipo": "A", "valor": "192.168.100.10", "prioridade": None},
            {"id": 5, "zona": "DIRETA", "nome": "@", "tipo": "MX", "valor": "correio.empresa.test.", "prioridade": 10},
            {"id": 6, "zona": "DIRETA", "nome": "cliente", "tipo": "A", "valor": "192.168.100.20", "prioridade": None},
            {"id": 7, "zona": "REVERSA", "nome": "10", "tipo": "PTR", "valor": "console.empresa.test.", "prioridade": None},
            {"id": 8, "zona": "REVERSA", "nome": "20", "tipo": "PTR", "valor": "cliente.empresa.test.", "prioridade": None},
        ]
    }

def carregar_estado_dns():
    os.makedirs(BACKUPS_DIR, exist_ok=True)
    if not os.path.exists(STATE_FILE):
        estado = _estado_inicial()
        aplicar_estado_dns(estado, salvar_snapshot=False)
        return estado
    return json.load(open(STATE_FILE, encoding="utf-8"))

def validar_registro_dns(zona, nome, tipo, valor, prioridade_raw, records_existentes, ignorar_id=None):
    if zona not in {"DIRETA", "REVERSA"} or tipo not in TIPOS_PERMITIDOS:
        return False, "Zona ou tipo DNS invalido.", None
    nome, valor = nome.strip().lower(), valor.strip().lower()
    if zona == "REVERSA":
        if tipo != "PTR" or not nome.isdigit() or not (1 <= int(nome) <= 254):
            return False, "Na zona reversa use PTR e octeto entre 1 e 254.", None
        if not re.match(r"^[a-z0-9.-]+\.$", valor):
            return False, "Destino PTR deve terminar com ponto.", None
    else:
        if tipo == "PTR" or (nome != "@" and not re.match(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", nome)):
            return False, "Nome de host invalido para zona direta.", None
        if tipo == "A":
            partes = valor.split(".")
            if len(partes) != 4 or not all(p.isdigit() and 0 <= int(p) <= 255 for p in partes):
                return False, "IPv4 invalido para registo A.", None
        elif tipo in {"CNAME", "MX"} and not re.match(r"^[a-z0-9.-]+\.$", valor):
            return False, f"Valor de {tipo} deve terminar com ponto.", None
    prioridade = None
    if tipo == "MX":
        if not str(prioridade_raw).isdigit() or not (1 <= int(prioridade_raw) <= 65535):
            return False, "Prioridade MX invalida.", None
        prioridade = int(prioridade_raw)
    for reg in records_existentes:
        if ignorar_id and reg["id"] == ignorar_id:
            continue
        if reg["zona"] == zona and reg["nome"] == nome and reg["tipo"] == tipo and reg["valor"] == valor:
            return False, "Registo duplicado nesta zona.", None
        if zona == "DIRETA" and reg["zona"] == "DIRETA" and reg["nome"] == nome and (reg["tipo"] == "CNAME" or tipo == "CNAME"):
            return False, "Conflito: CNAME nao pode coexistir com outros registos.", None
    return True, "OK", {"zona": zona, "nome": nome, "tipo": tipo, "valor": valor, "prioridade": prioridade}

def _renderizar_arquivos_zona(estado):
    s = estado["serial"]
    cab = f"$TTL 300\n@ IN SOA ns1.{DOMINIO}. admin.{DOMINIO}. (\n  {s} 3600 900 604800 300 )\n@ IN NS ns1.{DOMINIO}.\n\n"
    fwd, rev = [cab], [cab]
    for r in estado["records"]:
        rn, rt, rv, rp = r["nome"], r["tipo"], r["valor"], r["prioridade"]
        if r["zona"] == "DIRETA":
            if rt == "MX":
                fwd.append(f"{rn} IN MX {rp} {rv}\n")
            else:
                fwd.append(f"{rn} IN {rt} {rv}\n")
        else:
            rev.append(f"{rn} IN PTR {rv}\n")
    return "".join(fwd), "".join(rev)

def aplicar_estado_dns(novo_estado, salvar_snapshot=True):
    os.makedirs(BACKUPS_DIR, exist_ok=True)
    ant = json.load(open(STATE_FILE, encoding="utf-8")) if os.path.exists(STATE_FILE) else None
    if salvar_snapshot and ant:
        aserial = ant["serial"]
        agora = datetime.now().strftime("%H%M%S")
        snap = f"snapshot_{aserial}_{agora}.json"
        json.dump(ant, open(os.path.join(BACKUPS_DIR, snap), "w", encoding="utf-8"), indent=2)
    novo_estado["serial"] = _proximo_serial(ant["serial"] if ant else None)
    txt_f, txt_r = _renderizar_arquivos_zona(novo_estado)
    tmp_f, tmp_r = FORWARD_FILE + ".tmp", REVERSE_FILE + ".tmp"
    open(tmp_f, "w", encoding="utf-8").write(txt_f)
    open(tmp_r, "w", encoding="utf-8").write(txt_r)
    c1 = subprocess.run(["/usr/bin/named-checkconf", "/etc/bind/named.conf"], capture_output=True, text=True)
    c2 = subprocess.run(["/usr/bin/named-checkzone", DOMINIO, tmp_f], capture_output=True, text=True)
    c3 = subprocess.run(["/usr/bin/named-checkzone", ZONA_REVERSA, tmp_r], capture_output=True, text=True)
    if c1.returncode != 0 or c2.returncode != 0 or c3.returncode != 0:
        os.remove(tmp_f); os.remove(tmp_r)
        err = (c1.stderr or c2.stdout or c3.stdout).strip()
        return False, f"Validacao BIND falhou: {err}"
    os.replace(tmp_f, FORWARD_FILE); os.replace(tmp_r, REVERSE_FILE)
    json.dump(novo_estado, open(STATE_FILE, "w", encoding="utf-8"), indent=2)
    _recarregar_named()
    nserial = novo_estado["serial"]
    return True, f"Zonas aplicadas (Serial {nserial})."

def _recarregar_named():
    """rndc reload; se falhar, reinicia o named. Os dois passos vão pelo helper privilegiado."""
    if not privop.chamar("rndc-reload", timeout=20).get("ok"):
        privop.chamar("servico", "restart", "named", timeout=30)


def listar_snapshots_dns():
    os.makedirs(BACKUPS_DIR, exist_ok=True)
    return sorted([f for f in os.listdir(BACKUPS_DIR) if f.endswith(".json")], reverse=True)[:10]

def restaurar_snapshot_dns(nome_snapshot):
    caminho = os.path.join(BACKUPS_DIR, os.path.basename(nome_snapshot))
    if not os.path.isfile(caminho):
        return False, "Snapshot nao encontrado."
    return aplicar_estado_dns(json.load(open(caminho, encoding="utf-8")), salvar_snapshot=True)

def consultar_dig_local(fqdn, tipo="A"):
    if not re.match(r"^[a-zA-Z0-9.-]+$", fqdn) or tipo not in TIPOS_PERMITIDOS:
        return "Parametros invalidos."
    cmd = ["dig", "@127.0.0.1", "-x", fqdn, "+time=2", "+tries=1"] if tipo == "PTR" else ["dig", "@127.0.0.1", fqdn, tipo, "+time=2", "+tries=1"]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=4).stdout.strip()
