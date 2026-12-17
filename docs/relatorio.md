# Relatório de validação: console N2 e serviços de rede

> **Registro histórico.** Este relatório descreve a versão inicial do console, validada em 15/12/2026. Várias limitações citadas aqui foram corrigidas depois (auditoria persistente, concessões DHCP, desktop remoto pelo Ubuntu, segredos fora do código) e as provas da versão final estão na [documentação oficial](documentacao-oficial/). As capturas de `evidencias/` são desta versão.

Projeto final de Engenharia de Software (N2), IFCE, Prof. Matias.
Responsável: Lara. Data da validação: 15/12/2026. Ambiente: VirtualBox 7.2.16 num host Windows 11, com as VMs `DEBIAN-SERVIDOR` e `UBUNTU-CLIENTE`.

## 1. Resumo

O console Django está no ar em `http://192.168.100.10:8000` e controla um servidor Debian real. Nesta rodada eu abri cada página do console num navegador dentro da VM, tirei as capturas da pasta `evidencias/` e conferi o efeito dos serviços a partir do Ubuntu cliente.

O que ficou comprovado: os oito serviços estão ativos; o DNS responde (inclusive para um registro criado pelo console, para um nome inexistente e depois da restauração de um snapshot); o Ubuntu recebe endereço do Kea por DHCP e resolve nomes pelo BIND; o laboratório cria clones da imagem base pela tela; os perfis Leitor e Operador não entram na página de perfis.

O que não ficou comprovado, ou está quebrado: não há auditoria persistente; os clones não têm desktop remoto (só a porta 22 abre); a tela de concessões DHCP aparece vazia por permissão de pasta; o botão Ligar do laboratório não funcionava por divergência de nomes entre console e agente (corrigido no agente, falta o reteste); upload FTP, envio de e-mail, edição de configurações e backup não foram executados nesta rodada. A seção 9 lista cada teste do enunciado com a situação real.

## 2. Ambiente

| Item | Debian (servidor) | Ubuntu (cliente) |
|---|---|---|
| Nome da VM | DEBIAN-SERVIDOR | UBUNTU-CLIENTE |
| Sistema | Debian GNU/Linux 13 (trixie), kernel 6.12.105 | Ubuntu 26.04 LTS, kernel 7.0.0-34 |
| vCPU / RAM / disco | 3 / 3921 MB / 14 GB (55% usado) | 4 / 3398 MB / 15 GB (55% usado) |
| Rede interna `lab` | `enp0s8`, 192.168.100.10/24, fixo | `enp0s3`, 192.168.100.20/24, por DHCP |
| NAT | `enp0s3`, 10.0.2.15 (atualizações e agente) | não tem |
| MAC relevante | n/d | 08:00:27:4c:67:d2 (reserva do Kea) |
| Rede do cliente | n/d | netplan, arquivo `/etc/netplan/01-dhcp-lab.yaml` |

Versões dos serviços no Debian: BIND 9.20.30, Kea 2.6.3, Apache 2.4.68, Postfix 3.10.13, Dovecot 2.4.1-4, vsftpd 3.0.5, OpenSSH 10.0p2, Samba 4.22.10 e CUPS 2.4.10. O console usa Python 3.13.5 e Django 6.1.3 (dependências completas em `console/requirements.txt`).

O Debian escuta em `0.0.0.0` nas portas 21, 22, 25, 80, 110, 139, 143, 445, 993, 995 e 8000. O BIND escuta só em 127.0.0.1 e 192.168.100.10 (porta 53), com `allow-query` e `allow-recursion` limitados a `localhost` e `192.168.100.0/24`.

![Inventário do Debian](../evidencias/29-debian-inventario.jpg)

![Versões dos serviços](../evidencias/30-debian-versoes.jpg)

![Inventário do Ubuntu](../evidencias/31-ubuntu-inventario.jpg)

![BIND restrito à rede do laboratório e portas em escuta](../evidencias/32-bind-restricoes-e-portas.jpg)

O host físico tem 15,4 GB de RAM e ficou perto de 68% de uso com as duas VMs ligadas. Os perfis do laboratório no código são Leve (1 vCPU, 1024 MB) e Padrão (2 vCPU, 2048 MB), menores que os exemplos do enunciado (1 vCPU com 2 GiB e 2 vCPUs com 4 GiB).

