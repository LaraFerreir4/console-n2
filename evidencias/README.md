# Índice das evidências

Todas as capturas foram feitas em 15/12/2026, entre 10:44 e 11:10, com o console Django 6.1.3 em execução no `DEBIAN-SERVIDOR` (Debian 13) e o cliente `UBUNTU-CLIENTE` (Ubuntu 26.04) na rede interna `lab`. A versão do código é a inicial (v1), anterior ao redesenho da interface de 16/12 e às mudanças de 17/12 (DHCP com alteração de reserva, laboratório em segundo plano); por isso menus, ícones e a página de backup diferem do console atual. As capturas ficam como registro histórico. O navegador usado é o Firefox da própria VM, com zoom de 67%. Revisão feita antes da publicação: nenhuma captura mostra senha ou chave, e o token do agente aparece mascarado. A captura 26 foi recortada para mostrar só a janela do VirtualBox, sem a área de trabalho do Windows.

Ambiente: DEB = DEBIAN-SERVIDOR (192.168.100.10), UBU = UBUNTU-CLIENTE (192.168.100.20), usuário do console `admin` (Administrador), salvo indicação.

| Nº | Arquivo | Ambiente | Ação | Resultado |
|---|---|---|---|---|
| 01 | 01-dashboard.jpg | DEB, `/dashboard/` | abrir o painel | CPU 27,5%, RAM 1,7/3,8 GB, disco 7,1/13,9 GB, HTTP 200 em 2,52 ms |
| 02 | 02-servicos.jpg | DEB, `/servicos/` | abrir a página | cinco serviços monitorados, todos `active` |
| 03 | 03-arquivos.jpg | DEB, `/arquivos/` | abrir a página | quatro arquivos com tamanho e SHA-256 |
| 04 | 04-dns-registros.jpg | DEB, `/dns/` | abrir a página | oito registros, serial 2026121301 |
| 05 | 05-dns-formularios.jpg | DEB, `/dns/` | rolar a página | formulários de registro e de `dig`; snapshots (0) |
| 06 | 06-dns-dig.jpg | DEB, `/dns/` | consultar `site.empresa.test` tipo A | NOERROR, 192.168.100.10 |
| 07 | 07-dhcp-config.jpg | DEB, `/dhcp/` | abrir a página | pool .100 a .150, 3600 s, uma reserva; concessões (0) |
| 08 | 08-dhcp-snapshot.jpg | DEB, `/dhcp/` | rolar a página | um snapshot de configuração disponível |
| 09 | 09-lab-vazio.jpg | DEB, `/lab/` | abrir a página | agente conectado, nenhuma VM, token mascarado |
| 10 | 10-backup.jpg | DEB, `/backup/` | abrir a página | backup de 14/12, 7,9 KB, "Verificado (SHA-256 OK)" |
| 11 | 11-email.jpg | DEB, `/email/` | abrir a página | duas mensagens na entrada e duas na saída |
| 12 | 12-ssh-pagina.jpg | DEB, `/ssh/` | abrir a página | campo de comando e formulário de hostname |
| 13 | 13-ssh-comando-bloqueado.jpg | DEB, `/ssh/` | `uptime; hostname; ip -4 -br addr` | "Comando bloqueado por motivos de segurança" (falso positivo de `dd`) |
| 14 | 14-ssh-comando-ok.jpg | DEB, `/ssh/` | `uptime; hostname` | uptime e `DEBIAN-SERVIDOR` |
| 15 | 15-logs-syslog.jpg | DEB, `/logs/` | fonte syslog | Kea recebe `DHCPREQUEST` de 192.168.100.20 e aloca por 3600 s |
| 16 | 16-perfis.jpg | DEB, `/perfis/` | abrir a página | admin, aluno (Operador), leitor (Leitor) |
| 17 | 17-servicos-systemctl.jpg | DEB, `/ssh/` | `systemctl is-active` dos oito serviços | oito `active` |
| 18 | 18-dns-checagem.jpg | DEB, `/ssh/` | `named-checkconf`, consultas ao BIND | configuração OK; `site`, `cliente`, MX e PTR corretos |
| 19 | 19-cliente-ubuntu-rede.jpg | UBU | `ip`, `resolvectl`, `getent`, `ping` | 192.168.100.20/24, DNS 192.168.100.10, ping sem perda (média 0,797 ms) |
| 20 | 20-cliente-ubuntu-dns.jpg | UBU | `resolvectl query` de `cliente` e `correio` | respostas "via protocol DNS"; mostra a linha de `/etc/hosts` |
| 21 | 21-cliente-ubuntu-dhcp.jpg | UBU | `ip -4 a`, rota | endereço `dynamic`, validade 3385 s, rota `proto dhcp` |
| 22 | 22-lab-vm-clonada.jpg | DEB, `/lab/` | criar `lab-teste02`, perfil Leve, 60 min | "VM lab-teste02 clonada (1 vCPU, 1024 MB, RDP :3391)", estado `poweroff` |
| 23 | 23-perfis-teste-acesso.jpg | DEB, `/ssh/` | script do Django com login forçado | admin 200 em `/perfis/`; aluno e leitor redirecionados para `/dashboard/` |
| 24 | 24-dns-registro-criado.jpg | DEB, `/dns/` | criar `demo-n2` A 192.168.100.55 | "Registo 'demo-n2' (A) criado. Zonas aplicadas (Serial 2026121501)" |
| 25 | 25-dns-cliente-registro-novo-e-nxdomain.jpg | UBU | consultar `demo-n2` e `inexistente` | 192.168.100.55 e "not found" |
| 26 | 26-dns-confirmacao-restauracao.jpg | DEB, `/dns/` | restaurar snapshot | diálogo "Restaurar este snapshot? A zona atual será substituída." |
| 27 | 27-dns-snapshot-restaurado.jpg | DEB, `/dns/` | confirmar | "Snapshot ... restaurado! Zonas aplicadas (Serial 2026121502)", oito registros |
| 28 | 28-dns-nxdomain-apos-restauracao.jpg | DEB, `/ssh/` | `dig demo-n2.empresa.test` | `status: NXDOMAIN`, flag `aa` |
| 29 | 29-debian-inventario.jpg | DEB | inventário do sistema | Debian 13, kernel 6.12.105, 3 vCPU, 3921 MB, disco 14 GB |
| 30 | 30-debian-versoes.jpg | DEB | versões dos pacotes | BIND 9.20.30, Kea 2.6.3, Apache 2.4.68, Postfix 3.10.13, Dovecot 2.4.1, vsftpd 3.0.5 |
| 31 | 31-ubuntu-inventario.jpg | UBU | inventário do sistema | Ubuntu 26.04, kernel 7.0.0-34, 4 vCPU, 3398 MB |
| 32 | 32-bind-restricoes-e-portas.jpg | DEB | `named.conf.options`, `ss -tln` | BIND restrito à rede `lab`; portas em escuta |

Ficaram sem captura de tela nesta rodada: Ligar, Desligar, Snapshot e Destruir de um clone pela tela; desktop remoto aberto a partir do Ubuntu; upload FTP com verificação de hash; envio e leitura de e-mail novos; backup e restauração executados; auditoria; falha e recuperação do agente. Para a versão final há saídas de roteiros no Debian e no Ubuntu, não capturas, em `docs/documentacao-oficial/evidencias/testes/`.
