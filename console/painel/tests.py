"""Testes do Console N2: auditoria, sessão, autorização, injeção, SSH, backup e laboratório.

Nenhum teste toca o Debian: subprocess, ftplib, smtplib e o helper privilegiado são
simulados. Rodar com:  python manage.py test painel
"""
import csv
import io
import json
import os
import re
import tempfile
import time
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.db import connections
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from . import audit, backup_engine, ssh_ops
from .models import EventoAuditoria, EventoAuditoriaErro, PerfilUsuario

BANCOS = {"default", "auditoria"}


def criar_usuario(nome, funcao, senha="senha-de-teste-1"):
    u = User.objects.create_user(nome, f"{nome}@empresa.test", senha)
    PerfilUsuario.objects.create(user=u, funcao=funcao)
    return u


def cliente_logado(nome, funcao):
    criar_usuario(nome, funcao)
    c = Client()
    assert c.login(username=nome, password="senha-de-teste-1")
    s = c.session
    s["login_em"] = time.time()
    s.save()
    return c


class BaseTest(TestCase):
    databases = BANCOS

    def setUp(self):
        from . import middleware
        middleware._vistos.clear()      # o filtro de consultas repetidas é global ao processo
        super().setUp()


def eventos(**filtro):
    return EventoAuditoria.objects.using("auditoria").filter(**filtro)


class AuditoriaPersistenteTests(BaseTest):

    def novo(self, acao="teste", usuario="ana", resultado="sucesso"):
        return audit.gravar(usuario=usuario, perfil="ADMIN", tipo="acao", recurso="x", acao=acao,
                            resultado=resultado, correlacao="c1")

    def test_cadeia_de_hashes_integra(self):
        for i in range(4):
            self.novo(f"evento {i}")
        ok, total, ruim = audit.verificar_cadeia()
        self.assertEqual((ok, total, ruim), (True, 4, None))
        lista = list(eventos().order_by("id"))
        self.assertEqual(lista[0].hash_anterior, audit.HASH_INICIAL)
        self.assertEqual(lista[1].hash_anterior, lista[0].hash_evento)

    def test_evento_gravado_nao_se_altera_nem_se_apaga(self):
        e = self.novo()
        e.acao = "outra"
        with self.assertRaises(EventoAuditoriaErro):
            e.save()
        with self.assertRaises(EventoAuditoriaErro):
            e.delete()
        with self.assertRaises(EventoAuditoriaErro):
            EventoAuditoria.objects.using("auditoria").all().update(acao="x")
        with self.assertRaises(EventoAuditoriaErro):
            EventoAuditoria.objects.using("auditoria").all().delete()

    def test_banco_recusa_update_e_delete_diretos(self):
        e = self.novo()
        with connections["auditoria"].cursor() as cur:
            with self.assertRaises(Exception) as ctx:
                cur.execute("UPDATE painel_eventoauditoria SET acao='adulterado' WHERE id=%s", [e.id])
            self.assertIn("somente de acrescimo", str(ctx.exception))
        with connections["auditoria"].cursor() as cur:
            with self.assertRaises(Exception):
                cur.execute("DELETE FROM painel_eventoauditoria WHERE id=%s", [e.id])

    def test_adulteracao_por_quem_remove_o_gatilho_e_detectada(self):
        self.novo("a")
        alvo = self.novo("b")
        self.novo("c")
        with connections["auditoria"].cursor() as cur:   # o que faria um administrador do banco
            cur.execute("DROP TRIGGER painel_auditoria_sem_update")
            cur.execute("UPDATE painel_eventoauditoria SET acao='adulterado' WHERE id=%s", [alvo.id])
        ok, total, ruim = audit.verificar_cadeia()
        self.assertFalse(ok)
        self.assertEqual(ruim, alvo.id)

    def test_sanear_remove_segredos(self):
        self.assertNotIn("abc123", audit.sanear("senha=abc123 e token: abc123"))
        self.assertNotIn("abc123", audit.sanear('{"password": "abc123"}'))
        chave = "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n-----END OPENSSH PRIVATE KEY-----"
        self.assertNotIn("AAAA", audit.sanear("x " + chave))
        self.assertEqual(len(audit.sanear("a" * 5000, 100)), 100)

    def test_falha_de_gravacao_nao_derruba_a_operacao(self):
        with mock.patch.object(EventoAuditoria, "save", side_effect=RuntimeError("disco cheio")):
            self.assertIsNone(self.novo())

    def test_resultado_negado_e_inferido_da_descricao(self):
        self.assertEqual(audit.resultado_para("Exclusão de 'x' bloqueada", "falha"), "negado")
        self.assertEqual(audit.resultado_para("Upload recusado", "falha"), "negado")
        self.assertEqual(audit.resultado_para("Erro de rede", "falha"), "falha")
        self.assertEqual(audit.resultado_para("Ok", "sucesso"), "sucesso")