## 3. Serviços da base

Os oito serviços responderam `active` ao `systemctl is-active`, executado pela página SSH do console: apache2, vsftpd, postfix, dovecot, ssh, named, kea-dhcp4-server e console.

![systemctl is-active pelo console](../evidencias/17-servicos-systemctl.jpg)

O painel mostra CPU, memória, disco e uptime, com um gráfico de CPU e RAM que ganha um ponto a cada 3 segundos, e um bloco "Status e latência HTTP (Apache)" com o botão Testar agora. Na captura: CPU 27,5%, RAM 1,7 de 3,8 GB, disco 7,1 de 13,9 GB, uptime de 1 h e resposta `200 OK` em 2,52 ms. A página também traz as operações recentes da sessão, a lista que não é persistente (seção 9, T-AUD).

![Painel de monitoramento](../evidencias/01-dashboard.jpg)

A página de serviços lista apache2, postfix, dovecot, ssh e vsftpd, cada um com os botões Iniciar, Reiniciar e Parar. Não apertei esses botões. `named` e `kea-dhcp4-server` não aparecem na lista, embora estejam ativos.

![Serviços](../evidencias/02-servicos.jpg)

A página Arquivos lista quatro arquivos do diretório publicado, cada um com tamanho e SHA-256, e oferece envio por FTP, verificação do hash, download por FTP e exclusão. O texto da página descreve a comparação em três pontos (hash de origem, hash lido de volta pelo FTP e `sha256sum` do arquivo gravado). Eu não enviei nenhum arquivo nesta rodada; só a listagem foi exercitada.

![Arquivos](../evidencias/03-arquivos.jpg)

A página E-mail mostra a conta `admin@empresa.test`, caixa de entrada com 2 mensagens e caixa de saída com 2. Não enviei mensagem nova. A coluna Data da caixa de saída está vazia porque as mensagens enviadas foram gravadas sem o cabeçalho `Date`.

![E-mail](../evidencias/11-email.jpg)

A página SSH executa comandos no próprio servidor por chave (tempo limite de 10 s, como diz o rótulo) e mostra o hostname. Há também um formulário "Alterar hostname por SSH" com o botão "Restaurar hostname original"; não os usei. O primeiro comando que tentei foi recusado: a lista de bloqueio procura as palavras `rm -rf`, `reboot`, `shutdown`, `mkfs` e `dd` como trecho de texto, e `uptime; hostname; ip -4 -br addr` contém `dd` dentro de `addr` e a resposta foi "Erro: Comando bloqueado por motivos de segurança." Com `ip -4 -br a` o mesmo comando passa.

![Página SSH](../evidencias/12-ssh-pagina.jpg)

![Comando recusado pela lista de bloqueio](../evidencias/13-ssh-comando-bloqueado.jpg)

![Comando aceito](../evidencias/14-ssh-comando-ok.jpg)

Os logs têm oito fontes (syslog, auth.log, dpkg.log, Apache, vsftpd, Postfix, Dovecot e o console Django), busca por texto e uma caixa "Atualizar a cada 5 s" que vem desligada; a página mostra as últimas 100 entradas. A captura mostra, no syslog, o Kea recebendo o `DHCPREQUEST` do 192.168.100.20 em `enp0s8` e alocando o endereço por 3600 s, junto com as conexões SSH que o próprio console abre.

![Logs](../evidencias/15-logs-syslog.jpg)

## 4. DNS (BIND9)

A zona `empresa.test` e a reversa `100.168.192.in-addr.arpa` têm oito registros: `ns1`, `console`, `site` e `correio` apontam para 192.168.100.10, `cliente` para 192.168.100.20, o MX do domínio é `10 correio.empresa.test.` e há PTR para os finais 10 e 20. O SOA é `ns1.empresa.test. admin.empresa.test.` com refresh 3600, retry 900, expire 604800 e minimum 300.

![Registros da zona](../evidencias/04-dns-registros.jpg)

![Formulários de registro e de consulta](../evidencias/05-dns-formularios.jpg)

O `dig` da página consulta `@127.0.0.1`: `site.empresa.test` volta com `NOERROR`, as flags `qr aa rd ra` e o endereço 192.168.100.10 (TTL 300).

