# Console N2: serviços de rede e laboratório de VMs

Projeto final (N2) de Redes de Computadores II, Bacharelado em Engenharia de Software, IFCE campus Acopiara, Prof. Matias.
Autora: Lara Ferreira de Sousa.

## Problema

Um servidor Debian reúne DNS, DHCP, web, FTP, e-mail e SSH. Cada serviço tem seus arquivos e seus comandos, e quem opera precisa lembrar de todos. O console deste projeto é uma aplicação Django que concentra a operação desses serviços numa interface web com login e três perfis (Administrador, Operador e Leitor). Ele age sobre o servidor de verdade: grava as zonas do BIND, edita a configuração do Kea, lê os logs, copia um pacote de backup para o Ubuntu e pede ao VirtualBox do host que clone máquinas.

## O que existe e o que foi provado

A coluna "Provado" diz onde o comportamento foi observado. O detalhe de cada linha, com a evidência, está na [documentação oficial](docs/documentacao-oficial/).

| Área | O que faz | Provado |
|---|---|---|
| Login, perfis e auditoria | sessão com expiração, bloqueio por tentativas, três perfis, trilha persistente com cadeia de hashes | no Debian |
| Painel, serviços, arquivos, e-mail, SSH | métricas, iniciar/parar/reiniciar serviços, FTP com SHA-256, SMTP e IMAP, comandos predefinidos e troca de hostname | no Debian |
| DNS (BIND 9) | registros A, CNAME, MX, TXT e PTR, validação, consulta com `dig`, snapshots e restauração | no Debian; registro criado pela tela e resolvido pelo Ubuntu |
| DHCP (Kea 2.6.3) | faixa, reservas por MAC (adicionar, alterar, remover), concessões, snapshots | no Debian; reservas testadas ao vivo em 17/12; renovação do Ubuntu a cada 15 min vista no log do Kea |
| Backup remoto | pacote com rsync e SHA-256, retenção, agendamento (configurado como diário às 02:00 pela autora; o padrão do código é desligado), restauração em 1 clique | no Debian; o cron rodou o backup das 02:00 sozinho |
| Laboratório de VMs | clona a imagem base pelo agente do host, em segundo plano, com estados, cota por usuário e limite de memória e vCPU | criação e admissão no Debian com o agente real; RDP aberto a partir do Ubuntu por túnel SSH |

Itens parciais ou não feitos:

- **HTTPS no painel**: não feito. O console roda com `runserver` em HTTP.
- **Identidade dos clones** (hostname e chaves SSH próprios): parcial. O console grava a identidade como propriedade do convidado, mas o script de primeira inicialização não está instalado na imagem base. Os clones anunciam o hostname da imagem.
- **Consumo de CPU e memória por VM**: o agente mede pelos processos do VirtualBox no Windows (as métricas nativas não devolveram amostras neste ambiente). Esse caminho está coberto por teste automatizado e ainda não foi visto funcionando na tela.
- **Limites do laboratório** (4 VMs, 2 por usuário, 3072 MB, 4 vCPUs e margem de 1024 MB no host): são valores de política escolhidos pelo projeto, não medidas.
- **Tela de concessões do DHCP**: em 17/12 a concessão do Ubuntu apareceu como "Expirada/Libertada" com o cliente funcionando. A causa não foi confirmada; o código final foi ajustado para um padrão observado no arquivo de concessões e há testes automatizados; a tela corrigida não foi vista ao vivo.

## Arquitetura resumida

```
Host Windows 11 (VirtualBox 7.2.16)
 |  vbox_agent.py  escuta em 0.0.0.0:9090, só mexe em VMs "lab-*"
 |  RDP das VMs do laboratório nas portas 3391 a 3399
 |
 |  rede NAT  10.0.2.0/24      rede interna "lab"  192.168.100.0/24
 |
 +-- DEBIAN-SERVIDOR  (Debian 13)
 |     enp0s3  10.0.2.15       NAT, alcança o agente em 10.0.2.2:9090
 |     enp0s8  192.168.100.10  rede lab
 |     console Django :8000, Apache :80, vsftpd :21, Postfix :25,
 |     Dovecot :143/:993, SSH :22, BIND :53, Kea (DHCP)
 |     console-privop: único comando que o console chama com sudo
 |
 +-- UBUNTU-CLIENTE   (Ubuntu 26.04)
 |     enp0s3  192.168.100.20  rede lab, endereço reservado por DHCP, DNS 192.168.100.10
 |     recebe os pacotes de backup (rsync por SSH)
 |
 +-- BASE-LINUX-v1    (desligada, é a imagem de onde saem os clones)
 +-- lab-*            clones criados pelo console, também na rede lab
```

O navegador fala com o console por HTTP na porta 8000. O console grava os arquivos de zona e a configuração do Kea, valida com `named-checkzone`, `named-checkconf` e `kea-dhcp4 -t` e só então recarrega o serviço. O que exige privilégio passa pelo `console-privop`, que aceita um conjunto fechado de operações. Para o laboratório, o console envia uma requisição HTTP ao agente do host com o token no cabeçalho `X-VBox-Token`; o agente roda `VBoxManage` e responde.

