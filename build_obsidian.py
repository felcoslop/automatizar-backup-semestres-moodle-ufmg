# -*- coding: utf-8 -*-
"""
Monta um vault do Obsidian a partir da pasta Acervo_UFMG.
- Gera uma nota '_índice.md' em cada pasta (Início -> Semestre -> Matéria -> ...),
  com links para PDFs, vídeos, códigos, imagens, envios e links externos (.url).
- Não move nem renomeia nada; só cria/atualiza as notas de índice.
- É seguro rodar várias vezes (regenera os índices).

Uso:
  python build_obsidian.py

Depois, abra a pasta Acervo_UFMG como "vault" no Obsidian e abra a nota '_índice.md'.
"""
import os, re, urllib.parse
from pathlib import Path

BASE  = Path(r"C:\Users\Felipe Costa\Downloads\Nova pasta")
VAULT = BASE / "Acervo_UFMG"
INDEX = "_índice.md"

VIDEO = {".mp4", ".webm", ".mkv", ".mov", ".avi", ".m4v"}
DOC   = {".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".odt",
         ".ods", ".odp", ".txt", ".rtf", ".epub", ".tex"}
CODE  = {".py", ".r", ".m", ".c", ".cpp", ".cc", ".h", ".hpp", ".java", ".js",
         ".ipynb", ".csv", ".json", ".zip", ".rar", ".7z", ".tar", ".gz",
         ".sql", ".sh", ".ino", ".mat", ".xml", ".html"}
IMAGE = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".bmp", ".tif", ".tiff", ".webp"}

SKIP_FILES = {INDEX, "_baixados_urls.json", "_falhas.json", "links.csv",
              "catalogo.json", "erros.log", "youtube_cookies.txt"}
SKIP_DIRS  = {".obsidian", ".trash"}

# ---------------------------------------------------------------- helpers
def link_target(name):
    """Caminho relativo (mesma pasta) codificado p/ link markdown."""
    return urllib.parse.quote(name)

def link_text(name):
    return name.replace("[", "(").replace("]", ")")

def read_url_file(p: Path):
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.lower().startswith("url="):
                return line[4:].strip()
    except Exception:
        pass
    return None

def ext_group(fn):
    e = os.path.splitext(fn)[1].lower()
    if e in VIDEO: return "video"
    if e in DOC:   return "doc"
    if e in IMAGE: return "image"
    if e in CODE:  return "code"
    return "other"

def display_name(folder: Path):
    if folder == VAULT:
        return "🎓 Acervo UFMG"
    return folder.name

def count_tree(folder: Path):
    n_doc = n_vid = n_other = 0
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            if f in SKIP_FILES or f == INDEX or f.startswith("_baixados"):
                continue
            g = ext_group(f)
            if g == "video": n_vid += 1
            elif g == "doc": n_doc += 1
            else: n_other += 1
    return n_doc, n_vid, n_other

# ---------------------------------------------------------------- geração
def build_index(folder: Path):
    subdirs, files, urls = [], [], []
    listing = sorted(os.listdir(folder), key=lambda s: s.lower(),
                    reverse=(folder == VAULT))   # raiz: semestres do mais novo p/ o mais antigo
    for entry in listing:
        p = folder / entry
        if p.is_dir():
            if entry not in SKIP_DIRS:
                subdirs.append(entry)
        else:
            if entry in SKIP_FILES or entry == INDEX or entry.startswith("_baixados"):
                continue
            if entry.lower().endswith(".url"):
                tgt = read_url_file(p)
                if tgt:
                    urls.append((os.path.splitext(entry)[0], tgt))
                continue
            files.append(entry)

    L = [f"# {display_name(folder)}", ""]
    if folder != VAULT:
        L += ["[⬆️ Voltar](../_%C3%ADndice.md)", ""]
    else:
        nd, nv, no = count_tree(folder)
        L += [f"> {nd} documentos · {nv} vídeos · {no} outros arquivos", ""]

    if subdirs:
        L += ["## 📁 Pastas", ""]
        for d in subdirs:
            L.append(f"- [{link_text(d)}]({link_target(d)}/_%C3%ADndice.md)")
        L.append("")

    groups = {"video": [], "doc": [], "image": [], "code": [], "other": []}
    for f in files:
        groups[ext_group(f)].append(f)

    sections = [("doc", "## 📄 Documentos (PDF, slides, docs)"),
                ("video", "## 🎬 Vídeos"),
                ("code", "## 💻 Códigos e dados"),
                ("image", "## 🖼️ Imagens"),
                ("other", "## 📎 Outros arquivos")]
    for key, title in sections:
        if groups[key]:
            L += [title, ""]
            for f in groups[key]:
                L.append(f"- [{link_text(f)}]({link_target(f)})")
            L.append("")

    if urls:
        L += ["## 🔗 Links externos", ""]
        for name, tgt in urls:
            if "youtube.com" in tgt or "youtu.be" in tgt:
                icon = "🎬"
            elif "drive.google.com" in tgt or "docs.google.com" in tgt:
                icon = "📁"
            else:
                icon = "🔗"
            L.append(f"- {icon} [{link_text(name)}]({tgt})")
        L.append("")

    (folder / INDEX).write_text("\n".join(L).rstrip() + "\n", encoding="utf-8")

def main():
    if not VAULT.exists():
        raise SystemExit(f"Pasta não encontrada: {VAULT}. Rode o download primeiro.")
    n = 0
    for root, dirs, files in os.walk(VAULT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        build_index(Path(root))
        n += 1
    nd, nv, no = count_tree(VAULT)
    print(f"Vault pronto: {n} notas de índice geradas.")
    print(f"Conteúdo: {nd} documentos · {nv} vídeos · {no} outros.")
    print(f"\nNo Obsidian: 'Abrir pasta como vault' -> {VAULT}")
    print(f"Depois abra a nota  {INDEX}  na raiz.")

if __name__ == "__main__":
    main()
