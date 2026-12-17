# Passo a passo: do servidor ao console com laboratório

> Este roteiro foi escrito em 15/12/2026, para a primeira versão do console. A versão final (auxiliar `console-privop`, `console.env`, laboratório em segundo plano, backup agendado) está descrita no capítulo 9 da [documentação oficial](documentacao-oficial/). Onde os dois divergem, vale a documentação oficial.

Este roteiro leva as duas VMs até o estado em que foram testadas em 15/12/2026. Cada bloco diz em qual máquina e com qual usuário o comando roda.

## Como ler

| Etiqueta | Onde roda |
|---|---|
| `[host]` | PowerShell no Windows 11, usuário `laraf` |
| `[debian]` | `DEBIAN-SERVIDOR`, usuário `vboxuser`; `sudo` pede senha |
| `[ubuntu]` | `UBUNTU-CLIENTE`, usuário `vboxuser` |

Os passos 1 a 5 (instalação dos serviços) foram feitos nas etapas anteriores do curso. Nesta rodada eu confirmei o resultado de cada um, não os repeti. Onde o texto diz "conferido", o comando foi executado e a captura está em `evidencias/`. Onde diz "instalação padrão", o comando é o usual do Debian e não foi reexecutado, porque o serviço já estava instalado.

Substitua sempre o que estiver entre `<` e `>` pelo valor do seu ambiente. Senhas e tokens não vão neste documento.

## 1. Preparar as VMs

Nomes e adaptadores:

| VM | Adaptador 1 | Adaptador 2 |
|---|---|---|
| DEBIAN-SERVIDOR | NAT (`enp0s3`, 10.0.2.15) | rede interna `lab` (`enp0s8`, 192.168.100.10) |
| UBUNTU-CLIENTE | rede interna `lab` (`enp0s3`) | não tem |

O cliente não tem saída para a Internet. Para instalar pacotes nele, troque o adaptador 1 para NAT por um tempo e devolva a `lab` depois.

Conferência de rede (capturas 29, 31 e 32):

```bash
# [debian]
ip -br -4 a
ss -tln
```

```bash
# [ubuntu]
ip -br -4 a
resolvectl status enp0s3
```

Observação: a página SSH do console recusa comandos que contenham `dd`; escreva `ip -br -4 a` e não `ip -br -4 addr` quando for rodá-los por lá.

Para colar texto do Windows nas VMs, instale as Guest Additions e ative Dispositivos > Área de transferência compartilhada > Bidirecional. Se o teclado parar de chegar ao Windows ou à VM, confira Dispositivos > USB. Filtros USB ativos nas configurações da VM fazem o VirtualBox capturar o teclado do host; no `DEBIAN-SERVIDOR`, dois filtros ativos foram a causa provável de um travamento do Windows (`PNP_DETECTED_FATAL_ERROR`, 0xCA) ao ligar a VM, e a VM voltou a iniciar depois de desativá-los.

## 2. Serviços do servidor

Já instalados no Debian (versões na captura 30): Apache 2.4.68, vsftpd 3.0.5, Postfix 3.10.13, Dovecot 2.4.1, OpenSSH 10.0p2, BIND 9.20.30 e Kea 2.6.3. Instalação padrão:

```bash
# [debian]
sudo apt update
sudo apt install apache2 vsftpd postfix dovecot-imapd dovecot-pop3d openssh-server bind9 bind9-utils kea-dhcp4-server rsync
```

Conferido (captura 17):

```bash
# [debian]
for s in apache2 vsftpd postfix dovecot ssh named kea-dhcp4-server console; do printf '%s: ' $s; systemctl is-active $s; done
```

O oitavo serviço, `console`, é a unidade do próprio console (passo 6).

O `main.cf` do Postfix tem `myhostname` e `mydestination` repetidos nas linhas 89 e 90 e o `postconf` avisa. Mantenha uma ocorrência de cada.

## 3. DNS (BIND9)

Arquivos:

