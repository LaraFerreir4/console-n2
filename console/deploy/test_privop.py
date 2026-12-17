"""Testes do helper privilegiado, em diretório temporário (não toca o sistema).

Rodar:  python3 -m unittest deploy/test_privop.py -v   (a partir de console/)
"""
import importlib.machinery
import importlib.util
import io
import json
import os
import pwd
import sqlite3
import tarfile
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

CAMINHO = Path(__file__).with_name("console-privop")
loader = importlib.machinery.SourceFileLoader("console_privop", str(CAMINHO))
spec = importlib.util.spec_from_loader("console_privop", loader)
P = importlib.util.module_from_spec(spec)
loader.exec_module(P)


def chamar(fn, *args, entrada=None):
    """Roda uma operação e devolve (código, json)."""
    buf = io.StringIO()
    codigo = 0
    with redirect_stdout(buf), mock.patch("sys.stdin", io.StringIO(entrada or "")):
        try:
            fn(list(args))
        except SystemExit as e:
            codigo = e.code
    linha = [l for l in buf.getvalue().splitlines() if l.strip()][-1]
    return codigo, json.loads(linha)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        raiz = Path(self.tmp.name)
        self.raiz = raiz
        self.console = raiz / "home/vboxuser/console"
        (self.console / "backups_tmp").mkdir(parents=True)
        (raiz / "etc/bind/zones").mkdir(parents=True)
        (raiz / "etc/kea").mkdir(parents=True)
        eu = pwd.getpwuid(os.getuid()).pw_name
        patches = [
            mock.patch.object(P, "RAIZ", str(raiz)),
            mock.patch.object(P, "USUARIO_CONSOLE", eu),
            mock.patch.object(P, "PASTA_CONSOLE", str(self.console)),
            mock.patch.object(P, "PASTA_TMP", str(self.console / "backups_tmp")),
            mock.patch.object(P, "FONTES_DIR", [str(raiz / "etc/bind"), str(raiz / "etc/kea")]),
            mock.patch.object(P, "RESTAURACAO_PREV", str(raiz / "var/restore-prev")),
            mock.patch.object(P, "SSH_DROPIN", str(raiz / "etc/ssh/10-console-n2.conf")),
            mock.patch.object(P, "SSH_VERSOES", str(raiz / "var/ssh-versoes")),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        (raiz / "etc/ssh").mkdir(parents=True)
        for nome, tabela in [("db.sqlite3", "usuarios"), ("auditoria.sqlite3", "eventos")]:
            c = sqlite3.connect(self.console / nome)
            c.execute(f"create table {tabela}(v text)")
            c.execute(f"insert into {tabela} values ('original')")
            c.commit()
            c.close()
        (self.console / "lab_state.json").write_text('{"v": "original"}')
        (raiz / "etc/bind/named.conf.local").write_text("zone original;\n")
        (raiz / "etc/bind/zones/db.empresa.test").write_text("original\n")
        (raiz / "etc/bind/rndc.key").write_text("SEGREDO-RNDC")
        (raiz / "etc/kea/kea-dhcp4.conf").write_text("{}")

    def nome(self):
        return "backup_n2_20261216_120000.tar.gz"


class BackupHelper(Base):
    def test_cria_pacote_consistente_sem_segredos(self):
        cod, r = chamar(P.backup_criar, self.nome())
        self.assertEqual(cod, 0, r)
        caminho = self.console / "backups_tmp" / self.nome()
        self.assertEqual(oct(caminho.stat().st_mode & 0o777), "0o600")
        with tarfile.open(caminho) as t:
            nomes = t.getnames()
        rel = lambda p: os.path.relpath(p, self.raiz)
        self.assertIn(rel(self.console / "db.sqlite3"), nomes)
        self.assertIn(rel(self.console / "auditoria.sqlite3"), nomes)
        self.assertIn(rel(self.raiz / "etc/bind/zones/db.empresa.test"), nomes)
        self.assertFalse([n for n in nomes if n.endswith("rndc.key")], "rndc.key não pode ir no pacote")

    def test_nome_de_arquivo_invalido_e_recusado(self):
        for ruim in ["../x.tar.gz", "backup_n2_1.tar.gz", "x", "backup_n2_20261216_120000.tar.gz;id", "/etc/passwd"]:
            cod, r = chamar(P.backup_criar, ruim)
            self.assertEqual(cod, 2, ruim)
            cod, r = chamar(P.backup_restaurar, ruim)
            self.assertEqual(cod, 2, ruim)

    def test_nao_sobrescreve_nem_segue_link_simbolico(self):
        destino = self.console / "backups_tmp" / self.nome()
        alvo = self.raiz / "alvo-sensivel"
        alvo.write_text("nao-apagar")
        destino.symlink_to(alvo)
        cod, r = chamar(P.backup_criar, self.nome())
        self.assertEqual(cod, 2)
        self.assertEqual(alvo.read_text(), "nao-apagar")

    def test_restaura_banco_e_dns_mas_nunca_a_auditoria(self):
        chamar(P.backup_criar, self.nome())
        # estado muda depois do backup
        c = sqlite3.connect(self.console / "db.sqlite3"); c.execute("update usuarios set v='alterado'"); c.commit(); c.close()
        c = sqlite3.connect(self.console / "auditoria.sqlite3"); c.execute("insert into eventos values ('evento novo')"); c.commit(); c.close()
        (self.raiz / "etc/bind/zones/db.empresa.test").write_text("alterado\n")
        with mock.patch.object(P, "rodar", return_value=mock.Mock(returncode=0, stdout="", stderr="")):
            cod, r = chamar(P.backup_restaurar, self.nome())
        self.assertEqual(cod, 0, r)
        self.assertEqual(sqlite3.connect(self.console / "db.sqlite3").execute("select v from usuarios").fetchone()[0], "original")
        self.assertEqual((self.raiz / "etc/bind/zones/db.empresa.test").read_text(), "original\n")
        eventos = [l[0] for l in sqlite3.connect(self.console / "auditoria.sqlite3").execute("select v from eventos")]
        self.assertEqual(eventos, ["original", "evento novo"])     # a trilha não voltou no tempo
        self.assertTrue(list((self.raiz / "var/restore-prev").rglob("db.empresa.test")), "cópia do estado anterior")

    def fabricar(self, membros):
        caminho = self.console / "backups_tmp" / self.nome()
        with tarfile.open(caminho, "w:gz") as t:
            for nome, conteudo, tipo in membros:
                ti = tarfile.TarInfo(nome)
                if tipo == "link":
                    ti.type = tarfile.SYMTYPE
                    ti.linkname = "/etc/passwd"
                    t.addfile(ti)
                else:
                    dados = conteudo.encode()
                    ti.size = len(dados)
                    t.addfile(ti, io.BytesIO(dados))
        return caminho

    def test_pacote_com_caminho_fora_da_lista_e_recusado_sem_escrever_nada(self):
        maus = [
            [("../fora.txt", "x", "f")],
            [("/etc/passwd", "x", "f")],
            [("etc/bind/../passwd", "x", "f")],
            [("etc/ssh/sshd_config", "x", "f")],
            [("home/vboxuser/console/views.py", "x", "f")],
            [("etc/bind/atalho", "", "link")],
            [(os.path.relpath(self.console / "db.sqlite3", self.raiz), "bom", "f"), ("etc/sudoers.d/x", "x", "f")],
        ]
        for membros in maus:
            self.fabricar(membros)
            with mock.patch.object(P, "rodar") as r:
                cod, resp = chamar(P.backup_restaurar, self.nome())
            self.assertEqual(cod, 2, membros)
            self.assertIn("não permitidos", resp["msg"])
            r.assert_not_called()
        self.assertEqual(sqlite3.connect(self.console / "db.sqlite3").execute("select v from usuarios").fetchone()[0], "original")

    def test_pacote_que_expande_demais_e_recusado(self):
        self.fabricar([(os.path.relpath(self.raiz / "etc/bind/grande", self.raiz), "x" * 2048, "f")])
        with mock.patch.object(P, "LIMITE_RESTAURACAO", 1024), mock.patch.object(P, "rodar") as r:
            cod, resp = chamar(P.backup_restaurar, self.nome())
        self.assertEqual(cod, 2)
        self.assertIn("passa de", resp["msg"])
        r.assert_not_called()
        self.assertFalse((self.raiz / "etc/bind/grande").exists())


class SshConfigHelper(Base):
    def fake_rodar(self, sshd_t_ok=True, efetivo=3):
        def f(args, **kw):
            if args[:2] == ["/usr/sbin/sshd", "-t"]:
                return mock.Mock(returncode=0 if sshd_t_ok else 1, stdout="", stderr="" if sshd_t_ok else "Bad configuration option")
            if args[:2] == ["/usr/sbin/sshd", "-T"]:
                return mock.Mock(returncode=0, stdout="port 22\nmaxauthtries %d\n" % efetivo, stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")
        return f

    def test_aplica_valida_e_recarrega(self):
        with mock.patch.object(P, "rodar", side_effect=self.fake_rodar(efetivo=3)) as r:
            cod, resp = chamar(P.ssh_config, "aplicar", "3")
        self.assertEqual(cod, 0, resp)
        self.assertIn("MaxAuthTries 3", Path(P.SSH_DROPIN).read_text())
        chamadas = [c.args[0] for c in r.call_args_list]
        self.assertIn(["/usr/sbin/sshd", "-t"], chamadas)
        self.assertIn(["/usr/bin/systemctl", "reload", "ssh"], chamadas)
        self.assertLess(chamadas.index(["/usr/sbin/sshd", "-t"]), chamadas.index(["/usr/bin/systemctl", "reload", "ssh"]))

    def test_valores_invalidos_nao_tocam_o_arquivo(self):
        for ruim in ["0", "11", "-1", "abc", "3;id", "03x", ""]:
            with mock.patch.object(P, "rodar") as r:
                cod, _ = chamar(P.ssh_config, "aplicar", ruim)
            self.assertEqual(cod, 2, ruim)
            r.assert_not_called()
        self.assertFalse(os.path.exists(P.SSH_DROPIN))

    def test_sintaxe_recusada_reverte_para_a_versao_anterior(self):
        Path(P.SSH_DROPIN).write_text("MaxAuthTries 5\n")
        with mock.patch.object(P, "rodar", side_effect=self.fake_rodar(sshd_t_ok=False)) as r:
            cod, resp = chamar(P.ssh_config, "aplicar", "2")
        self.assertEqual(cod, 2)
        self.assertEqual(Path(P.SSH_DROPIN).read_text(), "MaxAuthTries 5\n")
        self.assertNotIn(["/usr/bin/systemctl", "reload", "ssh"], [c.args[0] for c in r.call_args_list])

    def test_sintaxe_recusada_sem_versao_anterior_remove_o_arquivo(self):
        with mock.patch.object(P, "rodar", side_effect=self.fake_rodar(sshd_t_ok=False)):
            cod, _ = chamar(P.ssh_config, "aplicar", "2")
        self.assertEqual(cod, 2)
        self.assertFalse(os.path.exists(P.SSH_DROPIN))

    def test_valor_efetivo_diferente_reverte(self):
        with mock.patch.object(P, "rodar", side_effect=self.fake_rodar(efetivo=6)):   # outro arquivo prevalece
            cod, resp = chamar(P.ssh_config, "aplicar", "2")
        self.assertEqual(cod, 2)
        self.assertFalse(os.path.exists(P.SSH_DROPIN))

    def test_restaurar_volta_a_versao_guardada_e_depois_ao_padrao(self):
        with mock.patch.object(P, "rodar", side_effect=self.fake_rodar(efetivo=3)):
            chamar(P.ssh_config, "aplicar", "3")
        with mock.patch.object(P, "rodar", side_effect=self.fake_rodar(efetivo=4)):
            chamar(P.ssh_config, "aplicar", "4")
        self.assertEqual(len(os.listdir(P.SSH_VERSOES)), 1)
        with mock.patch.object(P, "rodar", side_effect=self.fake_rodar()):
            cod, _ = chamar(P.ssh_config, "restaurar")
        self.assertEqual(cod, 0)
        self.assertIn("MaxAuthTries 3", Path(P.SSH_DROPIN).read_text())
        with mock.patch.object(P, "rodar", side_effect=self.fake_rodar()):
            chamar(P.ssh_config, "restaurar")
        self.assertFalse(os.path.exists(P.SSH_DROPIN))


class ContasHelper(Base):
    def test_nomes_invalidos_ou_protegidos_sao_recusados(self):
        for nome in ["root", "suporte", "administrador", "ftpuser", "vboxuser", "A", "ab", "1abc", "a b", "a;id", "../x", "x" * 40, "UPPER"]:
            with mock.patch.object(P, "rodar") as r:
                cod, _ = chamar(P.conta_provisionar, nome, entrada="senha-longa-ok\n")
            self.assertEqual(cod, 2, nome)
            r.assert_not_called()
            cod, _ = chamar(P.conta_remover, nome)
            self.assertEqual(cod, 2, nome)

    def test_senha_curta_ou_com_dois_pontos_e_recusada(self):
        for senha in ["curta", "tem:doispontos-ok", ""]:
            with mock.patch.object(P, "rodar") as r, mock.patch.object(P, "_gecos", return_value=None):
                cod, _ = chamar(P.conta_provisionar, "novo1", entrada=senha + "\n")
            self.assertEqual(cod, 2, senha)
            r.assert_not_called()

    def test_conta_existente_fora_do_console_nao_e_alterada_nem_removida(self):
        with mock.patch.object(P, "_gecos", return_value="Maria Silva"), mock.patch.object(P, "rodar") as r:
            cod, resp = chamar(P.conta_provisionar, "maria", entrada="uma-senha-longa\n")
            self.assertEqual(cod, 2)
            cod, resp = chamar(P.conta_remover, "maria")
            self.assertEqual(cod, 0)
            self.assertTrue(resp.get("preservada"))
        r.assert_not_called()

    def test_conta_criada_pelo_console_e_provisionada_e_removida(self):
        eu = pwd.getpwuid(os.getuid())
        fake_pw = mock.Mock(pw_uid=eu.pw_uid, pw_gid=eu.pw_gid, pw_dir=str(self.raiz / "home/novo1"))
        (self.raiz / "home/novo1").mkdir(parents=True)
        com = []
        with mock.patch.object(P, "_gecos", side_effect=[None, "console-n2"]), \
             mock.patch.object(P.pwd, "getpwnam", return_value=fake_pw), \
             mock.patch.object(P, "rodar", side_effect=lambda a, **k: (com.append((a, k.get("input"))), mock.Mock(returncode=0, stdout="", stderr=""))[1]):
            cod, _ = chamar(P.conta_provisionar, "novo1", entrada="uma-senha-longa\n")
        self.assertEqual(cod, 0)
        self.assertEqual(com[0][0][0], "/usr/sbin/useradd")
        self.assertIn("console-n2", com[0][0])
        self.assertEqual(com[1], (["/usr/sbin/chpasswd"], "novo1:uma-senha-longa\n"))
        self.assertTrue((self.raiz / "home/novo1/Maildir/new").is_dir())
        self.assertEqual(oct((self.raiz / "home/novo1/Maildir/cur").stat().st_mode & 0o777), "0o700")
        com.clear()
        with mock.patch.object(P, "_gecos", return_value="console-n2"), \
             mock.patch.object(P, "rodar", side_effect=lambda a, **k: (com.append(a), mock.Mock(returncode=0, stdout="", stderr=""))[1]):
            cod, _ = chamar(P.conta_remover, "novo1")
        self.assertEqual(cod, 0)
        self.assertEqual(com, [["/usr/sbin/userdel", "-r", "novo1"]])


class ServicoEOutros(unittest.TestCase):
    def test_servico_so_aceita_acao_e_nome_da_lista(self):
        for args in [["restart", "cron"], ["restart", "apache2;id"], ["enable", "apache2"], ["restart"], ["restart", "apache2", "x"],
                     ["disable", "ssh"], ["restart", "../x"], ["mask", "named"], []]:
            with mock.patch.object(P, "rodar") as r:
                cod, resp = chamar(P.servico, *args)
            self.assertEqual(cod, 2, args)
            r.assert_not_called()

    def test_servico_executa_systemctl_com_caminho_absoluto_e_lista(self):
        respostas = iter([mock.Mock(returncode=0, stdout="", stderr=""), mock.Mock(returncode=0, stdout="active\n", stderr="")])
        with mock.patch.object(P, "rodar", side_effect=lambda a, **k: next(respostas)) as r:
            cod, resp = chamar(P.servico, "restart", "vsftpd")
        self.assertEqual(cod, 0)
        self.assertEqual(resp["estado"], "active")
        self.assertEqual(r.call_args_list[0].args[0], ["/usr/bin/systemctl", "restart", "vsftpd"])

    def test_servico_que_falha_devolve_codigo_2_e_o_erro(self):
        respostas = iter([mock.Mock(returncode=1, stdout="", stderr="Unit nao encontrada"), mock.Mock(returncode=3, stdout="inactive\n", stderr="")])
        with mock.patch.object(P, "rodar", side_effect=lambda a, **k: next(respostas)):
            cod, resp = chamar(P.servico, "start", "named")
        self.assertEqual(cod, 2)
        self.assertIn("Unit nao encontrada", resp["msg"])

    def test_rndc_reload_nao_aceita_argumentos(self):
        with mock.patch.object(P, "rodar") as r:
            cod, _ = chamar(P.rndc_reload, "freeze")
        self.assertEqual(cod, 2)
        r.assert_not_called()
        with mock.patch.object(P, "rodar", return_value=mock.Mock(returncode=0, stdout="server reload successful", stderr="")) as r:
            cod, resp = chamar(P.rndc_reload)
        self.assertEqual(cod, 0)
        self.assertEqual(r.call_args.args[0], ["/usr/sbin/rndc", "reload"])

    def test_hostname_valida_antes_de_chamar_hostnamectl(self):
        for ruim in ["", "-a", "a b", "a;id", "a$(id)", "x" * 64, "a_b", "--static"]:
            with mock.patch.object(P, "rodar") as r:
                cod, _ = chamar(P.hostname_alterar, ruim)
            self.assertEqual(cod, 2, repr(ruim))
            r.assert_not_called()
        with mock.patch.object(P, "rodar", return_value=mock.Mock(returncode=0, stdout="", stderr="")) as r:
            cod, resp = chamar(P.hostname_alterar, "DEBIAN-LAB")
        self.assertEqual(cod, 0)
        self.assertEqual(r.call_args.args[0], ["/usr/bin/hostnamectl", "set-hostname", "DEBIAN-LAB"])

    def test_concessoes_do_kea_somente_leitura_com_limite(self):
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp, "leases.csv")
            arq.write_text("address,hwaddr\n192.168.100.101,aa\n")
            with mock.patch.object(P, "LEASES_KEA", str(arq)):
                cod, resp = chamar(P.kea_concessoes)
                self.assertEqual(cod, 0)
                self.assertIn("192.168.100.101", resp["csv"])
                with mock.patch.object(P, "LIMITE_LEASES", 5):
                    cod, resp = chamar(P.kea_concessoes)
                self.assertEqual(cod, 2)
            with mock.patch.object(P, "LEASES_KEA", str(Path(tmp, "nao-existe.csv"))):
                cod, resp = chamar(P.kea_concessoes)
                self.assertEqual((cod, resp["csv"]), (0, ""))
            cod, _ = chamar(P.kea_concessoes, "/etc/shadow")
            self.assertEqual(cod, 2)


class Entrada(unittest.TestCase):
    def test_exige_root_e_operacao_conhecida(self):
        with mock.patch.object(P.os, "geteuid", return_value=1000):
            cod, r = chamar(lambda a: P.principal(["console-privop", "backup-criar"]))
        self.assertEqual(cod, 2)
        with mock.patch.object(P.os, "geteuid", return_value=0):
            cod, r = chamar(lambda a: P.principal(["console-privop", "formatar-disco"]))
        self.assertEqual(cod, 2)
        self.assertIn("desconhecida", r["msg"])

    def test_nao_ha_execucao_de_shell_nem_leitura_de_ambiente(self):
        codigo = CAMINHO.read_text(encoding="utf-8")
        self.assertNotIn("shell=True", codigo)
        self.assertNotIn("os.environ", codigo)
        self.assertNotIn("os.system", codigo)


if __name__ == "__main__":
    unittest.main()