![dig pelo console](../evidencias/06-dns-dig.jpg)

Conferência no servidor, pela página SSH: `named-checkconf` sem erro, `site.empresa.test` e `cliente.empresa.test` respondendo, MX e PTR corretos.

![Consultas ao servidor DNS](../evidencias/18-dns-checagem.jpg)

### Alteração pelo console e leitura no cliente

Criei o registro `demo-n2.empresa.test` (A, 192.168.100.55) pelo formulário. O console respondeu "Registo 'demo-n2' (A) criado. Zonas aplicadas (Serial 2026121501)" e passou a listar nove registros. Do Ubuntu, `resolvectl query` devolveu 192.168.100.55 e, para `inexistente.empresa.test`, "not found".

![Registro criado](../evidencias/24-dns-registro-criado.jpg)

![Consulta no Ubuntu: nome novo resolvido e nome inexistente recusado](../evidencias/25-dns-cliente-registro-novo-e-nxdomain.jpg)

### Restauração

Pela caixa "Snapshots da zona" restaurei o snapshot anterior à alteração. O console pediu confirmação ("A zona atual será substituída"), aplicou a zona (serial 2026121502) e voltou a oito registros. Em seguida `dig @192.168.100.10 demo-n2.empresa.test` retornou `NXDOMAIN` com a flag `aa`, e o `site.empresa.test` continuou resolvendo.

![Confirmação antes de restaurar](../evidencias/26-dns-confirmacao-restauracao.jpg)

![Snapshot restaurado](../evidencias/27-dns-snapshot-restaurado.jpg)

![NXDOMAIN depois da restauração](../evidencias/28-dns-nxdomain-apos-restauracao.jpg)

Ressalvas deste teste:

- O Ubuntu tem a linha `192.168.100.10 site.empresa.test mail.empresa.test` em `/etc/hosts`. Por isso `site.empresa.test` resolve no cliente sem passar pelo DNS, e o enunciado pede que entradas antigas de hosts não mascarem o teste. Os nomes `cliente`, `correio` e `demo-n2` foram resolvidos por DNS de fato (o `resolvectl` informa "acquired via protocol DNS"). Para fechar, remova a linha do `/etc/hosts` do Ubuntu e repita a consulta de `site`.
- Não testei entrada inválida (por exemplo IP malformado) nem duplicidade.
- Não consultei por TCP.

## 5. DHCP (Kea)

Configuração em vigor, lida pela página DHCP: interface `enp0s8`, sub-rede 192.168.100.0/24, faixa dinâmica 192.168.100.100 a 192.168.100.150, concessão de 3600 s, DNS 192.168.100.10, domínio `empresa.test` e uma reserva (MAC 08:00:27:4c:67:d2, 192.168.100.20, `ubuntu-cliente`). O formulário de reserva informa que cada alteração gera snapshot, valida com `kea-dhcp4 -t` e reinicia o serviço. Há um snapshot salvo (`kea_snap_20261213_191834.json`).

![Configuração DHCP](../evidencias/07-dhcp-config.jpg)

![Snapshot DHCP](../evidencias/08-dhcp-snapshot.jpg)

No cliente, `ip -4 a show enp0s3` mostra 192.168.100.20/24 como `dynamic`, com validade restante de 3385 s, e a rota `192.168.100.10 ... proto dhcp`. O resolvedor do Ubuntu usa 192.168.100.10 como DNS. O `ping` ao servidor teve 0% de perda e média de 0,8 ms.

![Endereço por DHCP no Ubuntu](../evidencias/21-cliente-ubuntu-dhcp.jpg)

![Rede e DNS do Ubuntu](../evidencias/19-cliente-ubuntu-rede.jpg)

![Resolução pelo DNS do servidor](../evidencias/20-cliente-ubuntu-dns.jpg)

O servidor que respondeu foi o 192.168.100.10: o log do Kea registra o `DHCPREQUEST` recebido do 192.168.100.20 em `enp0s8` às 10:50:01 e a concessão de 3600 s (captura 15). Uma segunda concessão aparece às 11:05:02 no mesmo log.

Limitação: a lista "Concessões" da página fica em 0 mesmo com o cliente tendo concessão ativa. O processo do console roda como `vboxuser` e não consegue entrar em `/var/lib/kea`, então o arquivo de concessões nunca é lido. A correção precisa de `sudo` (seção 11).

