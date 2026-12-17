# Registro de progresso da documentação

Atualizado em 17/12/2026, 13:15.

## Feito
- Levantamento: três enunciados (N1, N2 Parte 1, projeto final), código do console v3 e, depois, v8, capturas de 15/12/2026 e saídas dos testes no Debian.
- Estrutura LaTeX (abnTeX2, XeLaTeX), 13 diagramas Graphviz, 11 capítulos, resumo e abstract, listas, 3 apêndices, 2 anexos, 31 referências.
- Testes no Debian em 16/12 (j011, j013, j023 a j026) e em 17/12 (j030, s010, j020, j021, j031, s020, j032, j033, j034) e, a partir do Ubuntu, DNS e DHCP (j040 a j045). Em 17/12, entre 09:18 e 10:12, mais oito saídas e um diagnóstico (EV-T23 a EV-T31): defeito e reparo da alteração de reserva DHCP, RDP a partir do Ubuntu, laboratório em segundo plano com admissão, concessão dinâmica e troca para o console v8 (120 testes). 63 evidências inventariadas.
- Auxiliar `console-privop` instalado às 01:07; regras antigas de `sudo` removidas às 01:28 (cópia em `/var/lib/console-n2/sudoers-antigo-*`); serviços, SSH e backup repetidos depois, com o mesmo resultado.
- Script de verificação e relatório (`RELATORIO-VERIFICACAO.md`).

## Pendente
1. Testes ao vivo que não rodaram na versão final: liberação e obtenção forçadas de concessão DHCP no Ubuntu (pede `sudo` no Ubuntu), ligar, desligar e destruir VM do laboratório pela tela, HTTPS (`s030`), criação de contas Linux pelo auxiliar e implantação a partir de um clone limpo. Sem prova ao vivo: consumo por VM com o agente 4b e a causa de uma concessão do Ubuntu aparecer como expirada na tela DHCP.
2. Capturas da interface final: ficam para o momento da publicação no GitHub e do commit, feitas com a sessão da autora (a documentação não recria capturas).
3. Repositório remoto: URL https://github.com/LaraFerreir4/console-n2, commit `bb3f9d2` verificado (branch `main`). A tag de entrega ainda não existe.
4. Limpeza ao final: encaminhamento de porta 2222, chave `console-n2-lab`, instância `lab-teste02` (só com permissão), arquivos `views.py.save*` em `~/console/painel`. O agendamento diário de backup às 02:00 fica ativo, por decisão da autora.

## Não feito, por regra
- Nenhuma tag criada ou movida. Commit e envio só com a autorização da autora, e sem forçar a substituição do histórico.
