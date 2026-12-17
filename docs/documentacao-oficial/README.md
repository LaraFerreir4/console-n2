# Documentação acadêmica e técnica oficial do Console N2

Documentação em LaTeX (abnTeX2, ABNT NBR 14724, IFCE) do projeto Console N2, da disciplina de Redes de Computadores II, Bacharelado em Engenharia de Software, IFCE, Campus Acopiara. O PDF final é `Console-N2-Documentacao-Oficial.pdf` (limite de 67 páginas).

## O que o documento contém

Pré-textuais (capa, folha de rosto, resumo, abstract, listas, sumário), 11 capítulos, referências, três apêndices e dois anexos. Cada afirmação sobre o sistema tem uma classe: requisito, implementado, testado, histórico ou não verificado (Tabela 1 do documento). O que não foi executado aparece como tal.

## Compilar

Requer TeX Live com XeLaTeX (LuaLaTeX não é usado), `latexmk`, BibTeX e Graphviz (`dot`, só para refazer os diagramas).

```
make            # compila e copia main.pdf para Console-N2-Documentacao-Oficial.pdf
make verificar  # estrutura, referências, citações, evidências, segredos, páginas
make limpar     # remove temporários
```

Também há `scripts/compilar.sh` (Linux/macOS) e `scripts/compilar.ps1` (Windows). Um TeX Live completo já traz o abnTeX2. Se o ambiente não tiver o pacote de Babel em português compatível, `make abntex2` baixa o abnTeX2 de https://github.com/abntex/abntex2 para `abntex2-local/` e aplica um ajuste de uma linha; o `latexmkrc` usa essa pasta quando ela existe (ou a indicada em `ABNTEX2_LOCAL`).

## Estrutura

| Pasta | Conteúdo |
|---|---|
| `main.tex`, `latexmkrc`, `Makefile` | documento principal e compilação |
| `configuracoes/` | dados (autoria, instituição), preâmbulo, macros de resultados dependentes de teste ao vivo |
| `pre-textuais/` | capa, folha de rosto, resumo/abstract, listas |
| `capitulos/` | `cap01` a `cap11` |
| `apendices/`, `anexos/` | apêndices (inventário, ADRs, comandos) e anexos |
| `diagramas/fontes/`, `diagramas/exportados/` | fontes Graphviz (`.dot`) e PDFs exportados |
| `figuras/historico/` | 32 capturas de 15/12/2026, da versão de validação, mais recortes |
| `evidencias/` | `inventario.csv`, `README.md` e `testes/` (saídas dos roteiros de 16 e 17/12/2026) |
| `scripts/` | compilação, geração do inventário em LaTeX e verificação |
| `referencias.bib` | referências |

## Regras seguidas

- Nenhum comportamento do repositório é alterado por esta documentação. Nada é enviado ao repositório remoto sem autorização expressa; nenhuma tag é criada ou movida.
- Nenhuma senha, chave, token, PCAP ou log bruto entra no documento. Saídas de teste foram conferidas antes de serem copiadas.
- Capturas de tela são reais e nunca recriadas. As de 15/12/2026 são históricas (interface anterior). Não há capturas da interface final; elas entram quando a autora publicar no GitHub e fizer o commit.

## Como atualizar depois dos testes ao vivo

Os resultados que dependem de execução no Debian ficam em `configuracoes/resultados-vivos.tex` (macros `\rv...`). Em 17/12/2026 foram executados `s010` (instalação do auxiliar), `j030`, `j020`, `j021`, `j031`, `s020` (remoção das regras antigas de sudo), `j032`, `j033`, `j034` e, a partir do Ubuntu, `j040` a `j045` (DNS e DHCP). Ainda estão sem teste ao vivo na versão final: liberação e obtenção forçadas de concessão DHCP no Ubuntu, conflito de reserva ao vivo, ciclo de VM do laboratório, HTTPS e criação de contas Linux pelo auxiliar. Depois de executar cada um, troque o texto da macro correspondente, atualize as Tabelas 20 a 22 (Capítulo 10) e a lista de limitações (Capítulo 11), copie a saída para `evidencias/testes/`, acrescente a linha em `evidencias/inventario.csv`, rode `python3 scripts/gerar-inventario-tex.py` e recompile com `make`. Confira com `make verificar`.

## Itens temporários do laboratório

O encaminhamento de porta 2222 do VirtualBox e a chave `console-n2-lab` em `authorized_keys` foram criados só para os testes e contrariam a condição de acesso da N1. O agendamento diário de backup às 02:00 (crontab do `vboxuser`) também ficou ativo depois do teste e foi mantido por decisão da autora; não faz parte da limpeza. As regras antigas de sudo removidas pelo `s020` estão em `/var/lib/console-n2/sudoers-antigo-*` (o `s021` devolve). Remova ao final (`sed -i '/console-n2-lab/d' ~/.ssh/authorized_keys` no Debian, e a regra de porta nas configurações da VM).
