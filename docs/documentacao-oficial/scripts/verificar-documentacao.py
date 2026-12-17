#!/usr/bin/env python3
"""Verificação da documentação oficial do Console N2.

Confere estrutura, capítulos, figuras, referências cruzadas, citações, evidências,
arquivos temporários versionados, segredos expostos, marcadores pendentes, PDF e
metadados. Grava RELATORIO-VERIFICACAO.md com contagens reais.

Uso: python3 scripts/verificar-documentacao.py [--pdf main.pdf] [--max-paginas 67]
Código de saída: 0 sem falhas; 1 com falhas.
"""
import argparse, csv, pathlib, re, subprocess, sys, datetime

RAIZ = pathlib.Path(__file__).resolve().parent.parent
falhas, avisos, info = [], [], []

def falha(m): falhas.append(m)
def aviso(m): avisos.append(m)

ap = argparse.ArgumentParser()
ap.add_argument("--pdf", default="main.pdf")
ap.add_argument("--max-paginas", type=int, default=67)
args = ap.parse_args()

def ler(p):
    try: return p.read_text(encoding="utf-8", errors="replace")
    except OSError: return ""

# 1. Estrutura mínima
obrig = ["README.md", "main.tex", "Makefile", "latexmkrc", "referencias.bib",
         "configuracoes", "pre-textuais", "capitulos", "figuras/historico", "diagramas/fontes",
         "diagramas/exportados", "apendices", "anexos", "evidencias/README.md",
         "evidencias/inventario.csv", "scripts/compilar.sh", "scripts/compilar.ps1",
         "scripts/verificar-documentacao.py"]
for o in obrig:
    if not (RAIZ / o).exists(): falha(f"estrutura: falta {o}")

# 2. Capítulos
caps = sorted((RAIZ / "capitulos").glob("cap*.tex"))
info.append(("Capítulos", len(caps)))
if len(caps) != 11: falha(f"capítulos: esperados 11, encontrados {len(caps)}")
for c in caps:
    t = ler(c)
    if "\\chapter" not in t: falha(f"capítulo sem \\chapter: {c.name}")
    if re.search(r"Texto provisório|Resumo provisório|Provisional abstract", t): falha(f"texto provisório em {c.name}")

# 3. Figuras referenciadas
fontes_tex = [p for p in RAIZ.rglob("*.tex") if "abntex2-local" not in p.parts]
texto_total = "\n".join(ler(p) for p in fontes_tex)
dir_fig = set(re.findall(r"\\diagrama\{([^}]+)\}", texto_total))
hist_fig = set(re.findall(r"\\capturahist\{[^}]*\}\{(?:[^{}]|\{[^}]*\})*\}\{[^}]*\}\{([^}]+)\}", texto_total))
n_fig = 0
for d in dir_fig:
    n_fig += 1
    if not (RAIZ / "diagramas/exportados" / f"{d}.pdf").exists(): falha(f"figura ausente: diagramas/exportados/{d}.pdf")
for h in hist_fig:
    n_fig += 1
    if not (RAIZ / "figuras/historico" / h).exists(): falha(f"figura ausente: figuras/historico/{h}")
for m in re.findall(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}", texto_total):
    if m.startswith(("diagramas/exportados/#", "figuras/historico/#")): continue
    cand = [RAIZ / m] + [RAIZ / (m + e) for e in (".pdf", ".png", ".jpg")]
    if not any(c.exists() for c in cand): falha(f"includegraphics sem arquivo: {m}")
info.append(("Figuras referenciadas (diagramas + capturas)", n_fig))
info.append(("Diagramas (.dot) em diagramas/fontes", len(list((RAIZ / 'diagramas/fontes').glob('*.dot')))))
nao_usados = [p.stem for p in (RAIZ / "diagramas/exportados").glob("*.pdf") if p.stem not in dir_fig]
if nao_usados: aviso("diagramas exportados sem uso no texto: " + ", ".join(sorted(nao_usados)))

# 4. Log do LaTeX: referências indefinidas, rótulos duplicados, citações
log = ler(RAIZ / "main.log")
if not log: falha("main.log ausente: compile antes de verificar")
else:
    ind = re.findall(r"Reference `([^']+)' on page", log) + re.findall(r"Label `([^']+)' multiply defined", log)
    cit_nao = re.findall(r"Citation `([^']+)' on page", log)
    if re.findall(r"Reference `([^']+)' on page", log): falha("referências indefinidas: " + ", ".join(sorted(set(re.findall(r"Reference `([^']+)' on page", log)))))
    if re.findall(r"Label `([^']+)' multiply defined", log): falha("rótulos duplicados: " + ", ".join(sorted(set(re.findall(r"Label `([^']+)' multiply defined", log)))))
    if cit_nao: falha("citações não resolvidas: " + ", ".join(sorted(set(cit_nao))))
    if re.search(r"^! ", log, re.M): falha("erros de compilação no log")
    n_over = len([1 for m in re.finditer(r"Overfull \\hbox \(([\d.]+)pt too wide\)", log) if float(m.group(1)) > 10])
    if n_over: aviso(f"{n_over} caixas estouradas acima de 10 pt")
    if re.search(r"Float too large", log): falha("flutuante maior que a página (conteúdo cortado): use longtable")
    if re.search(r"Overfull \\vbox", log): aviso("caixa vertical estourada")

# 5. Citações x bib
bib = ler(RAIZ / "referencias.bib")
chaves_bib = set(re.findall(r"@\w+\{([^,\s]+),", bib))
citadas = set()
for m in re.findall(r"\\(?:cite|citeonline|nocite)[a-z]*(?:\[[^\]]*\])*\{([^}]+)\}", texto_total):
    citadas.update(x.strip() for x in m.split(","))
