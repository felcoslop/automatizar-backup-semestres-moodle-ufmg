# -*- coding: utf-8 -*-
"""
Baixador do Moodle UFMG (virtual.ufmg.br / Minhas Turmas)
=========================================================
Varre todos os semestres (exceto 2026/2 e "Colegiados/Turmas adicionais"),
entra em cada matéria, percorre todas as seções/abas e baixa:
  - arquivos soltos (mod/resource)
  - pastas (mod/folder) -> cada arquivo, preservando subpastas
  - tarefas (mod/assign) -> enunciado, MEU envio e feedback
  - recursos de link (mod/url) -> salva o link .url + índice; YouTube via yt-dlp (720p)

Organização:  Acervo_UFMG / <semestre> / <materia> / ...

Uso:
  python moodle_grab.py catalog     # só mapeia e mostra o resumo (nada é baixado)
  python moodle_grab.py download    # usa o catálogo salvo e baixa tudo
  python moodle_grab.py all         # cataloga e já baixa em seguida
  python moodle_grab.py retry       # rebaixa SÓ o que falhou (lê _falhas.json)
  python moodle_grab.py patch       # reprocessa SÓ os cursos com 0 itens (blocos/tiles)
  python moodle_grab.py drive       # baixa SÓ os links do Google Drive na pasta da matéria
  python moodle_grab.py ytlogin     # loga no YouTube (navegador) e exporta cookies p/ o yt-dlp
  python moodle_grab.py videos      # retoma SÓ os vídeos do YouTube (usa youtube_cookies.txt)

O login é MANUAL: o navegador abre, você loga (inclusive 2FA) e aperta ENTER.
A descoberta é feita navegando pela página real (page.goto), o que completa o
SSO/Shibboleth de cada instância de semestre automaticamente. Se a sessão
expirar no meio, o script pausa e pede pra você logar de novo.
"""

import sys, os, re, json, time, html, subprocess, urllib.parse, unicodedata
from pathlib import Path
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

# ----------------------------------------------------------------------------- config
BASE      = Path(r"C:\Users\Felipe Costa\Downloads\Nova pasta")
OUT_ROOT  = BASE / "Acervo_UFMG"
PROFILE   = BASE / "_pw_profile"
MANIFEST  = BASE / "catalogo.json"
ERRLOG    = BASE / "erros.log"
DONEFILE  = OUT_ROOT / "_baixados_urls.json"
FAILFILE  = OUT_ROOT / "_falhas.json"
COOKIEFILE = BASE / "youtube_cookies.txt"
PORTAL    = "https://virtual.ufmg.br/minhasturmas/"
HOST      = "virtual.ufmg.br"

TRIES     = 4                      # tentativas por download (com backoff)

EXCLUDE_CODES = {"20262"}          # 2026/2 (e as "turmas adicionais", que são 2026_2)
DOWNLOAD_VIDEOS = True             # baixar vídeos do YouTube (720p)
AUTO_LOGIN = True                  # ao cair no SSO, clica "Entrar" (login já preenchido)

YTDLP_FMT = ["-f", "bv*[height<=720]+ba/b[height<=720]/bv*+ba/b",
             "-S", "res:720,+size,vcodec:av01,acodec:opus",
             "--merge-output-format", "mp4",
             "--windows-filenames",        # nomes seguros p/ Windows
             "--js-runtimes", "node"]      # resolve o "n challenge" do YouTube (usa Node)

DOWNLOAD_PLAYLISTS = True                  # baixar playlists inteiras (True) ou só vídeos avulsos

# Cookies do YouTube (resolve o "confirm you're not a bot").
# Preferimos um arquivo exportado do navegador do Playwright (modo 'ytlogin'),
# porque o Chrome/Edge novos criptografam os cookies e o yt-dlp não lê direto.
YT_COOKIEFILE = None               # definido abaixo (BASE/youtube_cookies.txt)
YT_COOKIES_BROWSER = ""            # fallback: "chrome"/"edge"/"firefox"/"" (só se funcionar)
# Pausas p/ não tomar bloqueio por excesso de requisições
YT_SLEEP = ["--sleep-requests", "1.5", "--sleep-interval", "2", "--max-sleep-interval", "6",
            "--retries", "5", "--extractor-retries", "3"]

SKIP_MODS = {"forum", "quiz", "choice", "page", "label", "feedback", "wiki",
             "chat", "glossary", "lesson", "book", "questionnaire", "attendance",
             "hvp", "h5pactivity", "workshop", "data", "scorm", "lti", "survey"}

# ----------------------------------------------------------------------------- helpers
PLUGINFILE_RE = re.compile(r"""https?://[^\s"'<>\\]*?pluginfile\.php/[^\s"'<>\\]*""", re.I)
MODVIEW_RE    = re.compile(r"""/mod/(\w+)/view\.php\?[^\s"'<>\\]*""", re.I)

