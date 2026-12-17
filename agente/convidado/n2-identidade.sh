#!/bin/bash
# n2-identidade: personaliza um clone na primeira inicializacao (roda como root DENTRO do convidado).
# Le as propriedades /N2/* que o console grava no clone (hostname, instance-id) pelo agente do VirtualBox,
# ajusta o nome da maquina, refaz as chaves de host do SSH e o machine-id, e grava uma marca para nao repetir.
# Requer as Guest Additions (VBoxControl). Instalar na imagem-base BASE-LINUX-v1 ANTES de clonar:
#   install -m 0755 n2-identidade.sh /usr/local/sbin/n2-identidade
#   install -m 0644 n2-identidade.service /etc/systemd/system/ && systemctl enable n2-identidade.service
# Variaveis so para teste: N2_MARCA (arquivo da marca), N2_ETC (raiz de /etc).
set -eu
MARCA=${N2_MARCA:-/var/lib/n2-identidade}
ETC=${N2_ETC:-/etc}

command -v VBoxControl >/dev/null 2>&1 || { echo "n2-identidade: VBoxControl ausente (Guest Additions); nada feito"; exit 0; }

prop() { VBoxControl --nologo guestproperty get "$1" 2>/dev/null | sed -n 's/^Value: //p'; }

ID=$(prop /N2/instance-id)
HN=$(prop /N2/hostname)
[ -n "$ID" ] && [ -n "$HN" ] || { echo "n2-identidade: propriedades /N2/* ausentes; nada feito"; exit 0; }
printf '%s' "$HN" | grep -Eq '^[a-z0-9][a-z0-9-]{0,61}$' || { echo "n2-identidade: hostname invalido"; exit 1; }
[ "$(cat "$MARCA" 2>/dev/null || true)" = "$ID" ] && { echo "n2-identidade: instancia $ID ja personalizada"; exit 0; }

hostnamectl set-hostname "$HN"
if grep -q '^127\.0\.1\.1' "$ETC/hosts" 2>/dev/null; then
  sed -i "s/^127\.0\.1\.1.*/127.0.1.1 $HN/" "$ETC/hosts"
else
  echo "127.0.1.1 $HN" >> "$ETC/hosts"
fi
rm -f "$ETC"/ssh/ssh_host_*
ssh-keygen -A
: > "$ETC/machine-id"
systemd-machine-id-setup 2>/dev/null || true
systemctl restart ssh 2>/dev/null || systemctl restart sshd 2>/dev/null || true
mkdir -p "$(dirname "$MARCA")"
printf '%s' "$ID" > "$MARCA"
echo "n2-identidade: instancia $ID personalizada como $HN"
