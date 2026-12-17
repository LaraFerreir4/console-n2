#!/bin/sh
# Compila a documentação em Linux/macOS. Requer: xelatex, latexmk, bibtex, graphviz (só para regerar diagramas).
set -e
cd "$(dirname "$0")/.."
command -v xelatex >/dev/null || { echo "xelatex não encontrado"; exit 1; }
# Se o abntex2 do sistema não compilar, rode antes: sh scripts/preparar-abntex2.sh
if ! kpsewhich abntex2.cls >/dev/null 2>&1 && [ ! -d abntex2-local ]; then sh scripts/preparar-abntex2.sh; fi
if command -v dot >/dev/null; then
  for f in diagramas/fontes/d*.dot; do dot -Tpdf "$f" -o "diagramas/exportados/$(basename "${f%.dot}").pdf"; done
fi
python3 scripts/gerar-inventario-tex.py
latexmk -r latexmkrc main.tex
cp main.pdf Console-N2-Documentacao-Oficial.pdf
python3 scripts/verificar-documentacao.py
