#!/usr/bin/env python3
"""Gera os diagramas de processo em 'serpentina' (linhas alternadas), mais legíveis em página A4.
Uso: python3 gerar.py   (escreve os .dot desta pasta; depois rode: dot -Tpdf x.dot -o ../exportados/x.pdf)"""
CAB = '''digraph G { rankdir=TB; bgcolor="white"; nodesep=0.35; ranksep=0.5;
 node [shape=box, style="rounded,filled", fillcolor="#EAF2F3", color="#4A6572", fontname="Helvetica", fontsize=12, margin="0.14,0.09", width=1.5];
 edge [fontname="Helvetica", fontsize=11, color="#4A6572", penwidth=1.4];
'''
COR = {"destaque": 'fillcolor="#0E7C86", fontcolor="white"', "ambar": 'fillcolor="#F2A93B"', "erro": 'fillcolor="#F2C9C0"', "": ""}

def serpentina(nome, nos, por_linha, extras=""):
    """nos: lista de (id, rotulo, estilo). Linhas pares vão da esquerda para a direita; as ímpares, ao contrário."""
    s = CAB
    for i, (nid, rot, est) in enumerate(nos):
        s += ' %s [label="%s" %s];\n' % (nid, rot.replace('"', "'"), COR[est])
    linhas = [nos[i:i + por_linha] for i in range(0, len(nos), por_linha)]
    for k, lin in enumerate(linhas):
        ids = [n[0] for n in lin]
        s += ' { rank=same; %s }\n' % "; ".join(ids)
        for a, b in zip(ids, ids[1:]):
            s += ' %s -> %s%s;\n' % ((a, b, "") if k % 2 == 0 else (b, a, " [dir=back]"))
        if k + 1 < len(linhas):
            s += ' %s -> %s;\n' % (ids[-1], linhas[k + 1][0][0])
    s += extras + "}\n"
    open(nome + ".dot", "w", encoding="utf-8").write(s)

serpentina("d08-execucao", [
    ("s1", "1 · Formulário\\n(campos autorizados)", ""), ("s2", "2 · Autorização\\ne validação", ""),
    ("s3", "3 · Snapshot da\\nconfiguração atual", ""), ("s4", "4 · Validador do serviço\\n(named-checkzone,\\nkea-dhcp4 -t)", ""),
    ("s5", "5 · Aplicação\\n(rndc reload ou\\nrestart pelo helper)", "ambar"), ("s6", "6 · Verificação\\nposterior", ""),
    ("s7", "7 · Evento de\\nauditoria", "destaque"),
    ("r", "Recusa: a versão\\nválida é mantida", "erro")],
    4, ' s4 -> r [style=dashed, label=" inválida"];\n s2 -> r [style=dashed, constraint=false];\n')
