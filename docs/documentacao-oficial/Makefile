# Uso: make            -> compila o PDF final
#      make verificar  -> executa o verificador (estrutura, referências, segredos, páginas)
#      make limpar     -> remove arquivos temporários da compilação
PDF = Console-N2-Documentacao-Oficial.pdf
.PHONY: all pdf verificar limpar abntex2
all: pdf
abntex2:
	sh scripts/preparar-abntex2.sh
pdf:
	python3 scripts/gerar-inventario-tex.py
	latexmk -r latexmkrc main.tex
	cp main.pdf $(PDF)
verificar:
	python3 scripts/verificar-documentacao.py
limpar:
	latexmk -C -r latexmkrc main.tex; rm -f main.pdf main.bbl main.run.xml