Não testei criar, alterar ou remover reserva, nem o conflito de reserva.

## 6. Laboratório virtual

A página mostra o agente conectado (`http://10.0.2.2:9090`, a porta do host vista pela NAT), a imagem base `BASE-LINUX-v1` e os parâmetros do agente, com o token mascarado. O formulário aceita identificador, perfil (Leve ou Padrão) e tempo de vida.

![Laboratório sem VMs](../evidencias/09-lab-vazio.jpg)

Pela tela criei a VM `lab-teste02` (perfil Leve, 60 minutos). O console respondeu "VM lab-teste02 clonada (1 vCPU, 1024 MB, RDP :3391)" e a listou com dono `admin`, porta RDP 3391, expiração em 11:54 e estado `poweroff`. O agente só mexe em VMs cujo nome começa com `lab-`; `DEBIAN-SERVIDOR`, `UBUNTU-CLIENTE` e `BASE-LINUX-v1` estão protegidas no código.

![VM clonada pelo console](../evidencias/22-lab-vm-clonada.jpg)

Num teste anterior, feito pelas funções do backend (sem a tela), o clone `lab-teste01` recebeu 192.168.100.100 do Kea, respondeu ao `ping` do Debian sem perda (cerca de 1 ms) e teve a porta RDP 3391 do VirtualBox alcançável pelo endereço 10.0.2.2. Nele só a porta 22 estava aberta e o `ssh` sem senha respondeu `Permission denied (publickey,password)`. Esse teste não tem captura e a VM foi removida em seguida.

Problemas encontrados:

- Ligar a VM pelo botão falhava com "Acao desconhecida: iniciar". A view do console só aceita as ações `iniciar`, `desligar`, `snapshot` e `destruir` e repassa o nome ao agente, que só conhecia `ligar` e `start`. Acrescentei `iniciar` ao agente (`agente/vbox_agent.py`). A mudança só vale depois de reiniciar o agente no PowerShell, e o reteste do botão Ligar, com captura, ainda precisa ser feito.
- O clone abre apenas a porta 22. Não há `xrdp` nem VNC na `BASE-LINUX-v1`, então o Ubuntu não consegue abrir o desktop do clone, que é o requisito central do incremento. A solução é instalar `xrdp` e um ambiente gráfico leve na base, desligá-la de novo e registrar a nova versão e o checksum.
- A cota é contada por entradas no `lab_state.json` (`MAX_VMS_USER=2`, `MAX_VMS_TOTAL=4`). Não há reserva de capacidade do host, identificador de operação para evitar clone duplicado, nem reconciliação do banco com o host depois de uma falha.
- O token do agente existe em texto no `lab_state.json` e há um valor padrão no `lab_engine.py`. O agente não restringe a origem das requisições e o acesso VRDE dos clones não tem autenticação.

Não foram testados: cota excedida, acesso por outro usuário, falha do agente e recuperação, desligamento e exclusão pela tela (a exclusão foi exercitada só pelo backend).

## 7. Segurança e perfis

Testei o acesso com os três usuários do console, usando o cliente de teste do Django com login forçado (sem senha), num script rodado pelo `manage.py shell` e disparado pela página SSH. Cada linha da captura traz o status final e o destino do redirecionamento:

| Usuário (perfil) | `/dashboard/` | `/servicos/` | `/perfis/` | POST em `/lab/` |
|---|---|---|---|---|
| admin (Administrador) | 200 | 200 | 200 | não testado |
| aluno (Operador) | 200 | 200 | redirecionado para `/dashboard/` | não testado |
| leitor (Leitor) | 200 | 200 | redirecionado para `/dashboard/` | termina em `/lab/` (ver abaixo) |

![Resultado do teste de acesso](../evidencias/23-perfis-teste-acesso.jpg)

A página de perfis lista três usuários (admin, aluno, leitor) com seus perfis e permite trocar o perfil, criar e excluir usuários; a criação mexe no painel, no Debian e no Maildir ao mesmo tempo.

![Perfis](../evidencias/16-perfis.jpg)