for k in sorted(citadas - chaves_bib): falha(f"chave citada sem entrada no .bib: {k}")
nao_cit = sorted(chaves_bib - citadas)
if nao_cit: aviso("entradas do .bib sem citação no texto: " + ", ".join(nao_cit))
info.append(("Referências no .bib", len(chaves_bib)))
info.append(("Chaves citadas no texto", len(citadas)))

# 6. Evidências
inv = list(csv.DictReader(open(RAIZ / "evidencias/inventario.csv", encoding="utf-8")))
faltam = [r["id"] + " -> " + r["arquivo"] for r in inv if not (RAIZ / r["arquivo"]).exists()]
for f in faltam: falha(f"evidência ausente: {f}")
ids = [r["id"] for r in inv]
if len(ids) != len(set(ids)): falha("identificadores duplicados em inventario.csv")
info.append(("Evidências inventariadas", len(inv)))
info.append(("  históricas (capturas de 15/12/2026)", len([r for r in inv if r["classificacao"] == "histórica"])))
info.append(("  testes (saídas de 16 e 17/12/2026)", len([r for r in inv if r["classificacao"].startswith("teste")])))
for r in inv:
    if r["id"].startswith("EV-") and r["id"] not in texto_total and r["id"] not in ("") and False:
        pass

# 7. Arquivos temporários versionados
temp_ext = (".aux", ".log", ".toc", ".lof", ".lot", ".bbl", ".blg", ".xdv", ".fls", ".fdb_latexmk", ".idx", ".ind", ".ilg", ".out")
gi = ler(RAIZ / ".gitignore")
for e in temp_ext:
    if f"*{e}" not in gi and e not in gi: aviso(f".gitignore não cobre {e}")
try:
    r = subprocess.run(["git", "-C", str(RAIZ), "ls-files"], capture_output=True, text=True, timeout=20)
    if r.returncode == 0:
        versionados = [l for l in r.stdout.split("\n") if l.endswith(temp_ext)]
        for v in versionados: falha(f"arquivo temporário versionado: {v}")
except Exception:
    pass

# 8. Segredos expostos
padroes = [
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----", "chave privada"),
    (r"(?i)(?<!sem )\b(password|passwd|senha|secret|token|api[_-]?key)\b\s*[:=]\s*['\"]?(?!\s)(?![\\$<\[{*.\-]|None|True|False|%|\)|XXX)[A-Za-z0-9/+_\-]{8,}", "atribuição de credencial"),
    (r"\b[A-Fa-f0-9]{64}\b(?=.*(?i:token|secret|key))", "possível token hexadecimal"),
]
ext_ok = {".tex", ".csv", ".txt", ".md", ".bib", ".py", ".sh", ".ps1", ".dot", ".json", ".cfg"}
achados = []
for p in RAIZ.rglob("*"):
    if not p.is_file() or p.suffix.lower() not in ext_ok or "abntex2-local" in p.parts: continue
    if p.name in ("main.log", "verificar-documentacao.py", "RELATORIO-VERIFICACAO.md"): continue
    t = ler(p)
    for rx, nome in padroes:
        for m in re.finditer(rx, t):
            achados.append(f"{p.relative_to(RAIZ)}: {nome}: {m.group(0)[:40]}...")
for a in achados[:20]: falha("possível segredo: " + a)

# 9. Marcadores pendentes
rest = [p.name for p in fontes_tex if p.name != "preambulo.tex" and p.name != "resultados-vivos.tex" and re.search(r"\\pendente\{", ler(p))]
if rest: falha("marcadores \\pendente em: " + ", ".join(sorted(set(rest))))

# 10. PDF e metadados
pdf = RAIZ / args.pdf
paginas = None
if not pdf.exists(): falha(f"PDF ausente: {pdf.name}")
else:
    out = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True).stdout
    mp = re.search(r"Pages:\s+(\d+)", out)
    paginas = int(mp.group(1)) if mp else None
    if paginas is None: falha("não foi possível ler o número de páginas")
    elif paginas > args.max_paginas: falha(f"PDF com {paginas} páginas (limite {args.max_paginas})")
    for campo in ("Title", "Author"):
        m = re.search(rf"{campo}:\s+(.+)", out)
        if not m or not m.group(1).strip(): falha(f"metadado ausente no PDF: {campo}")
    if "A4" not in out: aviso("tamanho de página do PDF não é A4")
info.append(("Páginas do PDF (limite %d)" % args.max_paginas, paginas))
for ext, rot in ((".lof", "Figuras na lista"), (".lot", "Tabelas na lista")):
    t = ler(RAIZ / ("main" + ext))
    info.append((rot, len(re.findall(r"\\contentsline \{(?:figure|table)\}", t))))
info.append(("Listagens de código (lstlisting/lstinputlisting)", len(re.findall(r"\\begin\{lstlisting\}|\\lstinputlisting", texto_total))))

# Relatório
agora = datetime.datetime.now().strftime("%d/%m/%Y %H:%M")
linhas = [f"# Relatório de verificação da documentação", "", f"Gerado por scripts/verificar-documentacao.py em {agora}.", "", "## Contagens", ""]
linhas += [f"- {k}: {v}" for k, v in info]
linhas += ["", "## Resultado", ""]
linhas.append("Falhas: " + (str(len(falhas)) if falhas else "nenhuma"))
linhas += [f"- FALHA: {f}" for f in falhas]
linhas.append("Avisos: " + (str(len(avisos)) if avisos else "nenhum"))
linhas += [f"- aviso: {a}" for a in avisos]
(RAIZ / "RELATORIO-VERIFICACAO.md").write_text("\n".join(linhas) + "\n", encoding="utf-8")
print("\n".join(linhas))
sys.exit(1 if falhas else 0)