## Estrutura do repositório

```
README.md
console/             aplicação Django (manage.py, console_admin/, painel/), requirements.txt
console/deploy/      console-privop (auxiliar de privilégios) e os testes dele
agente/              vbox_agent.py (roda no host Windows), testes e o script de identidade do convidado
config/              exemplos de configuração sem segredos (inclui console.env.example)
deploy/              verifica.sh: conferência somente leitura do servidor
docs/                passo-a-passo.md, relatorio.md (validação de 15/12) e documentacao-oficial/
evidencias/          capturas de tela de 15/12 e o índice delas
```

## Execução rápida

A ordem completa de instalação e a operação estão no capítulo 9 da [documentação oficial](docs/documentacao-oficial/) e no [passo a passo](docs/passo-a-passo.md). O resumo para colocar o console de pé no Debian, com o usuário `vboxuser`, a partir de um clone do repositório:

```bash
cd <pasta-do-clone>/console
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
cp ../config/console.env.example console.env && chmod 600 console.env   # preencha os valores
./venv/bin/python manage.py migrate
./venv/bin/python manage.py runserver 0.0.0.0:8000
```

O `console-privop` e a regra de `sudo` que o autoriza são instalados à parte, como `root`. Sem eles o console sobe, mas as ações que mudam serviços, DNS, DHCP ou backup falham.

No host Windows, para o agente (PowerShell):

```powershell
cd "$HOME\Documents\Redes 2"
$env:VBOX_AGENT_TOKEN = (Read-Host "Token do agente")
python .\vbox_agent.py
```

O token digitado precisa ser o mesmo configurado no console (`CONSOLE_LAB_TOKEN`). O console chega ao agente em `http://10.0.2.2:9090`.

## Testes

```bash
cd console && python manage.py test painel                 # 120 testes do console
cd console && python3 -m unittest deploy/test_privop.py    # 24 testes do auxiliar
python -m unittest agente/test_vbox_agent.py               # 11 testes do agente (a partir da raiz)
```

Na última rodada no Debian (17/12/2026) o console passou nos 120 testes, com um ignorado: o teste que exige `root`, que não roda com o usuário `vboxuser`. O auxiliar passou nos 24. Os 11 testes do agente não foram reverificados no Debian nesta auditoria; no Windows, 4 deles falham porque o `VBoxManage` de mentira é um script bash, que o Windows não executa (limite do ambiente de teste, não do agente). Os testes do agente usam um `VBoxManage` de mentira; eles não provam a saída real do PowerShell nem o efeito dos comandos numa VM real. Isso só se confirma no host.

Os roteiros de integração executados no Debian e no Ubuntu têm a saída arquivada em `docs/documentacao-oficial/evidencias/testes/`, com o inventário em `evidencias/inventario.csv`.

## Documentação

- [Documentação oficial](docs/documentacao-oficial/): texto acadêmico e técnico em LaTeX (abnTeX2), com o PDF `Console-N2-Documentacao-Oficial.pdf`. Separa o que foi implementado, o que foi testado, o que é histórico e o que não foi verificado. Para recompilar: `make` na pasta; para conferir: `make verificar`.
- [Passo a passo](docs/passo-a-passo.md): preparação do servidor e do cliente, escrita em 15/12/2026. Onde difere da documentação oficial, vale a oficial.
- [Relatório de validação](docs/relatorio.md): o que foi testado em 15/12/2026 na versão inicial do console. É um registro histórico.
- [Índice das evidências](evidencias/README.md): uma linha por captura de tela, com ambiente e ação.

## Limitações conhecidas

- O painel é servido por HTTP, pelo servidor de desenvolvimento do Django, sem HTTPS.
- A imagem base dos clones não tem servidor RDP nem personalização de primeira inicialização. O acesso gráfico é pelo RDP do VirtualBox (VRDE), sem autenticação, aberto no host.
- O token do agente fica em texto claro em `lab_state.json`, que não vai para o Git, e o agente não restringe a origem das chamadas.
- O servidor mantém exposições fora do escopo do console: SSH com senha, nenhum firewall, Samba em todas as interfaces, FTP sem TLS e Dovecot com senha em texto claro nas portas 143 e 110.
- O serviço exclusivo adotado foi o backup remoto, deduzido a partir do que o console já faz. A escolha não foi confirmada com o professor.

A lista completa e as ressalvas de cada prova estão no capítulo 11 da documentação oficial.

## Segredos

Nada neste repositório contém senhas, tokens, chaves privadas, `db.sqlite3`, `lab_state.json` ou discos de VM. Os valores sensíveis vêm de `console.env` (permissão 600, fora do Git) ou do ambiente do processo. O `.gitignore` bloqueia esses arquivos, e os valores de `config/*.example` são fictícios.

O repositório ainda não tem tags. A tag de entrega será criada pela autora.