O POST do Leitor foi uma ação `iniciar` sobre `lab-teste02`. Ele termina em `/lab/`, mas esse resultado não prova a recusa: uma negativa do console e um erro do agente (como o "Acao desconhecida: iniciar" que o botão Ligar chegou a provocar) terminam no mesmo redirecionamento. A lista de mensagens do teste veio vazia, então não vi o texto da negativa. A recusa ("Permissao negada: Perfil Leitor apenas visualiza o laboratorio") está no código da view e não foi demonstrada em execução. Para fechar, repita o POST depois de reiniciar o agente, com a mensagem capturada, ou entre como `leitor` pelo navegador e tente criar uma VM.

## 8. Backup remoto

Tomei o backup remoto como o serviço exclusivo do incremento 4. Isso é uma dedução minha a partir do que existe no console; falta confirmar a escolha e o registro com o professor.

A página "Backup Remoto (rsync + SHA-256) e Restauração em 1 Clique" mostra o escopo (banco do Django, laboratório, BIND9 e Kea), o destino `vboxuser@192.168.100.20:/home/vboxuser/backups_n2` e um backup do dia 14/12, `backup_n2_20261214_142650.tar.gz` (7,9 KB, 14/12/2026 14:26), marcado como "Verificado (SHA-256 OK)". Há botões para gerar backup, verificar o SHA-256, restaurar e remover. Não apertei nenhum deles nesta rodada.

![Backup remoto](../evidencias/10-backup.jpg)

O pacote, segundo a própria página, inclui `db.sqlite3`, `lab_state.json`, `/etc/bind` e `/etc/kea`. Pela leitura do código do backup, o tar também carrega `rndc.key` e a chave SSH privada do `vboxuser`, então o destino precisa ser tratado como lugar de segredo. (Nota de 17/12/2026: na versão final o auxiliar `console-privop` exclui `rndc.key`, `*.private`, `id_*` e `*.pem` do pacote; ver EV-T09.)

O enunciado pede hipótese de desempenho, carga controlada, métricas e comparação para o serviço exclusivo. Isso não existe ainda.

## 9. Matriz de testes do enunciado

| ID | Situação | Evidência |
|---|---|---|
| T-BASE | Parcial | Apache e serviços ativos (01, 02, 17); listagem FTP (03); caixas de e-mail (11); SSH por chave (14). Upload FTP, envio SMTP e leitura IMAP nova não foram executados. |
| T-DNS-01 | Atendido, sem trilha de auditoria | 24 e 25. |
| T-DNS-02 | Parcial | Nome inexistente (25) e restauração (26 a 28). Entrada inválida não testada. |
| T-DHCP-01 | Atendido | 19, 21 e 15. |
| T-DHCP-02 | Não testado | Só a reserva existente aparece (07). |
| T-EXT-01 | Parcial | Backup do dia 14/12 verificado (10); nenhuma operação nova. |
| T-EXT-02 | Não testado | |
| T-VDI-01 | Parcial | Clone criado pela tela (22); desktop remoto não funciona. |
| T-VDI-02, 03, 04 | Não testado | |
| T-SEG | Parcial | Operador e Leitor barrados em `/perfis/` (23). A recusa do POST do Leitor no laboratório só está comprovada no código, não em execução. |
| T-AUD | Não atendido | `registrar_operacao` guarda as 5 últimas operações na sessão do navegador, sem persistência. |
| T-DEP | Não testado | |

## 10. Defeitos corrigidos durante a validação

1. Onze templates do console estavam com 0 bytes e as páginas apareciam em branco; a causa não foi identificada. Recriei os arquivos de `console/painel/templates/painel/` (doze, contando `base.html` e `login.html`) a partir das variáveis que `views.py` entrega a cada um. O `backup.html` original e o `views.py` não foram alterados. As onze páginas do menu lateral abrem e aparecem nas capturas 01 a 16.
2. Agente do host: aceitava o token só no corpo da requisição enquanto o console o envia no cabeçalho `X-VBox-Token`; esperava `memoria` enquanto o console envia `ram`; clonava para a rede `intnet` em vez de `lab`. Os três pontos foram ajustados em `agente/vbox_agent.py`, junto com a variável `VBOX_LAB_INTNET`.
3. Botão Ligar do laboratório: alias `iniciar` no agente (seção 6).
4. DNS: o primeiro "Adicionar e aplicar" falhou com `PermissionError` em `/etc/bind/zones/records_state.json`, arquivo cujo dono era `root`. A falha aconteceu depois de o console reescrever os arquivos de zona e antes de gravar o estado e recarregar o BIND, então a zona em disco ficou com o registro de teste sem que o BIND o tivesse carregado. Como a pasta pertence ao `vboxuser`, substituí o arquivo por uma cópia de mesmo conteúdo e dono `vboxuser` (sem `sudo`), guardei o original em `/tmp/records_state.bak` e repeti a operação, que fechou normalmente. A causa provável é um `sudo` anterior que criou o arquivo como root.

