"""Testes do agente VirtualBox com um VBoxManage de mentira (não toca o VirtualBox real).

O VBoxManage falso grava cada chamada em um arquivo e devolve saídas fixas. Rodar com:
    python -m unittest agente/test_vbox_agent.py        (a partir da pasta console-n2)
O que estes testes NÃO provam: a saída real do PowerShell/CIM no Windows (consumo por processo) e o efeito de
`guestproperty set` em uma VM real. Isso só se confirma ao vivo, no anfitrião.
"""
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
import unittest.mock
import urllib.error
import urllib.request

AQUI = os.path.dirname(os.path.abspath(__file__))

FALSO = r"""#!/bin/bash
echo "$@" >> "$FAKE_DIR/chamadas.log"
case "$1 $2" in
  "list vms")
    echo '"DEBIAN-SERVIDOR" {aaaaaaaa-0000-0000-0000-000000000001}'
    echo '"lab-a" {aaaaaaaa-0000-0000-0000-000000000002}'
    ;;
  "list runningvms")
    echo '"lab-a" {aaaaaaaa-0000-0000-0000-000000000002}'
    ;;
  "guestproperty enumerate")
    echo "Name: /N2/hostname, value: lab-a, timestamp: 1797512700000000000, flags: "
    echo "Name: /N2/instance-id, value: 1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed, timestamp: 1797512700000000001, flags: "
    echo "Name: /Outra/chave, value: ignorada, timestamp: 1, flags: "
    ;;
  "modifyvm "*)
    ;;
esac
if [ "$1" = "modifyvm" ] && [ -f "$FAKE_DIR/falha_modifyvm" ]; then echo "modifyvm falhou" >&2; exit 1; fi
exit 0
"""


class AgenteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.fake = os.path.join(cls.tmp.name, "VBoxManage")
        with open(cls.fake, "w", encoding="utf-8") as f:
            f.write(FALSO)
        os.chmod(cls.fake, os.stat(cls.fake).st_mode | stat.S_IEXEC)
        os.environ["VBOXMANAGE_PATH"] = cls.fake
        os.environ["VBOX_AGENT_TOKEN"] = "token-de-teste"
        os.environ["FAKE_DIR"] = cls.tmp.name
        sys.path.insert(0, AQUI)
        import importlib
        import vbox_agent
        cls.ag = importlib.reload(vbox_agent)
        cls.srv = cls.ag.ThreadingHTTPServer(("127.0.0.1", 0), cls.ag.AgentHandler)
        cls.url = "http://127.0.0.1:%d" % cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.tmp.cleanup()

    def setUp(self):
        for n in ("chamadas.log", "falha_modifyvm"):
            try:
                os.remove(os.path.join(self.tmp.name, n))
            except FileNotFoundError:
                pass

    def chamadas(self):
        try:
            return [l.split() for l in open(os.path.join(self.tmp.name, "chamadas.log"), encoding="utf-8").read().splitlines()]
        except FileNotFoundError:
            return []

    def post(self, payload, token="token-de-teste"):
        req = urllib.request.Request(self.url, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "X-VBox-Token": token})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    # -- configuração
    def test_clonar_e_configurar_usam_os_mesmos_argumentos_do_modifyvm(self):
        st, r = self.post({"acao": "clonar", "base": "BASE-LINUX-v1", "nome": "lab-b", "cpus": 2, "ram": 2048, "vrde_port": 3392})
        self.assertEqual(st, 200, r)
        mods = [c for c in self.chamadas() if c[0] == "modifyvm"]
        self.assertEqual(mods[-1], self.ag.args_configuracao("lab-b", 2, 2048, 3392))
        self.assertIn("clonevm", [c[0] for c in self.chamadas()])
        self.chamadas_antes = len(self.chamadas())
        st, r = self.post({"acao": "configurar", "nome": "lab-b", "cpus": 2, "ram": 2048, "vrde_port": 3392})
        self.assertEqual(st, 200, r)
        self.assertEqual([c for c in self.chamadas() if c[0] == "modifyvm"][-1], mods[-1])      # idempotente: mesmos argumentos

    def test_configurar_recusa_vm_protegida_e_nome_fora_do_padrao(self):
        for nome in ("DEBIAN-SERVIDOR", "UBUNTU-CLIENTE", "BASE-LINUX-v1", "lab-x; rm -rf /", "../lab-a"):
            st, r = self.post({"acao": "configurar", "nome": nome, "cpus": 1, "ram": 1024, "vrde_port": 3391})
            self.assertEqual(st, 403, nome)
        self.assertEqual([c for c in self.chamadas() if c[0] == "modifyvm"], [])

    def test_falha_do_modifyvm_na_clonagem_desfaz_o_clone(self):
        open(os.path.join(self.tmp.name, "falha_modifyvm"), "w").close()
        st, r = self.post({"acao": "clonar", "base": "BASE-LINUX-v1", "nome": "lab-c", "cpus": 1, "ram": 1024, "vrde_port": 3393})
        self.assertEqual(st, 500)
        self.assertIn(["unregistervm", "lab-c", "--delete"], self.chamadas())

    # -- identidade
    def test_identidade_grava_tres_propriedades_do_convidado(self):
        st, r = self.post({"acao": "identidade", "nome": "lab-a", "hostname": "lab-a",
                           "instance_id": "1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed", "owner": "aluno"})
        self.assertEqual(st, 200, r)
        props = [c[3:] for c in self.chamadas() if c[:2] == ["guestproperty", "set"]]
        self.assertEqual(props, [["/N2/hostname", "lab-a"], ["/N2/instance-id", "1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed"], ["/N2/owner", "aluno"]])

    def test_identidade_recusa_valores_fora_do_padrao_e_vm_protegida(self):
        for cfg in ({"hostname": "Lab A"}, {"hostname": "lab-a;ls"}, {"instance_id": "x y"}, {"owner": "a b"}):
            base = {"acao": "identidade", "nome": "lab-a", "hostname": "lab-a", "instance_id": "1b9d6bcd-bbfd", "owner": "aluno"}
            base.update(cfg)
            self.assertEqual(self.post(base)[0], 400, cfg)
        st, _ = self.post({"acao": "identidade", "nome": "BASE-LINUX-v1", "hostname": "x", "instance_id": "1b9d6bcd-bbfd", "owner": "a"})
        self.assertEqual(st, 403)
        self.assertEqual([c for c in self.chamadas() if c[:2] == ["guestproperty", "set"]], [])

    # -- consumo (por processo da VM) e leitura da identidade
    # Cada VM tem três processos com o mesmo --comment: lançador e dois filhos do endurecimento (o último roda a VM)
    PROCS = [
        {"pid": 10, "ram_mb": 8.0, "cpu_s": 0.0, "dt": 1.0, "cmd": '"C:\\VBox\\VBoxHeadless.exe" --comment lab-a --startvm u1 --vrde config'},
        {"pid": 11, "ram_mb": 5.0, "cpu_s": 0.0, "dt": 1.0, "cmd": "60ea-suplib-2ndchild --comment lab-a --startvm u1 --vrde config"},
        {"pid": 12, "ram_mb": 700.0, "cpu_s": 2.0, "dt": 1.0, "cmd": "60ea-suplib-3rdchild --comment lab-a --startvm u1 --vrde config"},
        {"pid": 13, "ram_mb": 300.0, "cpu_s": None, "dt": 1.0, "cmd": "VBoxHeadless.exe --comment lab-b --startvm u2"},
        {"pid": 14, "ram_mb": 900.0, "cpu_s": 0.0, "dt": 1.0, "cmd": "VBoxHeadless.exe --comment lab-aa --startvm u3"},
    ]

    def test_consumo_vem_do_processo_da_vm(self):
        with unittest.mock.patch.object(self.ag, "ler_processos_vm", return_value=self.PROCS), \
                unittest.mock.patch.object(self.ag.os, "cpu_count", return_value=4):
            st, r = self.post({"acao": "consumo", "nomes": ["lab-a", "lab-b", "lab-zz"]})
        self.assertEqual(st, 200)
        # lab-a: soma dos três processos (713 MB) e 2,0 s de CPU em 1 s sobre 4 processadores lógicos = 50 % da CPU total;
        # lab-aa não se confunde com lab-a; sem leitura anterior (processo novo) o cpu_pct vai nulo e só a memória é
        # informada; VM sem processo fica de fora
        self.assertEqual(r["consumo"], {"lab-a": {"cpu_pct": 50.0, "ram_mb": 713}, "lab-b": {"cpu_pct": None, "ram_mb": 300}})

    def test_consumo_sem_leitura_do_powershell_devolve_vazio(self):
        with unittest.mock.patch.object(self.ag, "ler_processos_vm", return_value=None):
            st, r = self.post({"acao": "consumo", "nomes": ["lab-a"]})
        self.assertEqual((st, r["consumo"]), (200, {}))

    def test_consumo_ignora_nomes_protegidos_invalidos_e_limita_a_lista(self):
        nomes = ["DEBIAN-SERVIDOR", "lab-a; ls", 5, "lab-a"] + ["lab-%d" % i for i in range(20)]
        vistos = []
        with unittest.mock.patch.object(self.ag, "consumo_das_vms", side_effect=lambda n: vistos.append(list(n)) or {}):
            self.post({"acao": "consumo", "nomes": nomes})
        self.assertEqual(len(vistos), 1)
        self.assertNotIn("DEBIAN-SERVIDOR", vistos[0])
        self.assertNotIn("lab-a; ls", vistos[0])
        self.assertLessEqual(len(vistos[0]), self.ag.MAX_NOMES_CONSUMO)

    def test_interpretar_processos(self):
        texto = ('4242\t524288000\t10.5\t11.5\t1.01\t"C:\\Program Files\\VBox\\VBoxHeadless.exe" --comment lab-a --startvm abc\r\n'
                 '7\t1048576\t-1\t2\t1.0\tVBoxHeadless.exe --comment lab-novo --startvm z\n'
                 'lixo sem tabulacao\n'
                 'x\ty\t1\t2\t3\tcmd\n')
        procs = self.ag.interpretar_processos(texto)
        self.assertEqual([p["pid"] for p in procs], [4242, 7])
        self.assertEqual(procs[0]["ram_mb"], 500.0)
        self.assertAlmostEqual(procs[0]["cpu_s"], 1.0)
        self.assertIsNone(procs[1]["cpu_s"])
        self.assertEqual([p["pid"] for p in self.ag.processos_da_vm(procs, "lab-a")], [4242])
        self.assertEqual(self.ag.processos_da_vm(procs, "lab"), [])             # só casa o nome inteiro
        self.assertEqual(self.ag.interpretar_processos(""), [])

    def test_identidade_ler_devolve_so_as_propriedades_n2(self):
        st, r = self.post({"acao": "identidade_ler", "nome": "lab-a"})
        self.assertEqual(st, 200, r)
        self.assertEqual(r["propriedades"], {"/N2/hostname": "lab-a", "/N2/instance-id": "1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed"})
        self.assertEqual(self.post({"acao": "identidade_ler", "nome": "DEBIAN-SERVIDOR"})[0], 403)

    # -- token e metricas do host
    def test_token_errado_e_recusado_e_o_host_informa_cpus_logicos(self):
        self.assertEqual(self.post({"acao": "listar"}, token="errado")[0], 403)
        st, r = self.post({"acao": "ping"})
        self.assertEqual(st, 200)
        self.assertGreaterEqual(r["host_metrics"]["cpus_logicos"], 1)


if __name__ == "__main__":
    unittest.main()