- `/etc/bind/named.conf.options`: `listen-on { 127.0.0.1; 192.168.100.10; };`, `listen-on-v6 { none; };`, `allow-query` e `allow-recursion` limitados a `localhost` e `192.168.100.0/24`, `dnssec-validation auto;`.
- `/etc/bind/zones/db.empresa.test` e `/etc/bind/zones/db.192.168.100`: zonas direta e reversa.
- `/etc/bind/zones/records_state.json`: estado que o console edita e de onde renderiza as zonas.
- `/etc/bind/zones/backups/`: snapshots das zonas.

Permissões que o console precisa. A pasta está hoje como `drwxrwsr-x vboxuser:bind` e `records_state.json` como `-rw-rw-r-- vboxuser bind`. Para reproduzir:

```bash
# [debian]  (sudo, uma vez)
sudo chown vboxuser:bind /etc/bind/zones
sudo chmod 2775 /etc/bind/zones
sudo chown vboxuser:bind /etc/bind/zones/db.empresa.test /etc/bind/zones/db.192.168.100 /etc/bind/zones/records_state.json
sudo chmod 664 /etc/bind/zones/db.empresa.test /etc/bind/zones/db.192.168.100 /etc/bind/zones/records_state.json
```

Se `records_state.json` ficar com dono `root`, o console falha com `PermissionError` na hora de gravar o estado, depois de já ter reescrito os arquivos de zona (aconteceu em 15/12; ver relatório, seção 10). O console recarrega o BIND com `sudo /usr/sbin/rndc reload`; o recarregamento funcionou sem pedir senha, o que indica uma regra de sudoers para esse comando.

Registros da zona `empresa.test` (captura 04): `ns1`, `console`, `site` e `correio` em 192.168.100.10; `cliente` em 192.168.100.20; MX `10 correio.empresa.test.`; PTR de 10 e 20.

Verificação no servidor (captura 18):

```bash
# [debian]
sudo named-checkconf && echo ok
named-checkzone empresa.test /etc/bind/zones/db.empresa.test
dig @192.168.100.10 site.empresa.test +short
dig @192.168.100.10 -x 192.168.100.20 +short
```

Teste pelo console (capturas 24 a 28): em DNS, criar `demo-n2` do tipo A com 192.168.100.55; no Ubuntu, `resolvectl query demo-n2.empresa.test`; restaurar o snapshot anterior pela caixa "Snapshots da zona", confirmar o diálogo; `dig @192.168.100.10 demo-n2.empresa.test` deve devolver `NXDOMAIN`.

## 4. DHCP (Kea) e migração do cliente

Configuração em vigor (captura 07): interface `enp0s8`, sub-rede 192.168.100.0/24, faixa .100 a .150, concessão de 3600 s, DNS 192.168.100.10, domínio `empresa.test`, reserva do MAC `08:00:27:4c:67:d2` para 192.168.100.20. O console guarda o estado em `/etc/kea/dhcp_state.json` e um snapshot a cada alteração.

Validação e reinício:

```bash
# [debian]  (sudo)
sudo kea-dhcp4 -t /etc/kea/kea-dhcp4.conf
sudo systemctl restart kea-dhcp4-server
sudo journalctl -u kea-dhcp4-server -n 20 --no-pager
```

### Migrar o Ubuntu do endereço fixo para DHCP

O cliente usa hoje o arquivo `/etc/netplan/01-dhcp-lab.yaml`. A configuração estática antiga não foi encontrada em `/etc/netplan` (era o único arquivo lá). Antes de repetir a migração em outra máquina, guarde a configuração atual:

```bash
# [ubuntu]  (sudo)
sudo cp -a /etc/netplan /etc/netplan.estatico-backup
```

Exemplo mínimo de configuração por DHCP (não é uma cópia do arquivo da VM, cujo conteúdo não li; ajuste o nome da interface):

```yaml
# /etc/netplan/01-dhcp-lab.yaml
network:
  version: 2
  ethernets:
    enp0s3:
      dhcp4: true
```

