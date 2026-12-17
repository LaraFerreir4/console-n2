"""Cliente do helper privilegiado (deploy/console-privop).

O console roda como usuário comum. Tudo o que exige root passa por uma operação
fechada do helper, liberada no sudoers por um único comando. Aqui só se monta a
chamada; a validação final é do helper.
"""
import json
import os
import subprocess

HELPER = "/usr/local/sbin/console-privop"


def disponivel():
    return os.path.isfile(HELPER)


def chamar(*args, entrada=None, timeout=90):
    """Executa uma operação do helper e devolve o dicionário JSON que ele imprime."""
    if not disponivel():
        return {"ok": False, "msg": "Helper privilegiado não instalado (%s)." % HELPER}
    try:
        r = subprocess.run(["sudo", "-n", HELPER, *args], input=entrada,
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "msg": "Tempo esgotado na operação privilegiada."}
    linhas = [l for l in r.stdout.strip().splitlines() if l.strip()]
    if linhas:
        try:
            return json.loads(linhas[-1])
        except ValueError:
            pass
    erro = (r.stderr or r.stdout).strip()
    return {"ok": False, "msg": erro or "Operação privilegiada falhou (código %s)." % r.returncode}
