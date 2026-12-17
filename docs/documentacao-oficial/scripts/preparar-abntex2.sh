#!/bin/sh
# Prepara uma cópia local do abnTeX2 para ambientes sem o pacote ou sem Babel em português.
# Em uma instalação completa do TeX Live (texlive-publishers) este passo NÃO é necessário.
# O arquivo patchado fica só em 'abntex2-local/' (ignorado pelo Git); nada é redistribuído.
set -e
cd "$(dirname "$0")/.."
if [ -d abntex2-local ]; then echo "abntex2-local já existe"; exit 0; fi
tmp=$(mktemp -d)
git clone --depth 1 https://github.com/abntex/abntex2.git "$tmp/abntex2"
mkdir -p abntex2-local
cp "$tmp"/abntex2/tex/latex/abntex2/*.cls "$tmp"/abntex2/tex/latex/abntex2/*.sty abntex2-local/
cp "$tmp"/abntex2/bibtex/bst/abntex2/*.bst abntex2-local/
cp "$tmp"/abntex2/bibtex/bib/abntex2/*.bib abntex2-local/
# Ajuste para Babel moderno (idioma 'brazilian' em vez do pacote babel-portuges):
sed -i 's/\\RequirePackage\[brazil\]{babel}/\\RequirePackage[english,main=brazilian,provide=*]{babel}/; s/\\addto\\captionsbrazil{/\\addto\\captionsbrazilian{/' abntex2-local/abntex2.cls
rm -rf "$tmp"
echo "abntex2-local pronto."