```bash
# [ubuntu]  (sudo)
sudo chmod 600 /etc/netplan/01-dhcp-lab.yaml
sudo netplan try
```

`netplan try` volta sozinho em 120 segundos se você não confirmar, o que evita ficar sem rede.

Resultado conferido (capturas 19, 20 e 21): `192.168.100.20/24` marcado como `dynamic`, rota `192.168.100.10 proto dhcp`, DNS 192.168.100.10 no enlace `enp0s3`, `ping` ao servidor sem perda. O log do Kea mostra o `DHCPREQUEST` e a concessão de 3600 s (captura 15).

### Reverter para o endereço fixo

```bash
# [ubuntu]  (sudo)
sudo cp /etc/netplan.estatico-backup/<arquivo-antigo>.yaml /etc/netplan/
sudo rm /etc/netplan/01-dhcp-lab.yaml
sudo netplan try
```

O texto acima depende do backup do primeiro comando. Sem ele, escreva o arquivo estático à mão com `addresses: [192.168.100.20/24]`, `nameservers: {addresses: [192.168.100.10]}` e sem rota padrão, porque o cliente não sai da rede `lab`.

### Evitar que `/etc/hosts` esconda o teste de DNS

O Ubuntu tem `192.168.100.10 site.empresa.test mail.empresa.test` em `/etc/hosts`. Enquanto a linha existir, `site.empresa.test` resolve sem passar pelo DNS. Remova a linha para o teste de DNS valer, ou teste com nomes que ela não cobre (`cliente`, `correio`, `demo-n2`).

## 5. Acesso por SSH entre as VMs

O console executa comandos no Debian por chave (`~/.ssh/id_ed25519`, usuário `vboxuser`) e o backup envia arquivos ao Ubuntu pelo mesmo caminho. Conferência a partir do Debian:

```bash
# [debian]
ssh vboxuser@192.168.100.20 'hostname; ls ~/backups_n2'
```

Gere um par novo em ambientes novos (`ssh-keygen -t ed25519`) e copie a chave pública com `ssh-copy-id`. A chave privada nunca entra no repositório.

## 6. Console Django

Local: `/home/vboxuser/console` no Debian. Python 3.13.5 e Django 6.1.3; as dependências fixas estão em `console/requirements.txt`.

```bash
# [debian]
cd ~/console
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
./venv/bin/python manage.py migrate
./venv/bin/python manage.py collectstatic --noinput
```

Crie o administrador e os dois outros usuários (a senha é pedida na hora, não passe por argumento):

```bash
# [debian]
./venv/bin/python manage.py createsuperuser
```

Os perfis (Administrador, Operador, Leitor) são definidos na página Perfis ou em `PerfilUsuario` (campo `funcao`).

Unidade do systemd. As linhas `User`, `WorkingDirectory` e `ExecStart` são as que rodam hoje; `Description`, `After`, `Restart` e `[Install]` são o padrão que acrescentei para reprodução:

```ini
# /etc/systemd/system/console.service
[Unit]
Description=Console N2
After=network.target

[Service]
User=vboxuser
WorkingDirectory=/home/vboxuser/console
ExecStart=/home/vboxuser/console/venv/bin/python /home/vboxuser/console/manage.py runserver 0.0.0.0:8000
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

```bash
# [debian]  (sudo)
sudo systemctl daemon-reload
sudo systemctl enable --now console
systemctl is-active console
curl -sI http://127.0.0.1:8000/login/ | head -1
```

Acesse `http://192.168.100.10:8000/` de um navegador na rede `lab`. O console não tem HTTPS; `runserver` e `DEBUG = True` servem para o laboratório, não para produção. Para sair disso, ponha gunicorn atrás do Apache com TLS, `DEBUG = False` e `ALLOWED_HOSTS` com o nome do servidor.

Os templates ficam em `console/painel/templates/painel/` (doze arquivos). Eles foram recriados em 15/12 (ver relatório, seção 10) e dependem das variáveis que `views.py` entrega. O `backup.html` não está nessa cópia: ele só existe na VM e precisa ser copiado junto com o código no passo 10.