## 11. Limitações e riscos abertos

Corrigir exige `sudo` (não consigo fazer daqui):

- Concessões DHCP vazias: dar ao `vboxuser` leitura de `/var/lib/kea` e do arquivo de concessões, por exemplo com ACL (confirme o caminho do arquivo de concessões no `dhcp_engine.py`):
  `sudo setfacl -m u:vboxuser:rx /var/lib/kea && sudo setfacl -m u:vboxuser:r /var/lib/kea/kea-leases4.csv`
- Logs de DNS e DHCP vazios ("Sem logs recentes"): as views chamam `sudo journalctl`, que pede senha. O `vboxuser` já está no grupo `systemd-journal`, então basta tirar o `sudo` das chamadas e usar `journalctl -u named -n 50 --no-pager` (e `kea-dhcp4-server` no DHCP).
- `/etc/hosts` do Ubuntu com `site` e `mail`: remover a linha para o teste de DNS valer.

Código e configuração:

- Sem auditoria persistente nem filtro de auditoria por perfil (seção 9).
- Senhas de FTP e IMAP escritas no `views.py`; token do agente com valor padrão no código e em texto no `lab_state.json`. Trocar os valores e tirá-los do repositório antes de publicar.
- O console roda com `runserver`, `DEBUG = True` e `ALLOWED_HOSTS = ['*']`, em HTTP, sem TLS. O enunciado (seção 7.1) pede HTTPS, cookie com `HttpOnly`, `Secure` e `SameSite`, CSRF, limite de tentativas de login e expiração de sessão. Não verifiquei os cookies, o limite de tentativas nem a expiração.
- `controlar_servico_view` monta `sudo systemctl {action} {service_name}` numa f-string e executa com `shell=True`. Não auditei se `action` e `service_name` são validados contra uma lista fixa antes; o enunciado (seção 7.2) exige essa lista e argumentos sem shell.
- A lista de bloqueio da página SSH compara trechos de texto; é fácil de contornar e bloqueia comandos legítimos (seção 3). O enunciado (seção 5.3) pede operações predefinidas, alteração validada de uma configuração do OpenSSH com nova conexão de teste e controle do SSH independente do próprio SSH; a página atual tem um campo livre e o formulário de hostname.
- `arquivos_view` está definida duas vezes em `views.py` (linhas 174 e 376; vale a segunda). `visao_geral_view` renderiza `painel/index.html`, que não existe; se alguma rota apontar para ela, a página falha.
- `tests.py` tem três linhas e nenhum teste.
- Postfix: `main.cf` repete `myhostname` e `mydestination` nas linhas 89 e 90 e o `postconf` avisa disso.
- Samba (139, 445) e CUPS (631, só local) estão ativos no servidor sem uso no projeto; vale desativar o que não faz parte do escopo.
- Registro da configuração de rede anterior do Ubuntu (antes do DHCP): não encontrei cópia em `/etc/netplan`, onde só existe `01-dhcp-lab.yaml`. O enunciado pede essa cópia e o procedimento de reversão.

## 12. Alterações feitas por mim em 15/12/2026

- Ambas as VMs: ajustes para colar texto do Windows, feitos no início da conversa.
- Debian: doze templates do console recriados; arquivos temporários em `/tmp`; `records_state.json` substituído por cópia do mesmo conteúdo, de outro dono; um registro DNS de teste criado e removido por restauração de snapshot (o serial passou de 2026121301 para 2026121502 e o console gerou snapshots novos de zona).
- Host Windows: `vbox_agent.py` gravado em `Documentos\Redes 2` (duas vezes).
- VirtualBox: `lab-teste01` criada e apagada; `lab-teste02` criada e ainda existente, desligada, com expiração às 11:54 do dia 15/12.