DONE = set()
FAILED = []          # [{kind, url, dir, fallback, typ, code}]
FAIL_KEYS = set()

def log_err(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print("  !! " + line)
    with open(ERRLOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def sanitize(name, maxlen=140):
    name = html.unescape(name or "").strip()
    name = urllib.parse.unquote(name)
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", name)
    name = re.sub(r"\s+", " ", name).strip().strip(". ")
    if not name:
        name = "sem_nome"
    if len(name) > maxlen:
        root, ext = os.path.splitext(name)
        name = root[:maxlen - len(ext[:12])].strip() + ext[:12]
    return name

def clean_url(u):
    return html.unescape((u or "").strip()).rstrip(").,;'\"")

def semester_folder(code):
    m = re.match(r"^(\d{4})(\d)$", code or "")
    return f"{m.group(1)}_{m.group(2)}" if m else (code or "sem_semestre")

def split_subject(name, sem):
    """Separa 'matéria base' e 'código da turma' a partir do nome do curso.
    Ex.: 'Turma 2021_1 - FUNDAMENTOS DE ELETROMAGNETISMO - METATURMA'
         -> base='FUNDAMENTOS DE ELETROMAGNETISMO', turma='METATURMA'
    Tira o prefixo 'Turma <sem> - ' e o sufixo ' Portal Minhas Turmas', depois
    remove do fim os tokens de turma (METATURMA / TODAS AS TURMAS / códigos curtos)."""
    n = (name or "").strip()
    n = re.sub(r"\s*Portal Minhas Turmas\s*$", "", n)
    n = re.sub(r"^\s*Turma\s+\S+\s*-\s*", "", n)     # 'Turma 2021_1 - '
    n = re.sub(r"^\s*" + re.escape(sem) + r"\s*-\s*", "", n)  # '2021_1 - ' (sem prefixo Turma)
    parts = [p.strip() for p in n.split(" - ")]
    turma = []
    while len(parts) > 1:
        last = parts[-1]
        if last.upper() in ("METATURMA", "TODAS AS TURMAS") or re.match(r"^[A-Z0-9][A-Z0-9_]{0,7}$", last):
            turma.insert(0, parts.pop())
        else:
            break
    base = " - ".join(parts).strip() or n.strip()
    return base, " - ".join(turma).strip()

def norm_key(s):
    """Chave de agrupamento: sem acento, maiúscula, espaços normalizados."""
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).strip().upper()

def code_from_url(u):
    m = re.search(r"//" + re.escape(HOST) + r"/(\d{5})/", u or "")
    return m.group(1) if m else ""

def modid(u):
    m = re.search(r"[?&]id=(\d+)", u or "")
    return m.group(1) if m else u

def unique_path(p: Path):
    if not p.exists():
        return p
    root, ext = os.path.splitext(str(p))
    i = 2
    while Path(f"{root} ({i}){ext}").exists():
        i += 1
    return Path(f"{root} ({i}){ext}")

def cd_filename(headers):
    cd = (headers or {}).get("content-disposition", "")
    m = re.search(r"filename\*=(?:UTF-8'')?([^;]+)", cd, re.I) or re.search(r'filename="?([^";]+)"?', cd, re.I)
    return sanitize(urllib.parse.unquote(m.group(1))) if m else None

def guess_ext(ctype):
    ctype = (ctype or "").split(";")[0].strip().lower()
    return {
        "application/pdf": ".pdf", "application/zip": ".zip",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
        "application/msword": ".doc", "application/vnd.ms-powerpoint": ".ppt",
        "application/vnd.ms-excel": ".xls", "text/plain": ".txt",
        "image/png": ".png", "image/jpeg": ".jpg", "text/x-python": ".py",
    }.get(ctype, "")

def decode_bytes(b, headers):
    ct = (headers or {}).get("content-type", "").lower()
    m = re.search(r"charset=([\w-]+)", ct)
    if m:
        try: return b.decode(m.group(1), errors="replace")
        except Exception: pass
    try: return b.decode("utf-8")
    except UnicodeDecodeError: return b.decode("cp1252", errors="replace")

def load_done():
    global DONE
    if DONEFILE.exists():
        try: DONE = set(json.loads(DONEFILE.read_text(encoding="utf-8")))
        except Exception: DONE = set()

def save_done():
    DONEFILE.parent.mkdir(parents=True, exist_ok=True)
    DONEFILE.write_text(json.dumps(sorted(DONE), ensure_ascii=False), encoding="utf-8")

def load_fails():
    global FAILED, FAIL_KEYS
    if FAILFILE.exists():
        try:
            FAILED = json.loads(FAILFILE.read_text(encoding="utf-8"))
            FAIL_KEYS = {(f.get("kind"), f.get("url")) for f in FAILED}
        except Exception:
            FAILED, FAIL_KEYS = [], set()

def save_fails():
    FAILFILE.parent.mkdir(parents=True, exist_ok=True)
    FAILFILE.write_text(json.dumps(FAILED, ensure_ascii=False, indent=2), encoding="utf-8")

def rel_dir(d):
    try: return str(Path(d).relative_to(OUT_ROOT))
    except Exception: return str(d)

def add_fail(kind, url, dir="", fallback=None, typ=None):
    key = (kind, clean_url(url))
    if key in FAIL_KEYS:
        return
    FAIL_KEYS.add(key)
    FAILED.append({"kind": kind, "url": clean_url(url), "dir": dir,
                  "fallback": fallback, "typ": typ, "code": code_from_url(url)})

def clear_fail(kind, url):
    key = (kind, clean_url(url))
    if key in FAIL_KEYS:
        FAIL_KEYS.discard(key)
        FAILED[:] = [f for f in FAILED if (f.get("kind"), f.get("url")) != key]

# ----------------------------------------------------------------------------- navegação (page = completa SSO)
def is_login(url):
    u = (url or "").lower()
    return "idp/login" in u or "login.jsp" in u or "/simplesaml/" in u

def try_auto_login(page):
    """Na tela do SSO da UFMG (login/senha já preenchidos pelo perfil), clica em
    'Entrar' e espera voltar do SSO. Retorna True se saiu da tela de login."""
    selectors = [
        "button:has-text('Entrar')", "input[value='Entrar']",
        "button[name='_eventId_proceed']", "button[type='submit']",
        "input[type='submit']", "#login-button", ".btn-primary", "button.btn",
    ]
    for sel in selectors:
        try:
            btn = page.query_selector(sel)
        except Exception:
            btn = None
        if not btn:
            continue
        try:
            btn.click(timeout=3000)
        except Exception:
            continue
        for _ in range(24):                      # espera o SAML voltar (~12s)
            page.wait_for_timeout(500)
            if not is_login(page.url):
                try: page.wait_for_load_state("networkidle", timeout=8000)
                except Exception: pass
                print("  ** re-login automático OK.")
                return True
        return False                             # clicou mas não saiu (2FA/senha?)
    return False

def ensure_page(page, url):
    """Navega até a página completando o SSO. Retorna page.content() ou None."""
    for attempt in range(4):
        try:
            page.goto(url, timeout=45000, wait_until="domcontentloaded")
            try: page.wait_for_load_state("networkidle", timeout=12000)
            except PWTimeout: pass
        except PWTimeout:
            log_err(f"timeout navegando {url} (tent {attempt+1})")
        except Exception as e:
            # download disparado ao navegar (raro em course/portal): trata como falha suave
            log_err(f"goto {url} :: {e}")
        if is_login(page.url):
            if AUTO_LOGIN and try_auto_login(page):
                continue                         # sessão renovada; revisita a URL alvo
            print("\n  ** Sua sessão expirou e o re-login automático não bastou.")
            print("  ** Confira o login no navegador (2FA?) e")
            input("  ** pressione ENTER para continuar... ")
            continue
        try:
            return page.content()
        except Exception:
            time.sleep(1)
    return None

def dom_mod_links(page):
    hrefs = page.eval_on_selector_all("a[href*='/mod/']", "els => els.map(e => e.href)")
    out = {}
    for h in hrefs:
        m = MODVIEW_RE.search(h)
        if not m:
            continue
        typ = m.group(1).lower()
        out.setdefault(f"{typ}:{modid(h)}", (typ, clean_url(h)))
    return out

def instance_of(url):
    m = re.match(r"(https?://[^/]+/\d+/)", url or "")
    return m.group(1) if m else f"https://{HOST}/"

def normalize_nav(h):
    """Remove fragmento (#...) e conserta o bug &sect;ion -> &section do Moodle."""
    h = clean_url(h).split("#")[0]
    h = h.replace("%C2%A7ion=", "&section=").replace("§ion=", "&section=")
    return h

def dom_nav_links(page, course_id, instance):
    """SÓ links de SEÇÃO/ABA reais da mesma instância do curso.
    Cobre onetopic/abas (section=/tab=), tiles/flexível (sectionid=, course/section.php).
    Ignora fragmentos, skipcheck, stopjsnav e demais lixo que causavam refresh em loop."""
    hrefs = page.eval_on_selector_all("a[href]", "els => els.map(e => e.href)")
    out = set()
    for h in hrefs:
        h = normalize_nav(h)
        if instance not in h:
            continue
        if re.search(r"/course/section\.php\?", h) and re.search(r"[?&]id=\d+", h):
            out.add(h)
        elif (re.search(r"/course/view\.php\?", h) and modid(h) == course_id
              and re.search(r"[?&](section|sectionid|tab)=\d+", h)):
            out.add(h)
    return out

# ----------------------------------------------------------------------------- download primitives
def fetch(req, url, tries=TRIES):
    """GET com retentativa/backoff. Retorna (resp, final_url) ou (None, None).
    Repete em erro de rede, status >=500 e quedas para o login."""
    last = "?"
    for i in range(tries):
        try:
            r = req.get(url, timeout=120000)
            if r.status < 500 and not is_login(r.url):
                return r, r.url
            last = f"status {r.status}" + (" (login)" if is_login(r.url) else "")
        except Exception as e:
            last = str(e).splitlines()[0]
        if i < tries - 1:
            time.sleep(min(2 ** i, 8))
    log_err(f"GET desistiu ({tries}x) {url} :: {last}")
    return None, None

def write_response(resp, final_url, dest_dir, fallback_name=None):
    fname = cd_filename(resp.headers) or fallback_name
    if not fname:
        base = urllib.parse.unquote(urllib.parse.urlparse(final_url).path.split("/")[-1])
        fname = sanitize(base) or "arquivo"
    if not os.path.splitext(fname)[1]:
        fname += guess_ext((resp.headers or {}).get("content-type", ""))
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = unique_path(dest_dir / sanitize(fname))
    for i in range(3):
        try:
            dest.write_bytes(resp.body())
            print(f"     + {dest.relative_to(OUT_ROOT)}")
            return dest
        except Exception as e:
            log_err(f"escrita falhou {dest} :: {e}")
            time.sleep(1)
    return None

def download_file(req, url, dest_dir, fallback_name=None, record=True):
    url = clean_url(url)
    if url in DONE:
        return "skip"
    resp, final = fetch(req, url)
    ok = resp and resp.status < 400 and not is_login(final)
    saved = write_response(resp, final, dest_dir, fallback_name) if ok else None
    if saved:
        DONE.add(url)
        clear_fail("file", url)
        return saved
    if record:
        add_fail("file", url, dir=rel_dir(dest_dir), fallback=fallback_name)
    log_err(f"arquivo falhou {url}")
    return None

def pluginfiles_in(text):
    seen, out = set(), []
    for m in PLUGINFILE_RE.findall(text or ""):
        u = clean_url(m)
        if u not in seen:
            seen.add(u); out.append(u)
    return out

def rel_subpath(u, marker):
    m = re.search(re.escape(marker) + r"/content/\d+/(.+)$", urllib.parse.urlparse(u).path)
    if not m:
        return "", None
    parts = [sanitize(p) for p in urllib.parse.unquote(m.group(1)).split("/") if p]
    return ("/".join(parts[:-1]), parts[-1]) if parts else ("", None)

# ----------------------------------------------------------------------------- handlers por tipo de módulo
def handle_resource(req, url, dest_dir):
    resp, final = fetch(req, url)
    if not resp or is_login(final):
        add_fail("mod", url, dir=rel_dir(dest_dir), typ="resource"); return
    ct = (resp.headers or {}).get("content-type", "").lower()
    if "text/html" not in ct:                       # já é o arquivo
        cu = clean_url(url)
        if cu not in DONE:
            if write_response(resp, final, dest_dir):
                DONE.add(cu); clear_fail("mod", url)
            else:
                add_fail("mod", url, dir=rel_dir(dest_dir), typ="resource")
        return
    clear_fail("mod", url)
    for l in pluginfiles_in(decode_bytes(resp.body(), resp.headers)):
        download_file(req, l, dest_dir)

def handle_folder(req, url, dest_dir):
    resp, final = fetch(req, url)
    if not resp or is_login(final):
        add_fail("mod", url, dir=rel_dir(dest_dir), typ="folder"); return
    clear_fail("mod", url)
    for l in pluginfiles_in(decode_bytes(resp.body(), resp.headers)):
        sub, fname = rel_subpath(l, "mod_folder")
        download_file(req, l, dest_dir / sub if sub else dest_dir, fallback_name=fname)

def handle_assign(req, url, dest_dir):
    resp, final = fetch(req, url)
    if not resp or is_login(final):
        add_fail("mod", url, dir=rel_dir(dest_dir), typ="assign"); return
    clear_fail("mod", url)
    for l in pluginfiles_in(decode_bytes(resp.body(), resp.headers)):
        path = urllib.parse.urlparse(l).path
        if "submission_files" in path:      sub = "_meu_envio"
        elif "feedback" in path:            sub = "_feedback"
        elif "introattachment" in path:     sub = "_enunciado"
        else:                               sub = "_arquivos"
        download_file(req, l, dest_dir / sub)

def resolve_url_target(req, url):
    """Resolve o destino externo de um mod/url. Retorna a URL externa ou None."""
    resp, final = fetch(req, url)
    if not resp:
        return None
    if final and HOST not in urllib.parse.urlparse(final).netloc and not is_login(final):
        return final
    m = re.search(r'href="(https?://(?![^"]*' + re.escape(HOST) + r')[^"]+)"',
                 decode_bytes(resp.body(), resp.headers))
    return html.unescape(m.group(1)) if m else None

def is_drive(u):
    return "drive.google.com" in (u or "")

def download_drive(url, dest_dir):
    """Baixa arquivo/pasta público do Google Drive na pasta da matéria (via gdown).
    Roda com cwd=dest_dir: pasta vira subpasta própria; arquivo cai na pasta."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    if "/folders/" in url or "folderview" in url:
        cmd = [sys.executable, "-m", "gdown", "--folder", url, "--continue"]
    else:
        cmd = [sys.executable, "-m", "gdown", url, "--continue"]
    try:
        r = subprocess.run(cmd, cwd=str(dest_dir), timeout=3600)
        if r.returncode == 0:
            return True
        log_err(f"gdown rc={r.returncode} (restrito/privado?) {url}")
    except Exception as e:
        log_err(f"gdown falhou {url} :: {e}")
    add_fail("drive", url, dir=rel_dir(dest_dir))
    return False

def handle_url(req, url, dest_dir, links_index):
    target = resolve_url_target(req, url)
    if not target:
        log_err(f"url sem destino externo: {url}"); return
    dest_dir.mkdir(parents=True, exist_ok=True)
    name = sanitize(dest_dir.name + "_link")
    unique_path(dest_dir / (name + ".url")).write_text(
        f"[InternetShortcut]\nURL={target}\n", encoding="utf-8")
    is_yt = ("youtube.com" in target) or ("youtu.be" in target)
    drive = is_drive(target)
    links_index.append({"materia": str(dest_dir.relative_to(OUT_ROOT)),
                        "url": target, "youtube": is_yt, "drive": drive, "origem": url})
    tag = " [YT]" if is_yt else (" [DRIVE]" if drive else "")
    print(f"     ~ link{tag}: {target}")

# ----------------------------------------------------------------------------- descoberta
def get_courses(page):
    if ensure_page(page, PORTAL) is None:
        raise SystemExit("Não consegui abrir o portal (login?).")
    data = page.eval_on_selector_all(
        "a[href*='course/view.php']",
        "els => els.map(e => ({href: e.href, text: (e.textContent||'').trim()}))")
    courses, seen = [], set()
    for d in data:
        u = clean_url(d["href"])
        code = code_from_url(u)
        if code in EXCLUDE_CODES:
            continue
        key = modid(u) + "|" + code
        if key in seen:
            continue
        seen.add(key)
        courses.append({"code": code, "url": u, "name": sanitize(d["text"]) or f"curso_{modid(u)}"})
    return courses

def discover_modules(page, course, max_pages=80, debug=False):
    """BFS: percorre a página do curso e todas as seções/blocos/abas da mesma
    instância, juntando os módulos. Retorna (kept, title)."""
    start = course["url"]
    cid = modid(start)
    instance = instance_of(start)
    to_visit = [start]
    visited = set()
    mods = {}
    title = course["name"]
    all_anchors = []
    while to_visit and len(visited) < max_pages:
        u = to_visit.pop(0)
        if u in visited:
            continue
        visited.add(u)
        if ensure_page(page, u) is None:
            continue
        if u == start:
            title = sanitize((page.title() or "").replace("Curso:", "").strip()) or course["name"]
        mods.update(dom_mod_links(page))
        for nav in dom_nav_links(page, cid, instance):
            if nav not in visited and nav not in to_visit:
                to_visit.append(nav)
        if debug:
            all_anchors += page.eval_on_selector_all(
                "a[href]", "els => els.map(e => e.href)")
    kept = [(t, u) for (t, u) in mods.values() if t not in SKIP_MODS]
    if debug and not kept:
        dbg = BASE / f"debug_{cid}.txt"
        dbg.write_text("\n".join(sorted(set(a for a in all_anchors if "virtual.ufmg.br" in a))),
                       encoding="utf-8")
        print(f"     (debug: 0 itens; âncoras salvas em {dbg.name})")
    return kept, title

# ----------------------------------------------------------------------------- yt-dlp
def is_playlist_only(u):
    """True se a URL for uma PLAYLIST (sem vídeo específico) -> deve ser ignorada."""
    u = u or ""
    if "/playlist" in u:
        return True
    return ("list=" in u) and not re.search(r"[?&]v=", u) and "youtu.be/" not in u

def download_youtube(links_index):
    yt = [x for x in links_index if x.get("youtube")]
    if not DOWNLOAD_PLAYLISTS:
        skipped = [x for x in yt if is_playlist_only(x["url"])]
        yt = [x for x in yt if not is_playlist_only(x["url"])]
        if skipped:
            print(f"  (ignorando {len(skipped)} playlist(s))")
    if not yt or not DOWNLOAD_VIDEOS:
        return
    if COOKIEFILE.exists():
        cookies = ["--cookies", str(COOKIEFILE)]; cinfo = "arquivo youtube_cookies.txt"
    elif YT_COOKIES_BROWSER:
        cookies = ["--cookies-from-browser", YT_COOKIES_BROWSER]; cinfo = YT_COOKIES_BROWSER
    else:
        cookies = []; cinfo = "SEM cookies (pode dar bloqueio; rode 'ytlogin')"
    print(f"\n=== Vídeos do YouTube: {len(yt)} link(s) ===  (cookies: {cinfo})")
    for i, x in enumerate(yt, 1):
        vdir = OUT_ROOT / x["materia"] / "_videos"
        vdir.mkdir(parents=True, exist_ok=True)
        if is_playlist_only(x["url"]):                 # playlist -> baixa tudo, em subpasta curta
            plflag = ["--yes-playlist"]
            outtmpl = str(vdir / "%(playlist_title).25s" / "%(title).45s [%(id)s].%(ext)s")
        else:                                          # vídeo avulso (mesmo com &list=)
            plflag = ["--no-playlist"]
            outtmpl = str(vdir / "%(title).55s [%(id)s].%(ext)s")
        cmd = [sys.executable, "-m", "yt_dlp", *YTDLP_FMT, *cookies, *YT_SLEEP, *plflag,
               "--download-archive", str(vdir / "_baixados.txt"),
               "--ignore-errors", "--no-warnings",
               "-o", outtmpl, x["url"]]
        print(f"  [{i}/{len(yt)}] YT {x['url']}")
        try:
            subprocess.run(cmd, timeout=7200)
        except Exception as e:
            log_err(f"yt-dlp falhou {x['url']} :: {e}")

# ----------------------------------------------------------------------------- fluxos
def open_context(p):
    ctx = p.chromium.launch_persistent_context(
        str(PROFILE), headless=False, accept_downloads=True,
        args=["--disable-blink-features=AutomationControlled"])
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.set_default_timeout(45000)
    return ctx, page

def ensure_login(page):
    try:
        page.goto(PORTAL, wait_until="domcontentloaded", timeout=45000)
    except Exception:
        pass
    print("\n" + "=" * 70)
    print("  Faça LOGIN no navegador (usuário, senha, 2FA se houver).")
    print("  Quando 'Minhas Turmas' carregar, volte e pressione ENTER.")
    print("=" * 70)
    input("  >> ENTER para continuar... ")

def do_catalog(page):
    print("\n== Catalogando cursos ==")
    courses = get_courses(page)
    by_sem = {}
    for c in courses:
        by_sem.setdefault(semester_folder(c["code"]), []).append(c)
    print(f"Encontrados {len(courses)} cursos em {len(by_sem)} semestres.\n")
    catalog = []
    for sem in sorted(by_sem, reverse=True):
        print(f"[{sem}]")
        for c in by_sem[sem]:
            try:
                mods, title = discover_modules(page, c)
            except Exception as e:
                log_err(f"catalogar {c['url']} :: {e}"); mods, title = [], c["name"]
            c["name"] = title
            print(f"   - {title}  ({len(mods)} itens)")
            catalog.append({"sem": sem, **c, "modules": mods})
        MANIFEST.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nCatálogo salvo em {MANIFEST}")
    return catalog

def build_groups(catalog):
    groups = {}
    for c in catalog:
        base, _ = split_subject(c["name"], c["sem"])
        groups.setdefault((c["sem"], norm_key(base)), []).append(c)
    return groups

def _rep_base(group):
    """Nome de pasta da matéria unificada: prefere a base da METATURMA;
    senão a base mais longa (costuma ser a mais completa/acentuada)."""
    metas = [c for c in group if "METATURMA" in split_subject(c["name"], c["sem"])[1].upper()]
    pool = metas or group
    return max((split_subject(c["name"], c["sem"])[0] for c in pool), key=len)

def course_dir(c, groups):
    """Pasta destino do curso. Unifica turmas da mesma matéria/semestre:
    se houver +1 turma da mesma matéria -> <sem>/<materia>/<cod turma>/
    se estiver sozinha -> <sem>/<nome completo>/ (preserva o código no nome)."""
    base, turma = split_subject(c["name"], c["sem"])
    group = groups.get((c["sem"], norm_key(base)), [])
    if len(group) > 1 and turma:
        return OUT_ROOT / c["sem"] / sanitize(_rep_base(group)) / sanitize(turma)
    return OUT_ROOT / c["sem"] / sanitize(c["name"])

def do_download(page, catalog):
    print("\n== Baixando ==")
    load_done(); load_fails()
    req = page.context.request
    groups = build_groups(catalog)
    links_index = []
    for c in catalog:
        cdir = course_dir(c, groups)
        print(f"\n### {cdir.relative_to(OUT_ROOT)}")
        # (re)abre a sessão desta instância navegando na página do curso
        ensure_page(page, c["url"])
        for (typ, url) in c["modules"]:
            try:
                if   typ == "resource": handle_resource(req, url, cdir)
                elif typ == "folder":   handle_folder(req, url, cdir)
                elif typ == "assign":   handle_assign(req, url, cdir)
                elif typ == "url":      handle_url(req, url, cdir, links_index)
            except Exception as e:
                log_err(f"{typ} {url} :: {e}")
        save_done(); save_fails()
    if links_index:
        import csv
        with open(OUT_ROOT / "links.csv", "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["materia", "url", "youtube", "drive", "origem"])
            w.writeheader(); w.writerows(links_index)
    download_youtube(links_index)
    save_fails()
    n = len(FAILED)
    print(f"\n== Concluído. Falhas pendentes: {n}"
          + ("  ->  rode: python moodle_grab.py retry" if n else "") + " ==")

def do_inspect(page):
    """Diagnóstico: salva HTML renderizado da página do curso e de uma seção,
    antes e depois de tentar expandir sanfonas. Uso: inspect [url] [secao]"""
    url = sys.argv[2] if len(sys.argv) > 2 else "https://virtual.ufmg.br/20211/course/view.php?id=11480"
    sec = sys.argv[3] if len(sys.argv) > 3 else "6"

    def counts(tag):
        m = page.eval_on_selector_all("a[href*='/mod/']", "e=>e.map(x=>x.href)")
        pf = page.eval_on_selector_all("a[href*='pluginfile']", "e=>e.map(x=>x.href)")
        print(f"  [{tag}] url={page.url}")
        print(f"        /mod={len(set(m))}  pluginfile={len(set(pf))}")
        return m, pf

    print("\n== INSPECT ==")
    ensure_page(page, url)
    page.wait_for_timeout(3500)
    (BASE / "insp_main.html").write_text(page.content(), encoding="utf-8")
    counts("main")

    # tenta expandir tudo que parece sanfona/toggle
    for sel in ["[data-toggle='collapse']", "[aria-expanded='false']",
                ".toggle", ".sectionhead", ".the_toggle", "a.collapsed",
                "[data-action='toggle']", "summary"]:
        try:
            for e in page.query_selector_all(sel)[:60]:
                try: e.click(timeout=600)
                except Exception: pass
        except Exception: pass
    page.wait_for_timeout(3500)
    (BASE / "insp_expanded.html").write_text(page.content(), encoding="utf-8")
    counts("apos-expandir")

    securl = url + ("&" if "?" in url else "?") + "section=" + sec
    ensure_page(page, securl)
    page.wait_for_timeout(3500)
    (BASE / "insp_secao.html").write_text(page.content(), encoding="utf-8")
    counts(f"secao={sec}")
    print("\nArquivos: insp_main.html, insp_expanded.html, insp_secao.html")

def do_patch(page):
    """Reprocessa SÓ os cursos que ficaram com 0 itens e atualiza o catalogo.json."""
    catalog = json.loads(MANIFEST.read_text(encoding="utf-8"))
    zeros = [c for c in catalog if not c.get("modules")]
    print(f"\n== Patch: {len(zeros)} curso(s) com 0 itens ==")
    changed = 0
    for c in zeros:
        try:
            mods, title = discover_modules(page, c, debug=True)
        except Exception as e:
            log_err(f"patch {c['url']} :: {e}"); mods, title = [], c.get("name")
        c["name"] = title
        c["modules"] = mods
        if mods:
            changed += 1
        print(f"   - [{c['sem']}] {title}  ->  {len(mods)} itens")
        MANIFEST.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n== Patch concluído. {changed} curso(s) agora têm conteúdo. "
          f"catalogo.json atualizado. ==")

def export_youtube_cookies(context):
    """Exporta cookies do YouTube/Google (do navegador do Playwright) em formato
    Netscape para youtube_cookies.txt, que o yt-dlp lê sem problema de criptografia."""
    cks = context.cookies()
    keep = [c for c in cks if any(d in c.get("domain", "")
            for d in ("youtube.com", "google.com", "ytimg.com"))]
    lines = ["# Netscape HTTP Cookie File", "# gerado por moodle_grab.py"]
    for c in keep:
        dom = c.get("domain", "")
        inc = "TRUE" if dom.startswith(".") else "FALSE"
        secure = "TRUE" if c.get("secure") else "FALSE"
        try: exp = int(c.get("expires") or 0)
        except Exception: exp = 0
        if exp < 0: exp = 0
        lines.append("\t".join([dom, inc, c.get("path", "/"), secure, str(exp),
                               c.get("name", ""), c.get("value", "")]))
    COOKIEFILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(keep)

def do_ytlogin(page):
    """Abre o YouTube no navegador do Playwright p/ você logar, e exporta os cookies."""
    try:
        page.goto("https://www.youtube.com", wait_until="domcontentloaded", timeout=45000)
    except Exception:
        pass
    print("\n" + "=" * 70)
    print("  Faça LOGIN na sua conta Google/YouTube na janela que abriu.")
    print("  (Isso libera o download sem o bloqueio 'confirm you're not a bot'.)")
    print("  Depois de logado, volte aqui e pressione ENTER.")
    print("=" * 70)
    input("  >> ENTER quando estiver logado no YouTube... ")
    n = export_youtube_cookies(page.context)
    print(f"  {n} cookie(s) salvos em {COOKIEFILE.name}. Agora rode: python moodle_grab.py videos")

def do_videos():
    """Retoma SÓ o download dos vídeos do YouTube, lendo o links.csv já gerado.
    Não precisa de login (o YouTube usa cookies do seu navegador)."""
    import csv
    csvp = OUT_ROOT / "links.csv"
    if not csvp.exists():
        print("links.csv não encontrado (rode 'download' primeiro)."); return
    idx = []
    with open(csvp, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            yt = str(row.get("youtube", "")).strip().lower() in ("true", "1", "yes")
            if yt:
                idx.append({"materia": row["materia"], "url": row["url"], "youtube": True})
    print(f"Retomando vídeos: {len(idx)} link(s) do links.csv")
    download_youtube(idx)

def do_drive():
    """Lê o links.csv (já gerado no 'download'), filtra os links do Google Drive e
    baixa cada um na pasta da matéria correspondente. Não precisa de login/navegador."""
    import csv
    csvp = OUT_ROOT / "links.csv"
    if not csvp.exists():
        print("links.csv não encontrado (rode 'download' primeiro)."); return
    load_done(); load_fails()
    rows = []
    with open(csvp, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if is_drive(r.get("url", "")):
                rows.append(r)
    print(f"Google Drive: {len(rows)} link(s) no links.csv")
    ok = skip = 0
    for r in rows:
        url, dest = r["url"], OUT_ROOT / r["materia"]
        if url in DONE:
            skip += 1; print(f"   (já baixado) {url}"); continue
        print(f"   DRIVE {url}\n       -> {r['materia']}")
        if download_drive(url, dest):
            DONE.add(url); clear_fail("drive", url); ok += 1
        save_done(); save_fails()
    print(f"\n== Drive: {len(rows)} link(s) | {ok} baixado(s) | {skip} já existiam ==")

def do_retry(page):
    load_done(); load_fails()
    if not FAILED:
        print("Nenhuma falha registrada em _falhas.json. Nada a refazer."); return
    req = page.context.request
    pending = list(FAILED)
    print(f"\n== Retomando {len(pending)} falha(s) ==")
    warmed = set()
    links_index = []
    for f in pending:
        code = f.get("code") or ""
        if code and code not in warmed:                 # reabre a sessão da instância
            ensure_page(page, f"https://{HOST}/{code}/")
            warmed.add(code)
        dest = OUT_ROOT / f.get("dir", "")
        url = f["url"]
        try:
            if f["kind"] == "drive":
                if download_drive(url, dest):
                    clear_fail("drive", url)
            elif f["kind"] == "file":
                download_file(req, url, dest, fallback_name=f.get("fallback"))
            elif f["kind"] == "mod":
                typ = f.get("typ")
                if   typ == "resource": handle_resource(req, url, dest)
                elif typ == "folder":   handle_folder(req, url, dest)
                elif typ == "assign":   handle_assign(req, url, dest)
        except Exception as e:
            log_err(f"retry {url} :: {e}")
        save_done(); save_fails()
    print(f"\n== Retry concluído. Ainda pendentes: {len(FAILED)} ==")

def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    if mode == "videos":                 # só YouTube, sem navegador/login
        do_videos()
        return
    if mode == "drive":                  # só Google Drive (lê links.csv), sem navegador
        do_drive()
        return
    with sync_playwright() as p:
        ctx, page = open_context(p)
        try:
            if mode == "ytlogin":            # loga no YouTube e exporta cookies (sem UFMG)
                do_ytlogin(page)
                return
            ensure_login(page)
            if mode == "retry":
                do_retry(page)
            elif mode == "patch":
                do_patch(page)
            elif mode == "inspect":
                do_inspect(page)
            else:
                if mode in ("catalog", "all"):
                    catalog = do_catalog(page)
                else:
                    catalog = json.loads(MANIFEST.read_text(encoding="utf-8"))
                if mode in ("download", "all"):
                    do_download(page, catalog)
        finally:
            ctx.close()

if __name__ == "__main__":
    main()