## 7. Agente do host e laboratório

O agente roda no Windows, porque só ele alcança o `VBoxManage`. Arquivo: `agente/vbox_agent.py`, copiado para `C:\Users\laraf\Documents\Redes 2\`.

```powershell
# [host]
cd "$HOME\Documents\Redes 2"
$env:VBOX_AGENT_TOKEN = (Read-Host "Token do agente")
python .\vbox_agent.py
```

Variáveis opcionais: `VBOX_AGENT_PORT` (padrão 9090), `VBOXMANAGE_PATH` (padrão `C:\Program Files\Oracle\VirtualBox\VBoxManage.exe`), `VBOX_LAB_INTNET` (padrão `lab`). Sem `VBOX_AGENT_TOKEN`, o agente sobe com o valor `troque-este-token-secreto`; nunca deixe assim.

Autorize a porta 9090 no Firewall do Windows apenas para a rede do VirtualBox NAT, se o Windows perguntar.

Regras que o agente aplica:

- só mexe em VMs com nome `lab-` seguido de até 32 letras, números, `_` ou `-`;
- `DEBIAN-SERVIDOR`, `UBUNTU-CLIENTE` e `BASE-LINUX-v1` estão na lista de proteção;
- cada clone recebe o adaptador 1 em rede interna `lab`, VRDE ligado na porta pedida (de 3390 a 3499) e MACs novos;
- ações: `ping`, `listar`, `inventario`, `status`, `clonar` (ou `provisionar`), `ligar`/`start`/`iniciar`, `desligar`/`stop`/`poweroff`, `acpi`, `snapshot`, `restaurar_snapshot` e `destruir`.

Reinicie o agente (Ctrl+C e o comando acima) depois de qualquer mudança no arquivo. A versão em `agente/` aceita `iniciar` como sinônimo de `ligar`, que é o nome que o botão Ligar do console envia.

No console, abra Laboratório, informe o endereço do agente `http://10.0.2.2:9090`, o token e a imagem base `BASE-LINUX-v1`. O token fica mascarado na tela.

Teste feito em 15/12 (capturas 09 e 22): criar `lab-teste02` com perfil Leve e 60 minutos; a resposta foi "VM lab-teste02 clonada (1 vCPU, 1024 MB, RDP :3391)". Ligar, desligar, snapshot e destruir pela tela ficaram para o reteste depois de reiniciar o agente.

O desktop remoto dos clones ainda não funciona. Para fechar, instale `xrdp` e um ambiente gráfico leve na `BASE-LINUX-v1` (ela precisa ser ligada uma vez, então desligada e ter o checksum registrado de novo), e abra a porta RDP a partir do Ubuntu cliente.

## 8. Backup remoto

Escopo: `db.sqlite3`, `auditoria.sqlite3`, `lab_state.json`, `/etc/bind`, `/etc/kea`. Destino: `vboxuser@192.168.100.20:/home/vboxuser/backups_n2`. A página Backup monta o `.tar.gz`, envia por rsync e confere o SHA-256 (captura 10: `backup_n2_20261214_142650.tar.gz`, 7,9 KB, "Verificado (SHA-256 OK)").

O pacote contém `rndc.key` e a chave SSH privada do `vboxuser`. Trate o diretório de destino como lugar de segredo e não o copie para o Git.

O console tem o botão "Restaurar (1 Clique)" ao lado de cada ponto de restauro; não o usei. A restauração manual, que também não foi testada nesta rodada, seria:

```bash
# [ubuntu]
cd ~/backups_n2
sha256sum backup_n2_<data>.tar.gz
```

```bash
# [debian]  (sudo)
mkdir /tmp/restauro && tar -xzf <arquivo> -C /tmp/restauro
# confira o conteúdo antes de copiar de volta
```

## 9. Verificação final

Lista curta, na ordem em que cada item aponta para a falha mais provável:

1. `systemctl is-active` dos oito serviços retorna `active` (captura 17).
2. `dig @192.168.100.10 site.empresa.test +short` devolve 192.168.100.10 (captura 18).
3. No Ubuntu, `ip -4 a show enp0s3` mostra o endereço como `dynamic` e `resolvectl query cliente.empresa.test` responde "via protocol DNS" (capturas 19 a 21).
4. No console, as onze páginas abrem sem erro e Perfis só abre como Administrador (captura 23).
5. Em DNS, criar e restaurar `demo-n2` (capturas 24 a 28).
6. Em Laboratório, criar um clone (captura 22) e, depois de reiniciar o agente, ligar e destruir.
7. Em Backup, o último backup está "Verificado".

## 10. Publicar no GitHub

O código do console vive hoje só no `DEBIAN-SERVIDOR`, em `~/console`. Os documentos, as evidências e o agente foram gerados fora da VM. Para juntar tudo num repositório:

1. Crie um repositório vazio no GitHub (por exemplo `console-n2`), privado ou público, e dê acesso de leitura ao professor.
2. No Windows, clone-o (GitHub Desktop ou `git clone <URL>`) e copie para ele o conteúdo da pasta de entrega.
3. No Debian, instale o Git e clone o mesmo repositório:

```bash
# [debian]  (sudo só na primeira linha)
sudo apt install git
cd ~ && git clone <URL-do-repositorio> console-n2
```

4. Copie o código, deixando de fora o ambiente virtual e os dados:

```bash
# [debian]
rsync -a --exclude venv --exclude db.sqlite3 --exclude lab_state.json \
      --exclude backup_state.json --exclude staticfiles --exclude backups_tmp \
      --exclude '__pycache__' ~/console/ ~/console-n2/console/
```

5. Confira que nenhum segredo vai no commit. Na versão final as senhas de FTP e IMAP e o token do agente vêm de `console.env` ou do ambiente (veja `config/console.env.example`), e o `.gitignore` bloqueia `console.env`, `.secret_key`, `known_hosts`, bancos, `lab_state.json`, backups, chaves e discos de VM. Se algum desses valores já foi para um commit, trocar a senha e o token, porque apagar o arquivo depois não remove o histórico.
6. Revise o que vai subir:

```bash
# [debian]
cd ~/console-n2
git status --short
git add README.md docs/ console/ agente/ config/ deploy/verifica.sh evidencias/ .gitignore
git diff --cached --stat
git commit -m "Integra servicos de rede e documenta entrega final"
git push -u origin main
git rev-parse HEAD
```

Entregue ao professor a URL do repositório e o hash que o último comando imprimir. Se o professor pedir uma tag de entrega, crie-a depois do último commit (`git tag -a <nome> -m "<mensagem>"` e `git push origin <nome>`); não mova tags já publicadas. A autenticação do `git push` usa o mecanismo do GitHub (token pessoal ou chave SSH), nunca uma credencial dentro da URL.

## 11. Operação e recuperação

| Situação | O que fazer |
|---|---|
| Console não abre | `systemctl status console`, `journalctl -u console -n 50 --no-pager` no Debian |
| DNS não responde | `systemctl status named`; `sudo named-checkconf`; restaurar o último snapshot na página DNS |
| Cliente sem endereço | `sudo systemctl restart kea-dhcp4-server` no Debian; `sudo netplan apply` no Ubuntu |
| Laboratório: "agente inalcançável" | conferir o agente no PowerShell e o token; no Debian `curl -s http://10.0.2.2:9090/` |
| Página em branco | arquivo de template com 0 bytes; restaurar de `console/painel/templates/painel/` |
| `PermissionError` em `records_state.json` | `ls -l /etc/bind/zones`; o dono deve ser `vboxuser:bind` |
| Teclado não chega à VM | Dispositivos > USB, remover o teclado capturado; desativar filtros USB nas configurações |

Para repetir os testes, use a lista da seção 9 e o relatório como roteiro.
