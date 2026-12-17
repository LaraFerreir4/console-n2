# Compila a documentação no Windows (MiKTeX ou TeX Live). Requer xelatex e latexmk no PATH.
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
if (-not (Get-Command xelatex -ErrorAction SilentlyContinue)) { throw 'xelatex não encontrado no PATH' }
if (Get-Command dot -ErrorAction SilentlyContinue) {
  Get-ChildItem diagramas\fontes\d*.dot | ForEach-Object {
    dot -Tpdf $_.FullName -o ("diagramas\exportados\" + $_.BaseName + ".pdf")
  }
}
python scripts/gerar-inventario-tex.py
latexmk -r latexmkrc main.tex
Copy-Item main.pdf Console-N2-Documentacao-Oficial.pdf -Force
python scripts\verificar-documentacao.py
