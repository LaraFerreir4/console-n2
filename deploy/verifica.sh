#!/bin/bash
# Conferência somente leitura dos requisitos N1/N2 no Debian servidor.
# Não altera nada, não imprime senhas, chaves nem tokens.
# Uso: bash verifica.sh [secao]   (secao: rede apache ftp mail ssh persist console)
export LC_ALL=C
SEC="${1:-all}"
ok=0; falta=0; info=0
OK()    { echo "[OK]    $*"; ok=$((ok+1)); }
FALTA() { echo "[FALTA] $*"; falta=$((falta+1)); }
INFO()  { echo "[INFO]  $*"; info=$((info+1)); }
want()  { [ "$SEC" = all ] || [ "$SEC" = "$1" ]; }

# valor efetivo de uma diretiva "chave=valor" em um arquivo (última ocorrência ativa)
val() { grep -E "^[[:space:]]*$2[[:space:]]*=" "$1" 2>/dev/null | tail -n1 | sed -E 's/^[^=]*=[[:space:]]*//; s/[[:space:]]+$//'; }
# confere chave=valor esperado
conf() {
  local arq="$1" k="$2" esperado="$3" real
  if [ ! -r "$arq" ]; then FALTA "$arq ilegível ou ausente"; return; fi
  real="$(val "$arq" "$k")"
  if [ "$real" = "$esperado" ]; then OK "$k=$real"; else FALTA "$k: esperado '$esperado', encontrado '${real:-<ausente>}'"; fi
}
dups() { # diretivas duplicadas em main.cf
  local arq="$1" k="$2" n
  n=$(grep -cE "^[[:space:]]*$k[[:space:]]*=" "$arq" 2>/dev/null)
  if [ "${n:-0}" -gt 1 ]; then FALTA "$k aparece $n vezes em $arq (N1 pede sem duplicatas)"; else OK "$k sem duplicata ($n)"; fi
}
perm() { # perm caminho dono:grupo modo
  local r
  r=$(stat -c '%U:%G %a' "$1" 2>/dev/null)
  if [ -z "$r" ]; then FALTA "$1 não existe ou sem acesso"; return; fi
  if [ "$r" = "$2 $3" ]; then OK "$1 -> $r"; else FALTA "$1 -> $r (esperado $2 $3)"; fi
}
porta() { # porta ip
  if ss -lnt 2>/dev/null | awk '{print $4}' | grep -qE "(^|:)$1\$" && ss -lnt | awk '{print $4}' | grep -q "$2:$1"; then OK "porta $1 ouvindo em $2"; else FALTA "porta $1 não ouve em $2"; fi
}
http_get() { python3 - "$1" <<'PY'
import sys, urllib.request
try:
    r = urllib.request.urlopen(sys.argv[1], timeout=5)
    print(r.status); print(r.read().decode('utf-8', 'replace'))
except Exception as e:
    print('ERRO', e)
PY
}

echo "== Máquina: $(hostname) | $(date '+%d/%m/%Y %H:%M:%S') | usuário $(id -un)"

if want rede; then
echo; echo "== N1 §17 rede e nomes"
ip -br -4 a 2>/dev/null | sed 's/^/        /'
ip -4 a show enp0s8 2>/dev/null | grep -q '192.168.100.10/24' && OK "enp0s8 = 192.168.100.10/24" || FALTA "enp0s8 sem 192.168.100.10/24"
ip -4 a show enp0s3 2>/dev/null | grep -q 'inet ' && OK "enp0s3 (NAT) com IPv4" || FALTA "enp0s3 sem IPv4"
ip route show default 2>/dev/null | grep -q 'via 10.0.2.2' && OK "rota padrão via 10.0.2.2" || FALTA "sem rota padrão via 10.0.2.2"
grep -Eq '^192\.168\.100\.10[[:space:]].*site\.empresa\.test' /etc/hosts && OK "/etc/hosts: 192.168.100.10 site/mail" || FALTA "/etc/hosts sem a linha do servidor"
getent hosts site.empresa.test >/dev/null && OK "getent hosts site.empresa.test -> $(getent hosts site.empresa.test | awk '{print $1}')" || FALTA "site.empresa.test não resolve"
getent hosts mail.empresa.test >/dev/null && OK "mail.empresa.test -> $(getent hosts mail.empresa.test | awk '{print $1}')" || FALTA "mail.empresa.test não resolve"
fi

