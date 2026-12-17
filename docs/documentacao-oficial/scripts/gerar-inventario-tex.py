#!/usr/bin/env python3
"""Gera apendices/inventario-gerado.tex a partir de evidencias/inventario.csv."""
import csv, pathlib, re
raiz = pathlib.Path(__file__).resolve().parent.parent
def esc(s):
    for a, b in [("\\", "\\textbackslash{}"), ("&", "\\&"), ("%", "\\%"), ("#", "\\#"), ("_", "\\_"), ("$", "\\$"), ("{", "\\{"), ("}", "\\}"), ("~", "\\textasciitilde{}"), ("^", "\\^{}")]:
        s = s.replace(a, b)
    return s
linhas = list(csv.DictReader(open(raiz / "evidencias" / "inventario.csv", encoding="utf-8")))
out = ["{\\scriptsize", "\\begin{longtable}{@{}l l p{9.2cm} l@{}}",
       "\\caption{Inventário de evidências}\\label{tab:inventario}\\\\", "\\toprule",
       "ID & Classe & Descrição & Data \\\\ \\midrule \\endfirsthead",
       "\\toprule ID & Classe & Descrição & Data \\\\ \\midrule \\endhead", "\\bottomrule \\endlastfoot"]
for r in linhas:
    d = r["descricao"]
    if len(d) > 118:
        d = d[:115].rsplit(" ", 1)[0] + "..."
    out.append(f"{esc(r['id'])} & {esc(r['classificacao'])} & {esc(d)} & {esc(r['data'])} \\\\")
out += ["\\end{longtable}}"]
(raiz / "apendices" / "inventario-gerado.tex").write_text("\n".join(out) + "\n", encoding="utf-8")
print(len(linhas), "evidências")
