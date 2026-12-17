## Documentação acadêmica e técnica oficial

A documentação oficial do Console N2 (LaTeX, abnTeX2, ABNT NBR 14724 e normalização do IFCE) está em [`docs/documentacao-oficial/`](docs/documentacao-oficial/). O PDF final é [`Console-N2-Documentacao-Oficial.pdf`](docs/documentacao-oficial/Console-N2-Documentacao-Oficial.pdf), com no máximo 67 páginas.

- Para recompilar: `make` na pasta da documentação (XeLaTeX, latexmk e BibTeX). Detalhes em `docs/documentacao-oficial/README.md`.
- Para conferir: `make verificar` (capítulos, figuras, referências cruzadas, citações, evidências, segredos e número de páginas).
- Evidências: `docs/documentacao-oficial/evidencias/inventario.csv`. As capturas de tela de 15/12/2026 são da versão de validação (histórica); as saídas de teste de 16 e 17/12/2026 são da versão final.
- O documento separa o que foi implementado, testado, histórico e não verificado, e lista as limitações conhecidas (HTTPS, fila de tarefas, laboratório virtual sem desktop remoto comprovado, criação de contas Linux pelo auxiliar sem teste ao vivo depois de remover as regras antigas de `sudo` em 17/12/2026).