class LoginESessaoTests(BaseTest):

    def setUp(self):
        super().setUp()
        criar_usuario("ana", "ADMIN")

    def test_login_logout_e_consulta_ficam_na_trilha(self):
        c = Client()
        r = c.post(reverse("login"), {"username": "ana", "password": "senha-de-teste-1"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(eventos(usuario="ana", acao="Login", resultado="sucesso").exists())
        r = c.get(reverse("servicos"))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(eventos(usuario="ana", tipo="consulta", acao__contains="/servicos/").exists())
        self.assertTrue(r.headers.get("X-Correlacao"))
        c.get(reverse("logout"))
        self.assertTrue(eventos(usuario="ana", acao="Logout").exists())
        self.assertEqual(c.get(reverse("servicos")).status_code, 302)   # sessão invalidada no logout

    def test_senha_errada_e_registrada_sem_a_senha(self):
        Client().post(reverse("login"), {"username": "ana", "password": "segredo-errado-xyz"})
        e = eventos(usuario="ana", resultado="falha").get()
        self.assertNotIn("segredo-errado-xyz", e.acao + e.detalhe)

    def test_limite_de_tentativas_bloqueia_ate_a_senha_certa(self):
        c = Client()
        for _ in range(settings.CONSOLE_LOGIN_MAX_FALHAS):
            c.post(reverse("login"), {"username": "ana", "password": "errada"})
        r = c.post(reverse("login"), {"username": "ana", "password": "senha-de-teste-1"})
        self.assertEqual(r.status_code, 429)
        self.assertNotIn("_auth_user_id", c.session)
        self.assertTrue(eventos(usuario="ana", resultado="negado", tipo="autenticacao").exists())

    def test_sessao_expira_por_tempo_absoluto(self):
        c = cliente_logado("bia", "OPERADOR")
        s = c.session
        s["login_em"] = time.time() - settings.CONSOLE_SESSAO_MAXIMA_S - 5
        s.save()
        r = c.get(reverse("servicos"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login/", r["Location"])
        self.assertTrue(eventos(usuario="bia", acao__contains="expiração absoluta").exists())

    def test_cookies_e_configuracao_segura(self):
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)
        self.assertEqual(settings.SESSION_COOKIE_SAMESITE, "Lax")
        self.assertEqual(settings.CSRF_COOKIE_SAMESITE, "Lax")
        self.assertTrue(settings.SESSION_EXPIRE_AT_BROWSER_CLOSE)
        self.assertLessEqual(settings.SESSION_COOKIE_AGE, 3600)
        self.assertFalse(settings.DEBUG)
        self.assertNotIn("*", settings.ALLOWED_HOSTS)

    def test_csrf_e_exigido_nos_posts(self):
        c = Client(enforce_csrf_checks=True)
        c.force_login(User.objects.get(username="ana"))
        s = c.session
        s["login_em"] = time.time()
        s.save()
        r = c.post("/servicos/apache2/restart/")
        self.assertEqual(r.status_code, 403)


class AutorizacaoETrilhaTests(BaseTest):

    def test_leitor_nao_acessa_a_auditoria_e_a_tentativa_fica_registrada(self):
        c = cliente_logado("lia", "LEITOR")
        r = c.get(reverse("auditoria"))
        self.assertEqual(r.status_code, 302)
        self.assertTrue(eventos(usuario="lia", resultado="negado").exists())

    def test_operador_ve_so_as_proprias_acoes_e_admin_ve_todas(self):
        adm = cliente_logado("ana", "ADMIN")
        op = cliente_logado("bia", "OPERADOR")
        adm.get(reverse("servicos"))
        op.get(reverse("servicos"))
        corpo = op.get(reverse("auditoria")).content.decode()
        self.assertIn("bia", corpo)
        self.assertNotRegex(corpo, r"<td>ana</td>")
        corpo = adm.get(reverse("auditoria")).content.decode()
        self.assertRegex(corpo, r"<td>ana</td>")
        self.assertRegex(corpo, r"<td>bia</td>")

    def test_operador_nao_filtra_por_outro_usuario(self):
        cliente_logado("ana", "ADMIN").get(reverse("servicos"))
        op = cliente_logado("bia", "OPERADOR")
        corpo = op.get(reverse("auditoria") + "?usuario=ana").content.decode()
        self.assertNotRegex(corpo, r"<td>ana</td>")

    def test_exportacao_csv_neutraliza_formulas_e_e_auditada(self):
        adm = cliente_logado("ana", "ADMIN")
        audit.gravar(usuario="=cmd|' /C calc'!A0", perfil="LEITOR", tipo="acao", recurso="x",
                     acao="@SOMA(1+1)", resultado="falha", correlacao="c9")
        r = adm.get(reverse("auditoria") + "?exportar=csv")
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/csv", r["Content-Type"])
        linhas = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
        self.assertEqual(linhas[0][:3], ["id", "instante", "usuario"])
        todas = [c for l in linhas[1:] for c in l]
        self.assertIn("'=cmd|' /C calc'!A0", todas)
        self.assertIn("'@SOMA(1+1)", todas)
        self.assertTrue(eventos(usuario="ana", acao__contains="Exportação").exists())

    def test_verificacao_da_cadeia_pelo_admin(self):
        adm = cliente_logado("ana", "ADMIN")
        corpo = adm.get(reverse("auditoria") + "?verificar=1").content.decode()
        self.assertIn("Cadeia de hashes íntegra", corpo)

    def test_dashboard_mostra_operacoes_persistidas_do_proprio_usuario(self):
        c = cliente_logado("bia", "OPERADOR")
        with mock.patch("painel.views.testar_http_apache", return_value={"status_code": 200, "status_texto": "200 OK", "latencia_ms": 1, "instante": "x", "sucesso": True}):
            audit.gravar(usuario="bia", perfil="OPERADOR", tipo="acao", recurso="x", acao="Backup de teste", resultado="sucesso", correlacao="c")
            audit.gravar(usuario="zé", perfil="OPERADOR", tipo="acao", recurso="x", acao="Ação alheia", resultado="sucesso", correlacao="c")
            corpo = c.get(reverse("dashboard")).content.decode()
        self.assertIn("Backup de teste", corpo)
        self.assertNotIn("Ação alheia", corpo)


class ServicosTests(BaseTest):

    def test_get_nao_executa_servico(self):
        c = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.views.privop.chamar") as ch:
            r = c.get("/servicos/apache2/restart/")
        self.assertEqual(r.status_code, 405)
        ch.assert_not_called()

    def test_injecao_de_comando_pela_url_e_recusada(self):
        c = cliente_logado("ana", "ADMIN")
        for nome in ["apache2;id", "apache2 && reboot", "$(id)", "../../bin/sh", "nao-existe"]:
            with mock.patch("painel.views.privop.chamar") as ch:
                c.post(f"/servicos/{nome.replace('/', '%2F')}/restart/")
            ch.assert_not_called()
        with mock.patch("painel.views.privop.chamar") as ch:
            c.post("/servicos/apache2/format-disk/")
        ch.assert_not_called()
        self.assertTrue(eventos(usuario="ana", acao__contains="fora da lista").exists())

    def test_leitor_nao_controla_servico(self):
        c = cliente_logado("lia", "LEITOR")
        with mock.patch("painel.views.privop.chamar") as ch:
            r = c.post("/servicos/apache2/stop/")
        self.assertEqual(r.status_code, 302)
        ch.assert_not_called()
        self.assertTrue(eventos(usuario="lia", resultado="negado").exists())

    def test_o_pedido_vai_ao_helper_como_argumentos_separados(self):
        c = cliente_logado("bia", "OPERADOR")
        with mock.patch("painel.views.privop.chamar", return_value={"ok": True, "msg": "ok", "estado": "active"}) as ch, \
             mock.patch("painel.views.estado_servico", return_value="active"), mock.patch("painel.views.time.sleep"):
            c.post("/servicos/vsftpd/restart/")
        self.assertEqual(ch.call_args.args, ("servico", "restart", "vsftpd"))
        self.assertTrue(eventos(usuario="bia", acao="Serviço 'vsftpd': restart", resultado="sucesso").exists())

    def test_parar_ssh_e_so_do_administrador(self):
        op = cliente_logado("bia", "OPERADOR")
        with mock.patch("painel.views.privop.chamar") as ch:
            op.post("/servicos/ssh/stop/")
        ch.assert_not_called()
        adm = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.views.privop.chamar", return_value={"ok": True, "msg": "ok"}) as ch, \
             mock.patch("painel.views.estado_servico", return_value="inactive"), mock.patch("painel.views.time.sleep"):
            adm.post("/servicos/ssh/stop/")
        self.assertEqual(ch.call_args.args, ("servico", "stop", "ssh"))

    def test_estado_inesperado_e_relatado_como_falha(self):
        c = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.views.privop.chamar", return_value={"ok": True, "msg": "ok"}), \
             mock.patch("painel.views.estado_servico", return_value="inactive"), mock.patch("painel.views.time.sleep"):
            c.post("/servicos/apache2/start/")
        self.assertTrue(eventos(usuario="ana", resultado="falha", acao__contains="sem o estado esperado").exists())

    def test_recusa_do_helper_vira_falha_registrada(self):
        c = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.views.privop.chamar", return_value={"ok": False, "msg": "Helper privilegiado não instalado"}):
            c.post("/servicos/apache2/restart/")
        self.assertTrue(eventos(usuario="ana", resultado="falha", acao__contains="Falha ao executar").exists())


class DnsEdicaoTests(BaseTest):
    ESTADO = {"serial": "2026121501", "records": [
        {"id": 1, "zona": "DIRETA", "nome": "www", "tipo": "A", "valor": "192.168.100.10", "prioridade": None},
        {"id": 2, "zona": "DIRETA", "nome": "@", "tipo": "MX", "valor": "mail.empresa.test.", "prioridade": 10}]}

    def estado(self):
        return json.loads(json.dumps(self.ESTADO))

    def test_admin_altera_o_valor_e_a_zona_e_reaplicada_com_snapshot(self):
        c = cliente_logado("ana", "ADMIN")
        capturado = {}

        def aplicar(est, salvar_snapshot=True):
            capturado["est"], capturado["snap"] = est, salvar_snapshot
            return True, "Zonas aplicadas (Serial 2026121502)."
        with mock.patch("painel.views.carregar_estado_dns", side_effect=self.estado), \
             mock.patch("painel.views.aplicar_estado_dns", side_effect=aplicar):
            r = c.post(reverse("dns"), {"acao": "editar", "reg_id": "1", "valor": "192.168.100.20"})
        self.assertEqual(r.status_code, 302)
        www = [x for x in capturado["est"]["records"] if x["id"] == 1][0]
        self.assertEqual((www["valor"], www["nome"], www["tipo"]), ("192.168.100.20", "www", "A"))
        self.assertTrue(capturado["snap"])
        e = eventos(usuario="ana", acao__contains="alterado").get()
        self.assertIn("192.168.100.10 -> 192.168.100.20", e.detalhe)

    def test_valor_invalido_ou_registro_inexistente_nao_chega_ao_bind(self):
        c = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.views.carregar_estado_dns", side_effect=self.estado), \
             mock.patch("painel.views.aplicar_estado_dns") as ap:
            c.post(reverse("dns"), {"acao": "editar", "reg_id": "1", "valor": "999.1.1.1"})
            c.post(reverse("dns"), {"acao": "editar", "reg_id": "99", "valor": "192.168.100.5"})
            c.post(reverse("dns"), {"acao": "editar", "reg_id": "abc", "valor": "192.168.100.5"})
            c.post(reverse("dns"), {"acao": "editar", "reg_id": "2", "valor": "mail.empresa.test.", "prioridade": "0"})
        ap.assert_not_called()
        self.assertEqual(eventos(usuario="ana", tipo="acao").exclude(resultado="sucesso").count(), 4)

    def test_so_o_administrador_altera_registro(self):
        for nome, funcao in (("bia", "OPERADOR"), ("lia", "LEITOR")):
            c = cliente_logado(nome, funcao)
            with mock.patch("painel.views.carregar_estado_dns", side_effect=self.estado), \
                 mock.patch("painel.views.aplicar_estado_dns") as ap:
                c.post(reverse("dns"), {"acao": "editar", "reg_id": "1", "valor": "192.168.100.20"})
            ap.assert_not_called()
            self.assertTrue(eventos(usuario=nome, acao__contains="bloqueada").exists())

    def test_tela_mostra_o_botao_alterar_so_para_o_administrador(self):
        for funcao, esperado in (("ADMIN", True), ("OPERADOR", False)):
            c = cliente_logado("u_" + funcao.lower(), funcao)
            with mock.patch("painel.views.carregar_estado_dns", side_effect=self.estado), \
                 mock.patch("painel.views.listar_snapshots_dns", return_value=[]), \
                 mock.patch("painel.views.subprocess.run", return_value=mock.Mock(returncode=0, stdout="active", stderr="")):
                corpo = c.get(reverse("dns")).content.decode()
            self.assertEqual('value="editar"' in corpo, esperado, funcao)


class DnsDhcpPrivilegiosTests(BaseTest):
    def test_dns_recarrega_pelo_helper_e_reinicia_se_o_reload_falhar(self):
        from . import dns_engine
        with mock.patch("painel.dns_engine.privop.chamar", side_effect=[{"ok": False}, {"ok": True}]) as ch:
            if not hasattr(dns_engine, "_recarregar_named"):
                self.skipTest("sem função isolada de reload")
            dns_engine._recarregar_named()
        self.assertEqual([c.args for c in ch.call_args_list], [("rndc-reload",), ("servico", "restart", "named")])

    def test_concessoes_do_kea_vem_do_helper_quando_o_diretorio_e_restrito(self):
        from . import dhcp_engine
        csv_kea = ("address,hwaddr,client_id,valid_lifetime,expire,subnet_id,fqdn_fwd,fqdn_rev,hostname,state,user_context\n"
                   "192.168.100.101,08:00:27:aa:bb:cc,,3600,%d,1,0,0,ubuntu-cliente,0,\n" % (int(time.time()) + 3000))
        with mock.patch("painel.dhcp_engine.open", side_effect=PermissionError, create=True), \
             mock.patch("painel.dhcp_engine.privop.chamar", return_value={"ok": True, "csv": csv_kea}) as ch:
            lista = dhcp_engine.listar_concessoes_reais()
        ch.assert_called_once_with("kea-concessoes", timeout=20)
        self.assertEqual(lista[0]["ip"], "192.168.100.101")
        self.assertEqual(lista[0]["estado"], "Ativa")

    def test_sem_concessoes_devolve_lista_vazia(self):
        from . import dhcp_engine
        with mock.patch("painel.dhcp_engine.open", side_effect=PermissionError, create=True), \
             mock.patch("painel.dhcp_engine.privop.chamar", return_value={"ok": False, "msg": "x"}):
            self.assertEqual(dhcp_engine.listar_concessoes_reais(), [])


class DhcpReservaTests(BaseTest):
    """Alteração de reserva, preservação da configuração válida e distinção entre reserva e concessão."""
    ESTADO = {"interface": "enp0s8", "subnet": "192.168.100.0/24", "pool_inicio": "192.168.100.100",
              "pool_fim": "192.168.100.150", "valid_lifetime": 3600, "dns_server": "192.168.100.10",
              "domain_name": "empresa.test",
              "reservations": [{"mac": "08:00:27:4c:67:d2", "ip": "192.168.100.20", "hostname": "ubuntu-cliente"},
                               {"mac": "08:00:27:aa:bb:cc", "ip": "192.168.100.30", "hostname": "outro"}]}

    def estado(self):
        return json.loads(json.dumps(self.ESTADO))

    def csv_kea(self, mac="08:00:27:4c:67:d2", ip="192.168.100.20", dur=3600, resta=3000, state=0):
        return ("address,hwaddr,client_id,valid_lifetime,expire,subnet_id,fqdn_fwd,fqdn_rev,hostname,state,user_context\n"
                "%s,%s,,%d,%d,1,0,0,ubuntu-cliente,%d,\n" % (ip, mac, dur, int(time.time()) + resta, state))

    def test_validacao_ignora_a_propria_reserva_mas_nao_as_outras(self):
        from painel.dhcp_engine import validar_reserva_dhcp
        res = self.estado()["reservations"]
        self.assertTrue(validar_reserva_dhcp("08:00:27:4c:67:d2", "192.168.100.21", "u", res, ignorar_mac="08:00:27:4c:67:d2")[0])
        self.assertFalse(validar_reserva_dhcp("08:00:27:4c:67:d2", "192.168.100.21", "u", res)[0])          # sem ignorar: MAC duplicado
        ok, msg, _ = validar_reserva_dhcp("08:00:27:4c:67:d2", "192.168.100.30", "u", res, ignorar_mac="08:00:27:4c:67:d2")
        self.assertFalse(ok)
        self.assertIn("ja esta reservado", msg)                                                        # IP de outra reserva
        ok, msg, _ = validar_reserva_dhcp("08:00:27:aa:bb:cc", "192.168.100.31", "u", res, ignorar_mac="08:00:27:4c:67:d2")
        self.assertFalse(ok)                                                                          # MAC de outra reserva

    def test_alterar_reserva_troca_o_ip_na_mesma_posicao(self):
        from painel.dhcp_engine import alterar_reserva_dhcp
        ok, msg, novo = alterar_reserva_dhcp(self.estado(), "08:00:27:4c:67:d2", "08:00:27:4c:67:d2", "192.168.100.21", "ubuntu-cliente")
        self.assertTrue(ok, msg)
        self.assertEqual([r["ip"] for r in novo["reservations"]], ["192.168.100.21", "192.168.100.30"])
        self.assertEqual(self.estado()["reservations"][0]["ip"], "192.168.100.20")                     # o estado original não mudou

    def test_alterar_recusa_valores_iguais_ip_fora_da_faixa_e_reserva_inexistente(self):
        from painel.dhcp_engine import alterar_reserva_dhcp
        igual = alterar_reserva_dhcp(self.estado(), "08:00:27:4c:67:d2", "08:00:27:4c:67:d2", "192.168.100.20", "ubuntu-cliente")
        self.assertFalse(igual[0])
        self.assertIn("Nada a alterar", igual[1])
        for ip in ("192.168.100.10", "192.168.100.120", "10.0.0.5", "192.168.100.300"):
            self.assertFalse(alterar_reserva_dhcp(self.estado(), "08:00:27:4c:67:d2", "08:00:27:4c:67:d2", ip, "x")[0], ip)
        self.assertFalse(alterar_reserva_dhcp(self.estado(), "08:00:27:00:00:01", "08:00:27:00:00:01", "192.168.100.40", "x")[0])

    def test_tela_aplica_com_snapshot_e_avisa_da_concessao_ativa(self):
        c = cliente_logado("ana", "ADMIN")
        capturado = {}

        def aplicar(est, salvar_snapshot=True):
            capturado["est"], capturado["snap"] = est, salvar_snapshot
            return True, "Configuracao Kea aplicada na interface enp0s8."
        with mock.patch("painel.views.carregar_estado_dhcp", side_effect=self.estado), \
             mock.patch("painel.views.aplicar_estado_dhcp", side_effect=aplicar), \
             mock.patch("painel.dhcp_engine._ler_concessoes", return_value=self.csv_kea()):
            r = c.post(reverse("dhcp"), {"acao": "alterar_reserva", "mac_original": "08:00:27:4c:67:d2",
                                         "mac": "08:00:27:4c:67:d2", "ip": "192.168.100.21", "hostname": "ubuntu-cliente"}, follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(capturado["snap"])
        self.assertEqual(capturado["est"]["reservations"][0]["ip"], "192.168.100.21")
        texto = " ".join(str(m) for m in r.context["messages"])
        self.assertIn("mantém esse endereço até renovar", texto)
        e = eventos(usuario="ana", acao__contains="Reserva DHCP alterada").get()
        self.assertIn("192.168.100.20 -> 08:00:27:4c:67:d2 192.168.100.21", e.acao)

    def test_kea_recusa_e_a_configuracao_anterior_fica(self):
        c = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.views.carregar_estado_dhcp", side_effect=self.estado), \
             mock.patch("painel.views.aplicar_estado_dhcp", return_value=(False, "Validacao Kea falhou: erro")), \
             mock.patch("painel.dhcp_engine._ler_concessoes", return_value=""):
            r = c.post(reverse("dhcp"), {"acao": "alterar_reserva", "mac_original": "08:00:27:4c:67:d2",
                                         "mac": "08:00:27:4c:67:d2", "ip": "192.168.100.21", "hostname": "x"}, follow=True)
        texto = " ".join(str(m) for m in r.context["messages"])
        self.assertIn("A configuração anterior foi preservada", texto)
        self.assertTrue(eventos(usuario="ana", acao__contains="Reserva DHCP alterada", resultado="falha").exists())

    def test_so_o_administrador_altera_reserva(self):
        c = cliente_logado("bia", "OPERADOR")
        with mock.patch("painel.views.carregar_estado_dhcp", side_effect=self.estado), \
             mock.patch("painel.views.aplicar_estado_dhcp") as ap:
            c.post(reverse("dhcp"), {"acao": "alterar_reserva", "mac_original": "08:00:27:4c:67:d2",
                                     "mac": "08:00:27:4c:67:d2", "ip": "192.168.100.21", "hostname": "x"})
        ap.assert_not_called()

    def test_remover_reserva_avisa_que_a_concessao_continua(self):
        c = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.views.carregar_estado_dhcp", side_effect=self.estado), \
             mock.patch("painel.views.aplicar_estado_dhcp", return_value=(True, "Configuracao Kea aplicada na interface enp0s8.")), \
             mock.patch("painel.dhcp_engine._ler_concessoes", return_value=self.csv_kea()):
            r = c.post(reverse("dhcp"), {"acao": "remover_reserva", "mac": "08:00:27:4c:67:d2"}, follow=True)
        texto = " ".join(str(m) for m in r.context["messages"])
        self.assertIn("remover a reserva não a revoga", texto)

    def test_concessao_mostra_origem_obtencao_e_proxima_renovacao(self):
        from painel import dhcp_engine
        with mock.patch("painel.dhcp_engine._ler_concessoes", return_value=self.csv_kea(resta=3000)):
            c = dhcp_engine.listar_concessoes_reais(self.estado()["reservations"])[0]
        self.assertEqual(c["origem"], "Reserva")
        self.assertEqual(c["estado"], "Ativa")
        self.assertNotEqual(c["obtida"], "—")
        self.assertNotEqual(c["renova_em"], "—")
        with mock.patch("painel.dhcp_engine._ler_concessoes", return_value=self.csv_kea(ip="192.168.100.101", mac="08:00:27:7d:7e:fc")):
            self.assertEqual(dhcp_engine.listar_concessoes_reais(self.estado()["reservations"])[0]["origem"], "Faixa dinâmica")

    def csv_pares(self, ip, mac, dur=3600, resta=3000, extra_marcador=True):
        """Padrão observado no Kea 2.6.3 do laboratório, em reservas e na faixa dinâmica: a linha da concessão e, logo depois,
        uma linha de encerramento (valid_lifetime=0, expire = instante da concessão)."""
        agora = int(time.time())
        obtida = agora + resta - dur
        linhas = ["address,hwaddr,client_id,valid_lifetime,expire,subnet_id,fqdn_fwd,fqdn_rev,hostname,state,user_context,pool_id",
                  "%s,%s,,%d,%d,1,0,0,host,0,,0" % (ip, mac, dur, agora + resta)]
        if extra_marcador:
            linhas.append("%s,%s,,0,%d,1,0,0,host,0,,0" % (ip, mac, obtida))
        return "\n".join(linhas) + "\n"

    def test_reserva_renovada_continua_ativa_apesar_da_linha_de_encerramento(self):
        from painel import dhcp_engine
        with mock.patch("painel.dhcp_engine._ler_concessoes", return_value=self.csv_pares("192.168.100.20", "08:00:27:4c:67:d2")):
            c = dhcp_engine.listar_concessoes_reais(self.estado()["reservations"])[0]
        self.assertEqual((c["origem"], c["estado"]), ("Reserva", "Ativa"))
        self.assertNotEqual(c["obtida"], "—")
        self.assertNotEqual(c["renova_em"], "—")

    def test_faixa_dinamica_renovada_tambem_fica_ativa_apesar_da_linha_de_encerramento(self):
        from painel import dhcp_engine
        csv_din = self.csv_pares("192.168.100.101", "08:00:27:7d:7e:fc")
        with mock.patch("painel.dhcp_engine._ler_concessoes", return_value=csv_din):
            c = dhcp_engine.listar_concessoes_reais(self.estado()["reservations"])[0]
        self.assertEqual((c["origem"], c["estado"]), ("Faixa dinâmica", "Ativa"))

    def test_reserva_so_com_linha_de_encerramento_e_liberada(self):
        from painel import dhcp_engine
        texto = ("address,hwaddr,client_id,valid_lifetime,expire,subnet_id,fqdn_fwd,fqdn_rev,hostname,state,user_context,pool_id\n"
                 "192.168.100.20,08:00:27:4c:67:d2,,0,%d,1,0,0,host,0,,0\n" % (int(time.time()) - 60))
        with mock.patch("painel.dhcp_engine._ler_concessoes", return_value=texto):
            c = dhcp_engine.listar_concessoes_reais(self.estado()["reservations"])[0]
        self.assertEqual(c["estado"], "Expirada/Libertada")

    def test_reserva_com_concessao_ja_vencida_nao_fica_ativa(self):
        from painel import dhcp_engine
        with mock.patch("painel.dhcp_engine._ler_concessoes", return_value=self.csv_pares("192.168.100.20", "08:00:27:4c:67:d2", resta=-120)):
            c = dhcp_engine.listar_concessoes_reais(self.estado()["reservations"])[0]
        self.assertEqual(c["estado"], "Expirada/Libertada")

    def test_situacao_da_reserva_separa_reserva_de_concessao(self):
        from painel.dhcp_engine import situacao_da_reserva
        res = self.estado()["reservations"][0]
        ativa = [{"ip": "192.168.100.20", "mac": "08:00:27:4C:67:D2", "estado": "Ativa", "validade": "17/12/2026 10:00:00"}]
        self.assertTrue(situacao_da_reserva(res, ativa)["igual"])
        outro_ip = [dict(ativa[0], ip="192.168.100.101")]
        s = situacao_da_reserva(res, outro_ip)
        self.assertTrue(s["ativa"])
        self.assertFalse(s["igual"])
        self.assertFalse(situacao_da_reserva(res, [dict(ativa[0], estado="Expirada/Libertada")])["ativa"])

    def test_tela_mostra_alterar_so_para_admin_e_a_nota_de_renovacao(self):
        with mock.patch("painel.views.carregar_estado_dhcp", side_effect=self.estado), \
             mock.patch("painel.dhcp_engine._ler_concessoes", return_value=self.csv_kea()), \
             mock.patch("painel.views.subprocess.run") as run:
            run.return_value.stdout = "active"
            adm = cliente_logado("ana", "ADMIN").get(reverse("dhcp")).content.decode()
            op = cliente_logado("bia", "OPERADOR").get(reverse("dhcp")).content.decode()
        self.assertIn('value="alterar_reserva"', adm)
        self.assertNotIn('value="alterar_reserva"', op)
        for corpo in (adm, op):
            self.assertIn("não revoga uma concessão ativa", corpo)
            self.assertIn("Concessão ativa com o IP reservado", corpo)


class DhcpAplicarTests(TestCase):
    """aplicar_estado_dhcp com arquivos de verdade numa pasta temporária. Cobre o defeito achado no teste ao vivo:
    o estado do console (dhcp_state.json) pertencia a root, a gravação falhava depois de o kea-dhcp4.conf já ter sido trocado."""

    def setUp(self):
        from . import dhcp_engine as de
        self.de = de
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.conf, self.estado, self.bkp = str(d / "kea-dhcp4.conf"), str(d / "dhcp_state.json"), str(d / "backups")
        self.kea = d / "kea-fake"
        self.kea.write_text("#!/bin/sh\nexit ${FAKE_KEA_RC:-0}\n")
        self.kea.chmod(0o755)
        for alvo, valor in (("KEA_CONF", self.conf), ("STATE_FILE", self.estado), ("BACKUPS_DIR", self.bkp)):
            p = mock.patch.object(de, alvo, valor)
            p.start()
            self.addCleanup(p.stop)
        for p in (mock.patch.object(de, "detectar_interface_interna", return_value="enp0s8"),
                  mock.patch.object(de.shutil, "which", return_value=str(self.kea))):
            p.start()
            self.addCleanup(p.stop)
        self.antigo = {"interface": "enp0s8", "subnet": "192.168.100.0/24", "pool_inicio": "192.168.100.100",
                       "pool_fim": "192.168.100.150", "valid_lifetime": 3600, "dns_server": "192.168.100.10",
                       "domain_name": "empresa.test",
                       "reservations": [{"mac": "08:00:27:4c:67:d2", "ip": "192.168.100.20", "hostname": "ubuntu-cliente"}]}
        Path(self.estado).write_text(json.dumps(self.antigo, indent=2))
        Path(self.conf).write_text('{"antiga": true}')
        self.novo = json.loads(json.dumps(self.antigo))
        self.novo["reservations"].append({"mac": "02:4e:32:00:00:a1", "ip": "192.168.100.60", "hostname": "teste"})

    def _ler(self, caminho):
        return Path(caminho).read_text()

    def test_troca_conf_e_estado_e_reinicia_o_kea(self):
        with mock.patch.object(self.de.privop, "chamar", return_value={"ok": True}) as ch:
            ok, msg = self.de.aplicar_estado_dhcp(self.novo, True)
        self.assertTrue(ok, msg)
        self.assertEqual(len(json.loads(self._ler(self.estado))["reservations"]), 2)
        reservas = json.loads(self._ler(self.conf))["Dhcp4"]["subnet4"][0]["reservations"]
        self.assertEqual([r["ip-address"] for r in reservas], ["192.168.100.20", "192.168.100.60"])
        ch.assert_called_once_with("servico", "restart", "kea-dhcp4-server", timeout=30)
        self.assertEqual(len(os.listdir(self.bkp)), 1)                      # snapshot do estado anterior
        self.assertFalse(any(n.endswith(".tmp") for n in os.listdir(self.tmp.name)))

    def test_substitui_estado_que_pertence_a_outro_usuario(self):
        if os.geteuid() != 0:
            self.skipTest("precisa de root para trocar o dono do arquivo de teste")
        os.chown(self.estado, 12345, 12345)
        os.chmod(self.estado, 0o644)
        with mock.patch.object(self.de.privop, "chamar", return_value={"ok": True}):
            ok, msg = self.de.aplicar_estado_dhcp(self.novo, True)
        self.assertTrue(ok, msg)
        self.assertEqual(os.stat(self.estado).st_uid, 0)                    # o arquivo foi trocado, nao reescrito no lugar
        self.assertEqual(len(json.loads(self._ler(self.estado))["reservations"]), 2)

    def test_validacao_do_kea_falha_nao_toca_em_nada(self):
        conf0, estado0 = self._ler(self.conf), self._ler(self.estado)
        with mock.patch.dict(os.environ, {"FAKE_KEA_RC": "1"}), \
             mock.patch.object(self.de.privop, "chamar") as ch:
            ok, msg = self.de.aplicar_estado_dhcp(self.novo, True)
        self.assertFalse(ok)
        self.assertIn("Validacao Kea falhou", msg)
        self.assertEqual((self._ler(self.conf), self._ler(self.estado)), (conf0, estado0))
        ch.assert_not_called()
        self.assertFalse(any(n.endswith(".tmp") for n in os.listdir(self.tmp.name)))

    def test_falha_ao_gravar_o_estado_restaura_a_configuracao(self):
        conf0, estado0 = self._ler(self.conf), self._ler(self.estado)
        real = self.de._trocar_arquivo
        chamadas = []

        def falha_no_estado(caminho, texto):
            chamadas.append(caminho)
            if caminho == self.estado and chamadas.count(self.estado) == 1:
                raise PermissionError(13, "Permission denied")
            return real(caminho, texto)

        with mock.patch.object(self.de, "_trocar_arquivo", side_effect=falha_no_estado), \
             mock.patch.object(self.de.privop, "chamar") as ch:
            ok, msg = self.de.aplicar_estado_dhcp(self.novo, True)
        self.assertFalse(ok)
        self.assertIn("restaurada", msg)
        self.assertEqual((self._ler(self.conf), self._ler(self.estado)), (conf0, estado0))
        ch.assert_not_called()                                              # o Kea nem chegou a ser reiniciado

    def test_kea_que_nao_reinicia_volta_para_a_configuracao_anterior(self):
        conf0, estado0 = self._ler(self.conf), self._ler(self.estado)
        respostas = [{"ok": False, "msg": "unit failed"}, {"ok": True}]
        with mock.patch.object(self.de.privop, "chamar", side_effect=respostas) as ch:
            ok, msg = self.de.aplicar_estado_dhcp(self.novo, True)
        self.assertFalse(ok)
        self.assertIn("nao reiniciou", msg)
        self.assertIn("unit failed", msg)
        self.assertEqual((self._ler(self.conf), self._ler(self.estado)), (conf0, estado0))
        self.assertEqual(ch.call_count, 2)                                  # reinicia de novo com a configuracao restaurada


class SshTests(BaseTest):

    def test_nao_existe_campo_de_comando_livre(self):
        c = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.ssh_ops.executar", return_value=(0, "ok")) as ex, \
             mock.patch("painel.views.privop.chamar", return_value={"ok": True, "maxauthtries": 6, "versoes": []}):
            c.post(reverse("terminal_ssh"), {"command": "rm -rf /", "acao": "operacao", "operacao": "hostname"})
        argvs = [call.args[0] for call in ex.call_args_list]
        self.assertIn(["hostnamectl", "--static"], argvs)
        self.assertFalse(any("rm" in a for a in argvs))

    def test_operacao_fora_da_lista_e_recusada(self):
        c = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.ssh_ops.executar", return_value=(0, "ok")) as ex, \
             mock.patch("painel.views.privop.chamar", return_value={"ok": False, "msg": "x"}):
            c.post(reverse("terminal_ssh"), {"acao": "operacao", "operacao": "rm -rf /"})
        executados = [call.args[0] for call in ex.call_args_list]
        self.assertEqual(executados, [["hostnamectl", "--static"]])   # só a leitura do hostname do cabeçalho

    def test_ip_addr_nao_e_mais_bloqueado_por_substring(self):
        self.assertEqual(ssh_ops.OPERACOES["rede"][1], ["ip", "-br", "addr"])

    def test_leitor_nao_executa_operacao(self):
        c = cliente_logado("lia", "LEITOR")
        with mock.patch("painel.ssh_ops.executar", return_value=(0, "ok")) as ex:
            c.post(reverse("terminal_ssh"), {"acao": "operacao", "operacao": "hostname"})
        self.assertEqual([call.args[0] for call in ex.call_args_list], [["hostnamectl", "--static"]])
        self.assertTrue(eventos(usuario="lia", acao__contains="bloqueada").exists())

    def test_ssh_recusa_mudanca_de_identidade_do_servidor(self):
        base = ssh_ops._base()
        self.assertIn("StrictHostKeyChecking=accept-new", base)
        self.assertIn("BatchMode=yes", base)
        self.assertTrue(any(a.startswith("UserKnownHostsFile=") for a in base))
        with mock.patch("painel.ssh_ops.executar", return_value=(255, "Host key verification failed.")):
            self.assertIn("identidade", ssh_ops.testar_conexao()["detalhe"])

    def test_validar_hostname(self):
        for ok in ["srv-01", "DEBIAN", "a", "a1"]:
            self.assertTrue(ssh_ops.validar_hostname(ok), ok)
        for ruim in ["", "-a", "a-", "a b", "a;b", "a$(id)", "a" * 64, "a_b", "a.b", "\nx"]:
            self.assertFalse(ssh_ops.validar_hostname(ruim), repr(ruim))

    def test_maxauthtries_valida_antes_de_chamar_o_helper(self):
        for ruim in ["0", "11", "abc", "", "-1", "5; rm"]:
            with mock.patch("painel.ssh_ops.privop.chamar") as ch:
                ok, _ = ssh_ops.aplicar_maxauthtries(ruim)
            self.assertFalse(ok, ruim)
            ch.assert_not_called()

    def test_maxauthtries_confirma_nova_conexao(self):
        respostas = iter([{"ok": True, "maxauthtries": 6}, {"ok": True, "msg": "aplicado"}])
        with mock.patch("painel.ssh_ops.privop.chamar", side_effect=lambda *a, **k: next(respostas)), \
             mock.patch("painel.ssh_ops.testar_conexao", return_value={"ok": True, "latencia_ms": 12, "detalhe": "x"}):
            ok, msg = ssh_ops.aplicar_maxauthtries("3")
        self.assertTrue(ok)
        self.assertIn("confirmada", msg)

    def test_maxauthtries_desfaz_se_a_nova_conexao_falhar(self):
        chamadas = []

        def helper(*args, **kw):
            chamadas.append(args)
            return {"ok": True, "maxauthtries": 6, "msg": "ok"}
        with mock.patch("painel.ssh_ops.privop.chamar", side_effect=helper), \
             mock.patch("painel.ssh_ops.testar_conexao", return_value={"ok": False, "latencia_ms": 5000, "detalhe": "timeout"}):
            ok, msg = ssh_ops.aplicar_maxauthtries("2")
        self.assertFalse(ok)
        self.assertIn(("ssh-config", "restaurar"), chamadas)
        self.assertIn("restaurada", msg)

    def test_somente_admin_altera_a_configuracao_do_openssh(self):
        op = cliente_logado("bia", "OPERADOR")
        with mock.patch("painel.views.ssh_ops.aplicar_maxauthtries") as ap:
            op.post(reverse("ssh_config"), {"acao": "aplicar", "valor": "3"})
        ap.assert_not_called()

    def test_hostname_invalido_nao_chega_ao_ssh(self):
        adm = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.views.ssh_ops.alterar_hostname") as alt:
            adm.post(reverse("gerir_hostname_ssh"), {"acao": "alterar", "novo_nome": "x; reboot"})
        alt.assert_not_called()


class BackupTests(BaseTest):

    def test_destino_validado(self):
        v = backup_engine.validar_destino
        self.assertTrue(v("vboxuser", "192.168.100.20", "/home/vboxuser/backups_n2")[0])
        self.assertTrue(v("vboxuser", "cliente.empresa.test", "/srv/bkp")[0])
        for u, h, d in [("a b", "h", "/x"), ("u", "h; id", "/x"), ("u", "h", "x"), ("u", "h", "/x/../y"), ("u", "h", "/x;rm -rf /"),
                        ("u", "-oProxyCommand=id", "/x"), ("", "h", "/x"), ("u", "h", "/x y")]:
            self.assertFalse(v(u, h, d)[0], (u, h, d))

    def test_somente_admin_altera_destino_e_valores_invalidos_sao_recusados(self):
        op = cliente_logado("bia", "OPERADOR")
        r = op.post(reverse("backup"), {"acao": "config_destino", "remote_user": "x", "remote_host": "y", "remote_dir": "/z"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(eventos(usuario="bia", resultado="negado").exists())
        adm = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.backup_engine.salvar_backup") as salvar, \
             mock.patch("painel.backup_engine.carregar_backup", return_value=json.loads(json.dumps(backup_engine.PADRAO))):
            adm.post(reverse("backup"), {"acao": "config_destino", "remote_user": "x", "remote_host": "h; id", "remote_dir": "/z"})
        salvar.assert_not_called()

    def test_somente_admin_restaura(self):
        op = cliente_logado("bia", "OPERADOR")
        with mock.patch("painel.backup_engine.restaurar_backup_1clique") as rest, \
             mock.patch("painel.backup_engine.carregar_backup", return_value=json.loads(json.dumps(backup_engine.PADRAO))), \
             mock.patch("painel.backup_engine.testar_destino", return_value=(True, "OK")):
            op.post(reverse("backup"), {"acao": "restaurar", "arquivo": "backup_n2_20261214_142650.tar.gz"})
        rest.assert_not_called()
        self.assertTrue(eventos(usuario="bia", acao__contains="Restauração de backup negada").exists())

    def test_nome_de_arquivo_e_validado(self):
        for ruim in ["../x.tar.gz", "backup_n2_1.tar.gz", "backup_n2_20261214_142650.tar.gz; id", "x", "", None]:
            self.assertFalse(backup_engine.verificar_integridade_remota(ruim)[0])
            self.assertFalse(backup_engine.restaurar_backup_1clique(ruim)[0])
            self.assertFalse(backup_engine.remover_backup_remoto(ruim)[0])

    def test_comandos_remotos_chegam_entre_aspas(self):
        est = json.loads(json.dumps(backup_engine.PADRAO))
        est["remote_dir"] = "/home/vboxuser/backups n2"      # espaço: recusado pela validação
        with mock.patch("painel.backup_engine.carregar_backup", return_value=est), mock.patch("painel.backup_engine.subprocess.run") as run:
            ok, _ = backup_engine.verificar_integridade_remota("backup_n2_20261214_142650.tar.gz")
        self.assertFalse(ok)
        run.assert_not_called()

    def test_retencao_remove_os_excedentes_no_destino_e_no_registro(self):
        est = json.loads(json.dumps(backup_engine.PADRAO))
        est["retencao"] = 2
        est["backups"] = [{"arquivo": f"backup_n2_2026121{i}_100000.tar.gz"} for i in range(5)]
        ok = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch("painel.backup_engine.subprocess.run", return_value=ok) as run:
            removidos = backup_engine.aplicar_retencao(est)
        self.assertEqual(len(removidos), 3)
        self.assertEqual([b["arquivo"] for b in est["backups"]], ["backup_n2_20261210_100000.tar.gz", "backup_n2_20261211_100000.tar.gz"])
        self.assertEqual(run.call_count, 3)

    def test_politica_de_retencao_limites(self):
        for ruim in ["0", "61", "x", ""]:
            self.assertFalse(backup_engine.atualizar_politica(ruim)[0])

    def test_linha_de_cron_e_bloco_gerenciado(self):
        self.assertIsNone(backup_engine.linha_cron("desligado", "02:00"))
        self.assertTrue(backup_engine.linha_cron("diario", "03:30").startswith("30 3 * * * cd "))
        self.assertTrue(backup_engine.linha_cron("semanal", "23:05").startswith("5 23 * * 0 "))
        self.assertTrue(backup_engine.linha_cron("horario", "00:15").startswith("15 * * * * "))
        for ruim in ["25:00", "7:5", "ab:cd", "03:60", "03:30; id"]:
            with self.assertRaises(ValueError):
                backup_engine.linha_cron("diario", ruim)
        antes = "MAILTO=x\n0 5 * * * /outro/job\n"
        com = backup_engine.montar_crontab(antes, backup_engine.linha_cron("diario", "02:00"))
        self.assertIn("/outro/job", com)
        self.assertEqual(com.count(backup_engine.MARCA_INICIO), 1)
        de_novo = backup_engine.montar_crontab(com, backup_engine.linha_cron("semanal", "04:00"))
        self.assertEqual(de_novo.count(backup_engine.MARCA_INICIO), 1)
        self.assertNotIn("2 * * *", de_novo.split(backup_engine.MARCA_INICIO)[1])
        sem = backup_engine.montar_crontab(de_novo, None)
        self.assertEqual(sem.strip(), antes.strip())

    def test_proxima_execucao(self):
        from datetime import datetime
        agora = datetime(2026, 12, 16, 10, 0)   # quarta-feira
        self.assertEqual(backup_engine.proxima_execucao("diario", "02:00", agora), datetime(2026, 12, 17, 2, 0))
        self.assertEqual(backup_engine.proxima_execucao("diario", "23:00", agora), datetime(2026, 12, 16, 23, 0))
        self.assertEqual(backup_engine.proxima_execucao("semanal", "02:00", agora), datetime(2026, 12, 20, 2, 0))
        self.assertEqual(backup_engine.proxima_execucao("horario", "30", agora) if False else backup_engine.proxima_execucao("horario", "00:30", agora), datetime(2026, 12, 16, 10, 30))
        self.assertIsNone(backup_engine.proxima_execucao("desligado", "02:00", agora))

    def test_backup_ponta_a_ponta_com_medidas(self):
        with tempfile.TemporaryDirectory() as tmp:
            est = json.loads(json.dumps(backup_engine.PADRAO))

            def helper(*args, **kw):
                if args[0] == "backup-criar":
                    Path(tmp, args[1]).write_bytes(b"conteudo" * 100)
                return {"ok": True, "msg": "ok"}
            ok = mock.Mock(returncode=0, stdout="", stderr="")
            with mock.patch.object(backup_engine, "TMP_DIR", tmp), \
                 mock.patch.object(backup_engine, "CFG_FILE", os.path.join(tmp, "estado.json")), \
                 mock.patch("painel.backup_engine.privop.chamar", side_effect=helper), \
                 mock.patch("painel.backup_engine.subprocess.run", return_value=ok):
                backup_engine.salvar_backup(est)
                sucesso, msg = backup_engine.executar_backup(origem="agendado")
                novo = backup_engine.carregar_backup()
            self.assertTrue(sucesso, msg)
            b = novo["backups"][0]
            self.assertEqual(b["origem"], "agendado")
            self.assertEqual(b["tamanho_bytes"], 800)
            self.assertIn("duracao_s", b)
            self.assertEqual(len(b["sha256"]), 64)
            self.assertEqual(os.listdir(tmp), ["estado.json"])      # temporários apagados


class LabTests(BaseTest):

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = os.path.join(self.tmp.name, "lab_state.json")
        patch = mock.patch("painel.lab_engine.CFG_FILE", self.cfg)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_token_nao_aparece_no_html(self):
        from painel import lab_engine
        est = lab_engine.carregar_lab()
        est["token"] = "TOKEN-SECRETO-DO-ARQUIVO"
        lab_engine.salvar_lab(est)
        adm = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": True, "vms": []}):
            corpo = adm.get(reverse("lab")).content.decode()
        self.assertNotIn("TOKEN-SECRETO-DO-ARQUIVO", corpo)
        self.assertEqual(oct(os.stat(self.cfg).st_mode & 0o777), "0o600")

    def test_cota_e_duplicidade(self):
        from painel import lab_engine
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": True, "msg": "criada"}) as ag:
            self.assertTrue(lab_engine.criar_vm_lab("ana", "aluno01", "LEVE")[0])
            self.assertFalse(lab_engine.criar_vm_lab("ana", "aluno01", "LEVE")[0])      # repetição não duplica
            self.assertTrue(lab_engine.criar_vm_lab("ana", "aluno02", "LEVE")[0])
            ok, msg = lab_engine.criar_vm_lab("ana", "aluno03", "LEVE")
            self.assertFalse(ok)
            self.assertIn("Cota por utilizador", msg)
            clonagens = [c for c in ag.call_args_list if c.args[1].get("acao") == "clonar"]
            self.assertEqual(len(clonagens), 2)         # a repetição e a solicitação acima da cota não clonam

    def test_reserva_e_feita_antes_do_agente_e_desfeita_na_falha(self):
        from painel import lab_engine
        visto = {}

        def agente(est, payload):
            visto["durante"] = [a["nome"] for a in lab_engine.carregar_lab()["alocacoes"]]
            return {"ok": False, "msg": "VBoxManage falhou"}
        with mock.patch("painel.lab_engine.chamar_agente", side_effect=agente):
            ok, _ = lab_engine.criar_vm_lab("ana", "aluno09", "LEVE")
        self.assertFalse(ok)
        self.assertEqual(visto["durante"], ["lab-aluno09"])          # a capacidade já estava reservada
        self.assertEqual(lab_engine.carregar_lab()["alocacoes"], [])  # e foi liberada

    def test_outro_usuario_nao_age_na_instancia_do_dono(self):
        from painel import lab_engine
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": True, "msg": "x"}):
            lab_engine.criar_vm_lab("bia", "aluno01", "LEVE")
        outro = cliente_logado("caio", "OPERADOR")
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": True, "msg": "x", "vms": []}) as ag:
            outro.post(reverse("lab"), {"acao": "destruir", "nome_vm": "lab-aluno01"})
        self.assertFalse(any(c.args[1].get("acao") == "destruir" for c in ag.call_args_list))
        self.assertTrue(eventos(usuario="caio", acao__contains="negado").exists())
        self.assertEqual(len(lab_engine.carregar_lab()["alocacoes"]), 1)
        dono = cliente_logado("bia", "OPERADOR")
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": True, "msg": "destruída", "vms": []}) as ag:
            dono.post(reverse("lab"), {"acao": "destruir", "nome_vm": "lab-aluno01"})
        self.assertTrue(any(c.args[1].get("acao") == "destruir" for c in ag.call_args_list))
        self.assertEqual(lab_engine.carregar_lab()["alocacoes"], [])

    def test_vm_nao_registrada_nao_chega_ao_agente(self):
        adm = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": True, "vms": []}) as ag:
            adm.post(reverse("lab"), {"acao": "destruir", "nome_vm": "BASE-LINUX-v1"})
        self.assertFalse(any(c.args[1].get("acao") == "destruir" for c in ag.call_args_list))

    def test_url_do_agente_so_aceita_destino_do_laboratorio(self):
        from painel import lab_engine
        adm = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": True, "vms": []}):
            adm.post(reverse("lab"), {"acao": "config_agente", "agent_url": "http://evil.example.com:9090", "base_vm": "BASE"})
        self.assertEqual(lab_engine.carregar_lab()["agent_url"], "http://10.0.2.2:9090")
        adm.post(reverse("lab"), {"acao": "config_agente", "agent_url": "http://10.0.2.2:9091", "base_vm": "BASE"})
        self.assertEqual(lab_engine.carregar_lab()["agent_url"], "http://10.0.2.2:9091")


    # ------------------------------------------------------------------ admissão por recursos
    def hw(self, chave):
        from painel import lab_engine
        return lab_engine.PERFIS_HW[chave]

    def test_admissao_recusa_por_memoria_e_vcpu_reservadas(self):
        from painel import lab_engine
        est = lab_engine.carregar_lab()
        est["limites"] = {"ram_mb": 2048, "vcpus": 2, "ram_mb_usuario": 4096, "vcpus_usuario": 4, "vms_usuario": 4}
        est["alocacoes"] = [{"nome": "lab-um", "owner": "bia", "perfil": "x", "cpus": 1, "ram": 1024, "vrde_port": 3391,
                             "estado": "disponivel", "reserva_ativa": True}]
        ok, msg = lab_engine.avaliar_admissao(est, "caio", self.hw("PADRAO"))
        self.assertFalse(ok)
        self.assertIn("Sem memoria reservavel: 1024 MB reservados de 2048 MB", msg)
        self.assertTrue(lab_engine.avaliar_admissao(est, "caio", self.hw("LEVE"))[0])
        est["limites"]["ram_mb"] = 8192
        ok, msg = lab_engine.avaliar_admissao(est, "caio", self.hw("PADRAO"))
        self.assertFalse(ok)
        self.assertIn("Sem vCPUs reservaveis", msg)

    def test_instancia_desligada_nao_ocupa_reserva_mas_ocupa_vaga(self):
        from painel import lab_engine
        est = lab_engine.carregar_lab()
        est["alocacoes"] = [{"nome": "lab-um", "owner": "bia", "perfil": "x", "cpus": 2, "ram": 2048, "vrde_port": 3391,
                             "estado": "disponivel", "reserva_ativa": False}]
        self.assertEqual(lab_engine.reservado(est), (0, 0))            # desligada: CPU e memória liberadas
        self.assertEqual(len(est["alocacoes"]), 1)                    # o disco, e a cota por contagem, continuam
        est["limites"] = {"vms_total": 1}
        ok, msg = lab_engine.avaliar_admissao(est, "caio", self.hw("LEVE"))
        self.assertFalse(ok)
        self.assertIn("Cota global", msg)

    def test_cota_por_usuario_inclui_memoria_e_vcpu(self):
        from painel import lab_engine
        est = lab_engine.carregar_lab()
        est["alocacoes"] = [{"nome": "lab-um", "owner": "bia", "perfil": "x", "cpus": 2, "ram": 2048, "vrde_port": 3391,
                             "estado": "disponivel", "reserva_ativa": True}]
        ok, msg = lab_engine.avaliar_admissao(est, "bia", self.hw("LEVE"))
        self.assertFalse(ok)
        self.assertIn("Cota por utilizador de memoria", msg)
        self.assertTrue(lab_engine.avaliar_admissao(est, "caio", self.hw("LEVE"))[0])      # outro usuário ainda cabe

    def test_admissao_usa_a_ram_livre_medida_no_anfitriao(self):
        from painel import lab_engine
        est = lab_engine.carregar_lab()
        justo = {"ram_total_gb": 15.4, "ram_used_gb": 13.9}            # 1,5 GB livres
        ok, msg = lab_engine.avaliar_admissao(est, "ana", self.hw("LEVE"), metricas=justo)
        self.assertFalse(ok)
        self.assertIn("margem de 1024 MB", msg)
        folgado = {"ram_total_gb": 15.4, "ram_used_gb": 10.5}          # 4,9 GB livres
        self.assertTrue(lab_engine.avaliar_admissao(est, "ana", self.hw("PADRAO"), metricas=folgado)[0])
        self.assertTrue(lab_engine.avaliar_admissao(est, "ana", self.hw("PADRAO"), metricas=None)[0])  # sem medição: vale a reserva

    def test_limites_do_arquivo_substituem_o_padrao_so_com_valores_validos(self):
        from painel import lab_engine
        est = {"limites": {"ram_mb": 1024, "vcpus": "muitos", "desconhecido": 5, "vms_total": -1}}
        lim = lab_engine.limites(est)
        self.assertEqual(lim["ram_mb"], 1024)
        self.assertEqual(lim["vcpus"], lab_engine.LIMITES_PADRAO["vcpus"])
        self.assertEqual(lim["vms_total"], lab_engine.LIMITES_PADRAO["vms_total"])
        self.assertNotIn("desconhecido", lim)

    def test_duas_solicitacoes_simultaneas_nao_passam_do_limite(self):
        import threading
        from painel import lab_engine
        est = lab_engine.carregar_lab()
        est["limites"] = {"ram_mb": 2048, "vcpus": 4, "vms_usuario": 4, "ram_mb_usuario": 4096, "vcpus_usuario": 4}
        lab_engine.salvar_lab(est)
        resultados = []

        def pedir(i):
            resultados.append(lab_engine.solicitar_vm("ana", "aluno%02d" % i, "PADRAO")[0])
        ts = [threading.Thread(target=pedir, args=(i,)) for i in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(resultados.count(True), 1)                    # 2048 MB cabem uma instância Padrão, não mais
        self.assertEqual(len(lab_engine.carregar_lab()["alocacoes"]), 1)

    # ------------------------------------------------------------------ estados da tarefa
    def test_criacao_passa_pelos_estados_e_registra_a_tarefa(self):
        from painel import lab_engine
        vistos = []

        def agente(est, payload):
            a = lab_engine.achar_alocacao(lab_engine.carregar_lab(), "lab-aluno10")
            vistos.append((payload["acao"], a["estado"] if a else None))
            return {"ok": True, "msg": "ok"}
        with mock.patch("painel.lab_engine.chamar_agente", side_effect=agente):
            ok, msg = lab_engine.criar_vm_lab("ana", "aluno10", "LEVE")
        self.assertTrue(ok, msg)
        self.assertEqual([v for v in vistos if v[0] in {"clonar", "identidade"}], [("clonar", "clonando"), ("identidade", "personalizando")])
        est = lab_engine.carregar_lab()
        self.assertEqual(lab_engine.achar_alocacao(est, "lab-aluno10")["estado"], "disponivel")
        t = est["tarefas"][-1]
        self.assertEqual((t["vm"], t["estado"], t["owner"]), ("lab-aluno10", "disponivel", "ana"))
        self.assertTrue(t["fim"])

    def test_falha_da_clonagem_libera_a_reserva_e_a_tarefa_fica_como_falhou(self):
        from painel import lab_engine

        def agente(est, payload):
            return {"ok": False, "msg": "VBoxManage falhou"} if payload["acao"] == "clonar" else {"ok": True}
        with mock.patch("painel.lab_engine.chamar_agente", side_effect=agente):
            ok, _ = lab_engine.criar_vm_lab("ana", "aluno11", "LEVE")
        est = lab_engine.carregar_lab()
        self.assertFalse(ok)
        self.assertEqual(est["alocacoes"], [])
        self.assertEqual((est["tarefas"][-1]["estado"], est["tarefas"][-1]["msg"]), ("falhou", "VBoxManage falhou"))

    def test_identidade_nao_gravada_nao_derruba_a_criacao(self):
        from painel import lab_engine

        def agente(est, payload):
            return {"ok": False, "msg": "Acao desconhecida: identidade"} if payload["acao"] == "identidade" else {"ok": True, "msg": "ok"}
        with mock.patch("painel.lab_engine.chamar_agente", side_effect=agente):
            ok, msg = lab_engine.criar_vm_lab("ana", "aluno12", "LEVE")
        self.assertTrue(ok)
        self.assertIn("Identidade nao gravada", msg)
        a = lab_engine.achar_alocacao(lab_engine.carregar_lab(), "lab-aluno12")
        self.assertEqual((a["estado"], a["identidade_gravada"]), ("disponivel", False))

    def test_identidade_leva_hostname_instance_id_e_dono(self):
        from painel import lab_engine
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": True, "msg": "ok"}) as ag:
            lab_engine.criar_vm_lab("ana", "aluno13", "LEVE")
        ident = [c.args[1] for c in ag.call_args_list if c.args[1].get("acao") == "identidade"][0]
        a = lab_engine.achar_alocacao(lab_engine.carregar_lab(), "lab-aluno13")
        self.assertEqual((ident["nome"], ident["hostname"], ident["owner"]), ("lab-aluno13", "lab-aluno13", "ana"))
        self.assertEqual(ident["instance_id"], a["operacao"])

    def test_criacao_pela_tela_e_assincrona_e_a_tela_mostra_o_estado(self):
        from painel import lab_engine
        adm = cliente_logado("ana", "ADMIN")
        liberar = __import__("threading").Event()

        def agente(est, payload):
            if payload["acao"] == "clonar":
                liberar.wait(5)
            return {"ok": True, "msg": "ok", "vms": []}
        with mock.patch("painel.lab_engine.chamar_agente", side_effect=agente):
            r = adm.post(reverse("lab"), {"acao": "criar_vm", "slug": "aluno14", "perfil_hw": "LEVE", "ttl": "30"}, follow=True)
            corpo = r.content.decode()
            self.assertIn("Solicitacao aceita", corpo)                                  # a resposta não esperou a clonagem
            self.assertIn("Clonando", corpo)
            self.assertIn('http-equiv="refresh"', corpo)                                # a tela se atualiza enquanto há tarefa
            liberar.set()
            for _ in range(50):
                time.sleep(0.05)
                if lab_engine.achar_alocacao(lab_engine.carregar_lab(), "lab-aluno14")["estado"] == "disponivel":
                    break
            corpo = adm.get(reverse("lab")).content.decode()
        self.assertIn("Disponível", corpo)
        self.assertNotIn('http-equiv="refresh"', corpo)

    def test_instancia_em_andamento_nao_aceita_acoes(self):
        from painel import lab_engine
        est = lab_engine.carregar_lab()
        est["alocacoes"] = [{"nome": "lab-aluno15", "owner": "ana", "perfil": "x", "cpus": 1, "ram": 1024, "vrde_port": 3391,
                             "operacao": "op-1", "estado": "clonando", "reserva_ativa": True, "atualizada_em": lab_engine.agora()}]
        lab_engine.salvar_lab(est)
        adm = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": True, "vms": []}) as ag:
            adm.post(reverse("lab"), {"acao": "iniciar", "nome_vm": "lab-aluno15"})
            adm.post(reverse("lab"), {"acao": "destruir", "nome_vm": "lab-aluno15"})
        self.assertFalse(any(c.args[1].get("acao") in {"iniciar", "destruir"} for c in ag.call_args_list))
        self.assertTrue(eventos(usuario="ana", acao__contains="recusado").exists())

    # ------------------------------------------------------------------ ligar e desligar
    def instancia(self, **extra):
        from painel import lab_engine
        base = {"nome": "lab-aluno20", "owner": "ana", "perfil": "x", "cpus": 2, "ram": 2048, "vrde_port": 3391,
                "operacao": "op-20", "estado": "disponivel", "reserva_ativa": False, "atualizada_em": lab_engine.agora()}
        base.update(extra)
        est = lab_engine.carregar_lab()
        est["alocacoes"] = [base]
        lab_engine.salvar_lab(est)

    def test_ligar_passa_pela_admissao_e_desligar_libera_a_reserva(self):
        from painel import lab_engine
        self.instancia()
        adm = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": True, "msg": "VM iniciada.", "vms": []}):
            adm.post(reverse("lab"), {"acao": "iniciar", "nome_vm": "lab-aluno20"})
            self.assertTrue(lab_engine.achar_alocacao(lab_engine.carregar_lab(), "lab-aluno20")["reserva_ativa"])
            adm.post(reverse("lab"), {"acao": "desligar", "nome_vm": "lab-aluno20"})
        self.assertFalse(lab_engine.achar_alocacao(lab_engine.carregar_lab(), "lab-aluno20")["reserva_ativa"])

    def test_ligar_e_recusado_sem_capacidade_e_nao_chega_ao_agente(self):
        from painel import lab_engine
        self.instancia()
        est = lab_engine.carregar_lab()
        est["limites"] = {"ram_mb": 1024}
        lab_engine.salvar_lab(est)
        adm = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": True, "vms": []}) as ag:
            adm.post(reverse("lab"), {"acao": "iniciar", "nome_vm": "lab-aluno20"})
        self.assertFalse(any(c.args[1].get("acao") == "iniciar" for c in ag.call_args_list))
        self.assertFalse(lab_engine.achar_alocacao(lab_engine.carregar_lab(), "lab-aluno20")["reserva_ativa"])
        self.assertTrue(eventos(usuario="ana", acao__contains="capacidade").exists())

    def test_falha_ao_ligar_devolve_a_reserva(self):
        from painel import lab_engine
        self.instancia()
        adm = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": False, "msg": "sem VT-x", "vms": []}):
            adm.post(reverse("lab"), {"acao": "iniciar", "nome_vm": "lab-aluno20"})
        self.assertFalse(lab_engine.achar_alocacao(lab_engine.carregar_lab(), "lab-aluno20")["reserva_ativa"])

    def test_reserva_acompanha_o_estado_real_do_anfitriao(self):
        from painel import lab_engine
        self.instancia(reserva_ativa=False)
        lab_engine.sincronizar_com_host({"lab-aluno20": "running"})
        self.assertTrue(lab_engine.achar_alocacao(lab_engine.carregar_lab(), "lab-aluno20")["reserva_ativa"])
        lab_engine.sincronizar_com_host({"lab-aluno20": "poweroff"})
        self.assertFalse(lab_engine.achar_alocacao(lab_engine.carregar_lab(), "lab-aluno20")["reserva_ativa"])
        lab_engine.sincronizar_com_host({})                           # sem informação do host, nada muda
        self.assertFalse(lab_engine.achar_alocacao(lab_engine.carregar_lab(), "lab-aluno20")["reserva_ativa"])

    # ------------------------------------------------------------------ reconciliação
    def orfa(self, nome="lab-aluno30", idade_s=600, estado="clonando"):
        from painel import lab_engine
        from datetime import datetime, timedelta
        antiga = (datetime.now() - timedelta(seconds=idade_s)).strftime("%Y-%m-%d %H:%M:%S")
        est = lab_engine.carregar_lab()
        est["alocacoes"].append({"nome": nome, "owner": "ana", "perfil": "x", "cpus": 1, "ram": 1024, "vrde_port": 3392,
                                 "operacao": "op-" + nome, "estado": estado, "reserva_ativa": True, "atualizada_em": antiga})
        est["tarefas"].append({"id": "op-" + nome, "tipo": "criar", "vm": nome, "owner": "ana", "estado": estado,
                               "inicio": antiga, "fim": "", "msg": ""})
        lab_engine.salvar_lab(est)

    def test_reconciliacao_libera_a_reserva_se_a_vm_nao_existe_no_anfitriao(self):
        from painel import lab_engine
        self.orfa()
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": True, "vms": [{"nome": "DEBIAN-SERVIDOR"}]}):
            feitos = lab_engine.reconciliar()
        est = lab_engine.carregar_lab()
        self.assertEqual(feitos, ["lab-aluno30: reserva liberada"])
        self.assertEqual(est["alocacoes"], [])
        self.assertEqual(est["tarefas"][-1]["estado"], "falhou")

    def test_reconciliacao_reaplica_a_configuracao_se_a_vm_existe(self):
        from painel import lab_engine
        self.orfa()
        chamadas = []

        def agente(est, payload):
            chamadas.append(payload)
            return {"ok": True, "vms": [{"nome": "lab-aluno30"}]} if payload["acao"] == "listar" else {"ok": True, "msg": "configurada"}
        with mock.patch("painel.lab_engine.chamar_agente", side_effect=agente):
            feitos = lab_engine.reconciliar()
        cfg = [c for c in chamadas if c["acao"] == "configurar"][0]
        self.assertEqual((cfg["nome"], cfg["cpus"], cfg["ram"], cfg["vrde_port"]), ("lab-aluno30", 1, 1024, 3392))
        self.assertEqual(lab_engine.achar_alocacao(lab_engine.carregar_lab(), "lab-aluno30")["estado"], "disponivel")
        self.assertIn("disponivel apos reconciliacao", feitos[0])

    def test_reconciliacao_marca_incompleta_se_a_configuracao_falha(self):
        from painel import lab_engine
        self.orfa()

        def agente(est, payload):
            return {"ok": True, "vms": [{"nome": "lab-aluno30"}]} if payload["acao"] == "listar" else {"ok": False, "msg": "modifyvm falhou"}
        with mock.patch("painel.lab_engine.chamar_agente", side_effect=agente):
            lab_engine.reconciliar()
        a = lab_engine.achar_alocacao(lab_engine.carregar_lab(), "lab-aluno30")
        self.assertEqual(a["estado"], "incompleta")                  # a instância fica à vista para o dono destruir

    def test_reconciliacao_espera_a_graca_e_nao_toca_tarefa_em_execucao_neste_processo(self):
        from painel import lab_engine
        self.orfa("lab-recente", idade_s=30)
        self.orfa("lab-viva", idade_s=900)
        lab_engine._ATIVAS.add("op-lab-viva")
        self.addCleanup(lab_engine._ATIVAS.discard, "op-lab-viva")
        with mock.patch("painel.lab_engine.chamar_agente") as ag:
            self.assertEqual(lab_engine.reconciliar(), [])
        ag.assert_not_called()                                        # nada pendente de verdade: nem consulta o agente
        self.assertEqual(len(lab_engine.carregar_lab()["alocacoes"]), 2)

    def test_reconciliacao_sem_agente_nao_decide_nada(self):
        from painel import lab_engine
        self.orfa()
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": False, "msg": "sem agente"}):
            self.assertEqual(lab_engine.reconciliar(), [])
        self.assertEqual(lab_engine.achar_alocacao(lab_engine.carregar_lab(), "lab-aluno30")["estado"], "clonando")

    def test_abrir_a_tela_reconcilia(self):
        from painel import lab_engine
        self.orfa()
        adm = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": True, "vms": []}):
            corpo = adm.get(reverse("lab")).content.decode()
        self.assertEqual(lab_engine.carregar_lab()["alocacoes"], [])
        self.assertIn("Reconciliada", corpo)

    def test_estado_antigo_sem_campos_novos_e_normalizado(self):
        from painel import lab_engine
        antigo = {"agent_url": "http://10.0.2.2:9090", "token": "", "base_vm": "BASE-LINUX-v1",
                  "alocacoes": [{"nome": "lab-teste02", "owner": "admin", "perfil": "Leve (1 vCPU / 1024 MB)",
                                 "vrde_port": 3391, "expira_em": "2026-12-15 11:54"}]}
        with open(self.cfg, "w", encoding="utf-8") as f:
            json.dump(antigo, f)
        a = lab_engine.carregar_lab()["alocacoes"][0]
        self.assertEqual((a["estado"], a["cpus"], a["ram"], a["reserva_ativa"]), ("disponivel", 1, 1024, True))

    # ------------------------------------------------------------------ indicadores e acesso
    def test_tela_separa_atribuido_de_medido_e_mostra_a_capacidade(self):
        self.instancia(reserva_ativa=True)
        adm = cliente_logado("ana", "ADMIN")

        def agente(est, payload):
            if payload["acao"] == "consumo":
                return {"ok": True, "consumo": {"lab-aluno20": {"cpu_pct": 5.0, "ram_mb": 512}}}
            return {"ok": True, "vms": [{"nome": "lab-aluno20", "estado": "running"}],
                    "host_metrics": {"ram_total_gb": 15.4, "ram_used_gb": 10.0, "ram_pct": 65.0, "cpu_pct": 12.0}}
        with mock.patch("painel.lab_engine.chamar_agente", side_effect=agente):
            corpo = adm.get(reverse("lab")).content.decode()
        self.assertIn("5,0% CPU", corpo)                            # localização pt-br: vírgula decimal
        self.assertIn("512 MB", corpo)
        self.assertIn("2048 de 3072 MB", corpo)                      # reservado (atribuído) contra o limite
        self.assertIn("10,0 de 15,4 GB", corpo)                      # RAM do anfitrião (medida)

    def test_tela_mostra_cpu_zero_e_cpu_ainda_sem_leitura(self):
        # 0,0 % é uma medição válida (VM ociosa) e não pode aparecer como traço; sem leitura anterior vem nulo
        self.instancia(reserva_ativa=True)
        adm = cliente_logado("ana", "ADMIN")

        def agente_com(consumo):
            def agente(est, payload):
                if payload["acao"] == "consumo":
                    return {"ok": True, "consumo": {"lab-aluno20": consumo}}
                return {"ok": True, "vms": [{"nome": "lab-aluno20", "estado": "running"}], "host_metrics": None}
            return agente
        with mock.patch("painel.lab_engine.chamar_agente", side_effect=agente_com({"cpu_pct": 0.0, "ram_mb": 640})):
            corpo = adm.get(reverse("lab")).content.decode()
        self.assertIn("0,0% CPU · 640 MB", corpo)
        with mock.patch("painel.lab_engine.chamar_agente", side_effect=agente_com({"cpu_pct": None, "ram_mb": 640})):
            corpo = adm.get(reverse("lab")).content.decode()
        self.assertIn("—% CPU · 640 MB", corpo)

    def test_instrucoes_de_acesso_pelo_ubuntu_usam_tunel_ssh_pelo_debian(self):
        from painel import lab_engine
        est = lab_engine.carregar_lab()
        i = lab_engine.instrucoes_acesso(est, {"vrde_port": 3392})
        self.assertEqual(i["do_host"], "mstsc /v:localhost:3392")
        self.assertRegex(i["tunel"], r"^ssh -N -L 3392:10\.0\.2\.2:3392 \S+@192\.168\.100\.10$")
        self.assertEqual(i["cliente"], "xfreerdp /v:localhost:3392 /cert:ignore")
        adm = cliente_logado("ana", "ADMIN")
        self.instancia()
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": True, "vms": []}):
            corpo = adm.get(reverse("lab")).content.decode()
        self.assertIn("ssh -N -L 3391:10.0.2.2:3391", corpo)

    def test_consumo_so_e_pedido_para_instancias_ligadas(self):
        from painel import lab_engine
        with mock.patch("painel.lab_engine.chamar_agente") as ag:
            self.assertEqual(lab_engine.consumo_instancias({"agent_url": "http://10.0.2.2:9090"}, []), {})
        ag.assert_not_called()
        with mock.patch("painel.lab_engine.chamar_agente", return_value={"ok": False, "msg": "x"}):
            self.assertEqual(lab_engine.consumo_instancias({"agent_url": "http://10.0.2.2:9090"}, ["lab-a"]), {})


class ArquivosEEmailTests(BaseTest):

    def test_upload_com_nome_ou_tipo_nao_permitido_nao_chega_ao_ftp(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        c = cliente_logado("bia", "OPERADOR")
        with tempfile.TemporaryDirectory() as tmp, mock.patch("painel.views.ftplib.FTP") as ftp:
            for nome in ["shell.php", "x.sh", "a;b.pdf", ".htaccess", "semextensao", "a b?.txt", "x.php.txt.exe"]:
                c.post(reverse("arquivos"), {"acao": "upload", "arquivo": SimpleUploadedFile(nome, b"x")})
        ftp.assert_not_called()

    def test_travessia_de_diretorio_no_nome_e_reduzida_ao_nome_simples(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        c = cliente_logado("bia", "OPERADOR")
        with mock.patch("painel.views.ftplib.FTP") as ftp, mock.patch("painel.views.subprocess.run", return_value=mock.Mock(returncode=0, stdout="x  y", stderr="")), \
             mock.patch("painel.views.os.makedirs"):
            c.post(reverse("arquivos"), {"acao": "upload", "arquivo": SimpleUploadedFile("../../etc/passwd.txt", b"x")})
        comandos = [call.args[0] for call in ftp.return_value.__enter__.return_value.storbinary.call_args_list]
        self.assertEqual(comandos, ["STOR passwd.txt"])

    def test_leitor_nao_envia_nem_exclui(self):
        c = cliente_logado("lia", "LEITOR")
        from django.core.files.uploadedfile import SimpleUploadedFile
        with mock.patch("painel.views.ftplib.FTP") as ftp:
            c.post(reverse("arquivos"), {"acao": "upload", "arquivo": SimpleUploadedFile("a.txt", b"x")})
            c.post(reverse("arquivos"), {"acao": "excluir", "nome_arquivo": "a.txt"})
        ftp.assert_not_called()
        self.assertEqual(eventos(usuario="lia", resultado="negado").count(), 2)

    def test_email_recusa_destinatario_com_quebra_de_linha(self):
        c = cliente_logado("bia", "OPERADOR")
        with mock.patch("painel.views.imaplib.IMAP4") as imap, mock.patch("painel.views.smtplib.SMTP") as smtp:
            imap.return_value.list.return_value = ("OK", [])
            imap.return_value.select.return_value = ("OK", [b"0"])
            imap.return_value.search.return_value = ("OK", [b""])
            c.post(reverse("email"), {"destinatario": "suporte@empresa.test\nBcc: x@y.z", "assunto": "oi", "mensagem": "texto"})
        smtp.assert_not_called()

    def test_email_enviado_leva_data_e_message_id(self):
        c = cliente_logado("bia", "OPERADOR")
        with mock.patch("painel.views.imaplib.IMAP4") as imap, mock.patch("painel.views.smtplib.SMTP") as smtp:
            imap.return_value.list.return_value = ("OK", [b'(\\HasNoChildren) "." "Sent"'])
            imap.return_value.select.return_value = ("OK", [b"0"])
            imap.return_value.search.return_value = ("OK", [b""])
            c.post(reverse("email"), {"destinatario": "suporte@empresa.test", "assunto": "Teste\r\nBcc: x@y.z", "mensagem": "texto"})
        msg = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertTrue(msg["Date"])
        self.assertIn("@empresa.test", msg["Message-ID"])
        self.assertNotIn("\n", msg["Subject"])
        self.assertIsNone(msg["Bcc"])

    def test_auditoria_do_email_nao_guarda_o_corpo(self):
        c = cliente_logado("bia", "OPERADOR")
        with mock.patch("painel.views.imaplib.IMAP4") as imap, mock.patch("painel.views.smtplib.SMTP"):
            imap.return_value.list.return_value = ("OK", [b'(\\HasNoChildren) "." "Sent"'])
            imap.return_value.select.return_value = ("OK", [b"0"])
            imap.return_value.search.return_value = ("OK", [b""])
            c.post(reverse("email"), {"destinatario": "suporte@empresa.test", "assunto": "A", "mensagem": "CORPO-CONFIDENCIAL-123"})
        for e in eventos(usuario="bia"):
            self.assertNotIn("CORPO-CONFIDENCIAL-123", e.acao + e.detalhe)


class ContasETelasTests(BaseTest):

    def test_criar_usuario_exige_senha_de_8_e_usa_o_helper(self):
        adm = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.views.privop.chamar", return_value={"ok": True, "msg": "ok"}) as ch:
            adm.post(reverse("gerir_perfis"), {"acao": "criar", "username": "novo1", "password": "curta", "funcao": "LEITOR"})
            self.assertFalse(User.objects.filter(username="novo1").exists())
            ch.assert_not_called()
            adm.post(reverse("gerir_perfis"), {"acao": "criar", "username": "novo1", "password": "uma-senha-longa", "funcao": "LEITOR"})
        self.assertTrue(User.objects.filter(username="novo1").exists())
        args, kw = ch.call_args
        self.assertEqual(args[:2], ("conta-provisionar", "novo1"))
        self.assertEqual(kw["entrada"], "uma-senha-longa\n")       # a senha vai por stdin, não por argumento
        e = " ".join(x.acao + x.detalhe for x in eventos(usuario="ana"))
        self.assertNotIn("uma-senha-longa", e)

    def test_conta_protegida_nao_e_criada_nem_removida(self):
        adm = cliente_logado("ana", "ADMIN")
        with mock.patch("painel.views.privop.chamar") as ch:
            for nome in ["suporte", "administrador", "ftpuser", "root"]:
                adm.post(reverse("gerir_perfis"), {"acao": "criar", "username": nome, "password": "uma-senha-longa", "funcao": "LEITOR"})
        ch.assert_not_called()

    def test_todas_as_paginas_abrem_para_cada_perfil(self):
        rotas = ["dashboard", "servicos", "arquivos", "dns", "dhcp", "lab", "backup", "email", "terminal_ssh", "logs", "gerir_perfis", "auditoria"]
        neutro = {"ok": False, "msg": "teste", "vms": []}
        for funcao in ["ADMIN", "OPERADOR", "LEITOR"]:
            c = cliente_logado(f"u_{funcao.lower()}", funcao)
            with mock.patch("painel.views.subprocess.run", return_value=mock.Mock(returncode=0, stdout="active", stderr="")), \
                 mock.patch("painel.views.testar_http_apache", return_value={"status_code": 200, "status_texto": "200 OK", "latencia_ms": 1, "instante": "x", "sucesso": True}), \
                 mock.patch("painel.views.carregar_estado_dns", return_value={"serial": "1", "records": []}), \
                 mock.patch("painel.views.listar_snapshots_dns", return_value=[]), \
                 mock.patch("painel.views.carregar_estado_dhcp", return_value={"reservations": [], "subnet": {}}), \
                 mock.patch("painel.views.listar_concessoes_reais", return_value=[]), \
                 mock.patch("painel.views.listar_snapshots_dhcp", return_value=[]), \
                 mock.patch("painel.lab_engine.chamar_agente", return_value=neutro), \
                 mock.patch("painel.lab_engine.carregar_lab", return_value={"agent_url": "http://10.0.2.2:9090", "token": "t", "base_vm": "B", "alocacoes": []}), \
                 mock.patch("painel.backup_engine.testar_destino", return_value=(True, "OK")), \
                 mock.patch("painel.backup_engine.carregar_backup", return_value=json.loads(json.dumps(backup_engine.PADRAO))), \
                 mock.patch("painel.views.imaplib.IMAP4", side_effect=OSError("sem imap")), \
                 mock.patch("painel.ssh_ops.executar", return_value=(0, "DEBIAN-SERVIDOR")), \
                 mock.patch("painel.views.privop.chamar", return_value={"ok": True, "maxauthtries": 6, "arquivo": False, "versoes": []}):
                for rota in rotas:
                    r = c.get(reverse(rota), follow=False)
                    self.assertIn(r.status_code, (200, 302), f"{funcao} {rota} -> {r.status_code}")

    def test_arquivos_estaticos_sao_servidos_com_debug_desligado(self):
        c = cliente_logado("ana", "ADMIN")
        r = c.get("/static/painel/js/chart.js")
        self.assertEqual(r.status_code, 200)


class SegredosForaDoCodigoTests(TestCase):
    def test_sem_senhas_ou_chaves_no_codigo_fonte(self):
        raiz = Path(settings.BASE_DIR)
        proibidos = ["lara123", "token-lab-n2-2026", "django-insecure"]
        for arq in list(raiz.glob("painel/**/*.py")) + list(raiz.glob("console_admin/*.py")) + list(raiz.glob("painel/templates/**/*.html")):
            if arq.name == "tests.py":
                continue
            texto = arq.read_text(encoding="utf-8")
            for p in proibidos:
                self.assertNotIn(p, texto, f"{p!r} em {arq}")

    def test_nenhum_shell_true_no_codigo(self):
        raiz = Path(settings.BASE_DIR)
        for arq in raiz.glob("painel/**/*.py"):
            if arq.name == "tests.py":
                continue
            self.assertNotRegex(arq.read_text(encoding="utf-8"), r"shell\s*=\s*True", str(arq))

    def test_o_codigo_nao_usa_sudo_amplo(self):
        raiz = Path(settings.BASE_DIR)
        for arq in raiz.glob("painel/*.py"):
            if arq.name == "tests.py":
                continue
            texto = arq.read_text(encoding="utf-8")
            for amplo in ['"sudo", "tar"', '"sudo", "chown"', '"sudo", "chmod"', "'sudo', '/usr/sbin/useradd'", '"sudo", "journalctl"',
                          "/usr/bin/systemctl", "/usr/sbin/rndc", "/usr/bin/hostnamectl"]:
                if arq.name == "privop.py":
                    continue
                self.assertNotIn(amplo, texto, f"{amplo} em {arq}")

    def test_sudo_so_aparece_no_cliente_do_helper_e_no_comando_remoto_do_ssh(self):
        raiz = Path(settings.BASE_DIR)
        usam = [a.name for a in raiz.glob("painel/*.py") if a.name != "tests.py" and re.search(r"[\"']sudo[\"']", a.read_text(encoding="utf-8"))]
        self.assertEqual(sorted(usam), ["privop.py", "ssh_ops.py"])