if want apache; then
echo; echo "== N1 §18 Apache e §20 integração com o FTP"
systemctl is-active --quiet apache2 && OK "apache2 ativo" || FALTA "apache2 inativo"
RAIZ=$(grep -RhE '^[[:space:]]*DocumentRoot' /etc/apache2/sites-enabled 2>/dev/null | head -n1 | awk '{print $2}')
INFO "DocumentRoot: ${RAIZ:-<não achado>}"
PAG=$(http_get http://127.0.0.1/)
echo "$PAG" | head -n1 | grep -q '^200' && OK "GET http://127.0.0.1/ -> 200" || FALTA "GET / falhou: $(echo "$PAG" | head -n1)"
echo "$PAG" | grep -q 'href="/arquivos/"' && OK "página tem link /arquivos/" || FALTA "página sem <a href=\"/arquivos/\">"
echo "$PAG" | grep -q 'Arquivos do servidor' && OK "texto 'Arquivos do servidor'" || FALTA "sem o texto 'Arquivos do servidor'"
echo "$PAG" | grep -q 'Correio: mail.empresa.test' && OK "linha 'Correio: mail.empresa.test'" || FALTA "sem 'Correio: mail.empresa.test'"
echo "$PAG" | grep -q 'SMTP: 25 | IMAP: 143 | SSH: 22' && OK "linha 'SMTP: 25 | IMAP: 143 | SSH: 22'" || FALTA "sem 'SMTP: 25 | IMAP: 143 | SSH: 22'"
ls /etc/apache2/mods-enabled 2>/dev/null | grep -q '^autoindex\.load' && OK "módulo autoindex" || FALTA "módulo autoindex desligado"
ls /etc/apache2/mods-enabled 2>/dev/null | grep -q '^alias\.load' && OK "módulo alias" || FALTA "módulo alias desligado"
if [ -r /etc/apache2/conf-enabled/arquivos-n1.conf ]; then
  OK "conf-enabled/arquivos-n1.conf presente"
  grep -q 'Alias /arquivos/ /srv/portal/arquivos/' /etc/apache2/conf-available/arquivos-n1.conf && OK "Alias /arquivos/ -> /srv/portal/arquivos/" || FALTA "Alias esperado não encontrado"
  grep -Eq 'Require ip .*192\.168\.100\.0/24' /etc/apache2/conf-available/arquivos-n1.conf && OK "Require ip 192.168.100.0/24" || FALTA "sem Require ip 192.168.100.0/24"
  grep -Eqi 'pdf|txt|png|jpe?g' /etc/apache2/conf-available/arquivos-n1.conf && OK "filtro de extensões (pdf/txt/png/jpg)" || FALTA "sem filtro de extensões"
else
  FALTA "conf-enabled/arquivos-n1.conf ausente"
fi
sudo -n true 2>/dev/null && INFO "vboxuser tem sudo sem senha (revisar)" || INFO "vboxuser sem sudo sem senha (esperado)"
if id www-data >/dev/null 2>&1; then
  id -nG www-data | tr ' ' '\n' | grep -qx portal && OK "www-data no grupo portal" || FALTA "www-data fora do grupo portal"
  ls /srv/portal/arquivos >/dev/null 2>&1 && true
fi
fi

if want ftp; then
echo; echo "== N1 §19 vsftpd"
systemctl is-active --quiet vsftpd && OK "vsftpd ativo" || FALTA "vsftpd inativo"
getent passwd ftpuser >/dev/null && OK "conta ftpuser" || FALTA "sem conta ftpuser"
getent group portal >/dev/null && OK "grupo portal" || FALTA "sem grupo portal"
perm /srv/portal root:root 755
perm /srv/portal/arquivos ftpuser:portal 2750
V=/etc/vsftpd.conf
conf $V listen YES; conf $V listen_ipv6 NO; conf $V listen_address 192.168.100.10
conf $V anonymous_enable NO; conf $V local_enable YES; conf $V write_enable YES
conf $V local_root /srv/portal; conf $V chroot_local_user YES; conf $V allow_writeable_chroot NO
conf $V local_umask 027; conf $V file_open_mode 0666; conf $V chmod_enable NO
conf $V pasv_enable YES; conf $V port_enable NO; conf $V pasv_min_port 30000; conf $V pasv_max_port 30010
conf $V userlist_enable YES; conf $V userlist_deny NO; conf $V userlist_file /etc/vsftpd.user_list
conf $V pam_service_name vsftpd; conf $V xferlog_enable YES
if [ -r /etc/vsftpd.user_list ]; then
  L=$(grep -vE '^[[:space:]]*(#|$)' /etc/vsftpd.user_list | tr '\n' ' ')
  [ "$L" = "ftpuser " ] && OK "vsftpd.user_list contém só ftpuser" || FALTA "vsftpd.user_list: '$L'"
else FALTA "/etc/vsftpd.user_list ilegível"; fi
porta 21 192.168.100.10
ss -lnt 2>/dev/null | grep -qE ':21[[:space:]]' || true
INFO "arquivos publicados: $(ls /srv/portal/arquivos 2>/dev/null | wc -l)"
fi

if want mail; then
echo; echo "== N1 §21 Postfix e Dovecot"
systemctl is-active --quiet postfix && OK "postfix ativo" || FALTA "postfix inativo"
systemctl is-active --quiet dovecot && OK "dovecot ativo" || FALTA "dovecot inativo"
for u in aluno suporte; do getent passwd $u >/dev/null && OK "conta $u" || FALTA "sem conta $u"; done
for u in aluno suporte; do
  r=$(stat -c '%a %U' /home/$u/Maildir 2>/dev/null)
  [ -n "$r" ] && { [ "${r%% *}" = 700 ] && OK "Maildir de $u modo 700" || FALTA "Maildir de $u: $r"; } || INFO "Maildir de $u: sem acesso para conferir (vboxuser não lê /home/$u)"
done
M=/etc/postfix/main.cf
conf $M myhostname mail.empresa.test; conf $M mydomain empresa.test; conf $M myorigin '$mydomain'
conf $M inet_interfaces 127.0.0.1,192.168.100.10; conf $M inet_protocols ipv4
conf $M mydestination '$myhostname, localhost.$mydomain, localhost, $mydomain'
conf $M home_mailbox Maildir/
conf $M smtpd_relay_restrictions reject_unauth_destination
for k in myhostname mydomain myorigin inet_interfaces inet_protocols mydestination home_mailbox smtpd_relay_restrictions; do dups $M $k; done
grep -q '^smtpd_client_restrictions' $M && OK "smtpd_client_restrictions definido: $(val $M smtpd_client_restrictions)" || FALTA "smtpd_client_restrictions ausente"
[ -r /etc/postfix/clientes-n1 ] && OK "/etc/postfix/clientes-n1 existe" || FALTA "/etc/postfix/clientes-n1 ausente ou ilegível"
D=/etc/dovecot/conf.d/99-laboratorio.conf
if [ -r $D ]; then
  OK "99-laboratorio.conf presente"
  grep -Eq '^[[:space:]]*protocols[[:space:]]*=[[:space:]]*imap' $D && OK "protocols = imap" || FALTA "protocols diferente de imap"
  grep -Eq '^[[:space:]]*listen[[:space:]]*=.*192\.168\.100\.10' $D && OK "listen inclui 192.168.100.10" || FALTA "listen sem 192.168.100.10"
  grep -Eq 'auth_allow_cleartext[[:space:]]*=[[:space:]]*yes' $D && OK "auth_allow_cleartext = yes" || FALTA "auth_allow_cleartext ausente"
  grep -Eq '^[[:space:]]*ssl[[:space:]]*=[[:space:]]*no' $D && OK "ssl = no" || FALTA "ssl diferente de no"
else FALTA "$D ausente ou ilegível"; fi
porta 25 192.168.100.10
porta 143 192.168.100.10
fi

if want ssh; then
echo; echo "== N1 §22 SSH"
systemctl is-active --quiet ssh && OK "ssh ativo" || FALTA "ssh inativo"
id administrador >/dev/null 2>&1 && OK "usuário administrador: grupos $(id -nG administrador | tr ' ' ',')" || FALTA "sem usuário administrador"
id -nG administrador 2>/dev/null | tr ' ' '\n' | grep -qx sudo && OK "administrador no grupo sudo" || FALTA "administrador fora do grupo sudo"
for u in ftpuser aluno suporte; do id -nG $u 2>/dev/null | tr ' ' '\n' | grep -qx sudo && FALTA "$u tem sudo (N1 proíbe)" || OK "$u sem sudo"; done
S=/etc/ssh/sshd_config.d/00-n1.conf
if [ -r $S ]; then
  OK "00-n1.conf presente"
  grep -Eq '^PermitRootLogin[[:space:]]+no' $S && OK "PermitRootLogin no" || FALTA "PermitRootLogin não é no"
  grep -Eq '^PubkeyAuthentication[[:space:]]+yes' $S && OK "PubkeyAuthentication yes" || FALTA "PubkeyAuthentication não é yes"
  grep -Eq '^AllowUsers[[:space:]]+' $S && INFO "AllowUsers: $(grep -E '^AllowUsers' $S | sed 's/AllowUsers //')" || FALTA "sem AllowUsers"
else FALTA "$S ausente ou ilegível"; fi
porta 22 0.0.0.0
fi

if want persist; then
echo; echo "== N1 §25 persistência e serviços extras"
for s in apache2 vsftpd postfix dovecot ssh console named kea-dhcp4-server; do
  e=$(systemctl is-enabled $s 2>&1 | head -n1); a=$(systemctl is-active $s 2>&1 | head -n1)
  [ "$e" = enabled ] && [ "$a" = active ] && OK "$s: enabled/active" || FALTA "$s: $e/$a"
done
INFO "arquivos de rede persistentes:"; ls /etc/netplan /etc/network/interfaces.d 2>/dev/null | sed 's/^/        /'
grep -hE '192\.168\.100\.10' /etc/netplan/*.yaml /etc/network/interfaces /etc/network/interfaces.d/* 2>/dev/null | head -n3 | sed 's/^/        /'
INFO "tempo ligado: $(uptime -p)"
fi

if want console; then
echo; echo "== N2 console (lado servidor)"
CD=$(systemctl show console -p WorkingDirectory --value 2>/dev/null)
CU=$(systemctl show console -p User --value 2>/dev/null)
INFO "console.service: usuário '${CU:-?}', diretório '${CD:-?}'"
if [ -z "$CU" ]; then CU=$(ps -eo user=,args= 2>/dev/null | grep 'manage.py runserver' | grep -v grep | awk '{print $1}' | head -n1); fi
if [ -z "$CU" ]; then INFO "dono do processo do console não identificado"
elif [ "$CU" = root ]; then FALTA "console roda como root (N2 proíbe)"
else OK "console roda como $CU (não é root)"; fi
systemctl show console -p ExecStart --value 2>/dev/null | grep -o 'runserver [^ ;]*' | head -n1 | sed 's/^/        /'
for p in 8000; do ss -lnt | grep -q ":$p " && OK "porta $p ouvindo" || FALTA "porta $p fechada"; done
ST=$(find "${CD:-$HOME/console}" -maxdepth 2 -name settings.py 2>/dev/null | head -n1)
if [ -n "$ST" ]; then
  INFO "settings: $ST"
  grep -Eq '^DEBUG[[:space:]]*=[[:space:]]*True' "$ST" && FALTA "DEBUG=True" || OK "DEBUG desligado"
  grep -Eq 'SESSION_COOKIE_AGE|SESSION_EXPIRE' "$ST" && OK "expiração de sessão configurada" || INFO "sem SESSION_COOKIE_AGE explícito (padrão do Django: 2 semanas)"
  grep -Eq 'SESSION_COOKIE_SECURE|CSRF_COOKIE_SECURE' "$ST" && OK "cookies seguros configurados" || INFO "sem *_COOKIE_SECURE (console em HTTP)"
  grep -Eq 'PBKDF2|Argon2|BCrypt' "$ST" && INFO "hasher explícito" || OK "hasher padrão do Django (PBKDF2)"
fi
V=$(find "${CD:-$HOME/console}" -maxdepth 2 -name views.py 2>/dev/null | head -n1)
if [ -n "$V" ]; then
  INFO "views.py: $(wc -l < "$V") linhas"
  n=$(grep -cE "shell[[:space:]]*=[[:space:]]*True" "$V"); [ "$n" -gt 0 ] && FALTA "shell=True em $n ponto(s) de views.py" || OK "sem shell=True em views.py"
  n=$(grep -cE "(PASSWORD|SENHA|passwd|password)[A-Za-z_]*[[:space:]]*=[[:space:]]*['\"][^'\"]+['\"]" "$V"); [ "$n" -gt 0 ] && FALTA "$n atribuição(ões) de senha literal em views.py (valores não exibidos)" || OK "sem senha literal em views.py"
  grep -qE "api_logs|def api_logs" "$V" && OK "endpoint de logs presente" || INFO "api_logs não encontrado em views.py"
  grep -cE "log_audit|Auditoria|AuditLog|auditoria" "$V" | awk '{ if ($1>0) print "[INFO]  referências a auditoria em views.py: "$1; else print "[FALTA] nenhuma referência a auditoria persistente em views.py (Parte 2)" }'
fi
DB=$(find "${CD:-$HOME/console}" -maxdepth 2 -name db.sqlite3 2>/dev/null | head -n1)
if [ -n "$DB" ]; then
  python3 - "$DB" <<'PY'
import sqlite3, sys
c = sqlite3.connect('file:%s?mode=ro' % sys.argv[1], uri=True)
tabs = [r[0] for r in c.execute("select name from sqlite_master where type='table' order by 1")]
print('[INFO]  tabelas do banco:', ', '.join(tabs))
try:
    for u, f in c.execute("select u.username, p.funcao from auth_user u left join painel_perfilusuario p on p.user_id=u.id order by u.id"):
        print('[INFO]  usuário', u, '->', f)
except Exception as e:
    print('[INFO]  não li perfis:', e)
print('[INFO]  tabela de auditoria:', 'sim' if any('audit' in t.lower() for t in tabs) else 'não')
PY
fi
fi

echo; echo "== Resumo: OK=$ok FALTA=$falta INFO=$info"
