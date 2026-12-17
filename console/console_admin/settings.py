"""
Configuração do Console N2.

Nada sensível fica neste arquivo. Os valores variáveis vêm do ambiente ou de
console.env (mesma pasta de manage.py, permissão 600, fora do Git). Sem
console.env o console sobe em modo seguro: DEBUG desligado, hosts restritos e
cookies sem a marca Secure (o console legado atende em HTTP; o modo HTTPS é
ligado por CONSOLE_COOKIE_SECURE=1 quando o proxy TLS estiver ativo).
"""
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _carregar_env(caminho):
    """Lê linhas CHAVE=VALOR. O que já estiver no ambiente do processo tem prioridade."""
    try:
        with open(caminho, encoding="utf-8") as f:
            for linha in f:
                linha = linha.strip()
                if not linha or linha.startswith("#") or "=" not in linha:
                    continue
                chave, _, valor = linha.partition("=")
                valor = valor.strip().strip('"').strip("'")
                os.environ.setdefault(chave.strip(), valor)
    except FileNotFoundError:
        pass


_carregar_env(BASE_DIR / "console.env")


def _bool(nome, padrao=False):
    bruto = os.environ.get(nome)
    if bruto is None:
        return padrao
    return bruto.strip().lower() in {"1", "true", "sim", "yes", "on"}


def _chave_secreta():
    """SECRET_KEY: ambiente, depois arquivo .secret_key (criado na primeira execução, 600)."""
    valor = os.environ.get("CONSOLE_SECRET_KEY", "").strip()
    if valor:
        return valor
    arquivo = BASE_DIR / ".secret_key"
    try:
        return arquivo.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        nova = secrets.token_urlsafe(64)
        fd = os.open(arquivo, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(nova)
        return nova


DEBUG = _bool("CONSOLE_DEBUG", False)
SECRET_KEY = _chave_secreta()

ALLOWED_HOSTS = [
    h.strip() for h in os.environ.get(
        "CONSOLE_ALLOWED_HOSTS",
        "192.168.100.10,127.0.0.1,localhost,console.empresa.test,site.empresa.test",
    ).split(",") if h.strip()
]
CSRF_TRUSTED_ORIGINS = [
    o.strip() for o in os.environ.get("CONSOLE_CSRF_ORIGINS", "").split(",") if o.strip()
]

# ---- Aplicação ---------------------------------------------------------------
INSTALLED_APPS = [
    "painel",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "painel.middleware.SessaoAbsolutaMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "painel.middleware.AuditoriaMiddleware",
]

ROOT_URLCONF = "console_admin.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "console_admin.wsgi.application"

# ---- Bancos ------------------------------------------------------------------
# A trilha de auditoria fica em um banco separado: restaurar o backup do banco
# principal não pode apagar eventos posteriores ao backup.
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    },
    "auditoria": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "auditoria.sqlite3",
    },
}
DATABASE_ROUTERS = ["painel.audit.AuditoriaRouter"]

# ---- Autenticação, sessão e cookies --------------------------------------------
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LOGIN_URL = "login"

SESSION_COOKIE_AGE = int(os.environ.get("CONSOLE_SESSAO_OCIOSA_MIN", "30")) * 60   # inatividade
SESSION_SAVE_EVERY_REQUEST = True            # renova a janela de inatividade a cada requisição
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
CONSOLE_SESSAO_MAXIMA_S = int(os.environ.get("CONSOLE_SESSAO_MAXIMA_H", "8")) * 3600  # expiração absoluta
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = _bool("CONSOLE_COOKIE_SECURE", False)
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE

# Limite de tentativas de login (contado na própria trilha de auditoria).
CONSOLE_LOGIN_MAX_FALHAS = int(os.environ.get("CONSOLE_LOGIN_MAX_FALHAS", "5"))
CONSOLE_LOGIN_JANELA_S = int(os.environ.get("CONSOLE_LOGIN_JANELA_S", "300"))

# Atrás do proxy TLS (Apache), o Django precisa confiar no cabeçalho do proxy.
CONSOLE_ATRAS_DE_PROXY = _bool("CONSOLE_ATRAS_DE_PROXY", False)
if CONSOLE_ATRAS_DE_PROXY:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    USE_X_FORWARDED_HOST = False

SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

# ---- Integrações (valores vêm de console.env) -----------------------------------
CONSOLE_FTP_HOST = os.environ.get("CONSOLE_FTP_HOST", "127.0.0.1")
CONSOLE_FTP_USUARIO = os.environ.get("CONSOLE_FTP_USUARIO", "aluno")
CONSOLE_FTP_SENHA = os.environ.get("CONSOLE_FTP_SENHA", "")
CONSOLE_IMAP_SENHA = os.environ.get("CONSOLE_IMAP_SENHA", "")
CONSOLE_LAB_TOKEN = os.environ.get("CONSOLE_LAB_TOKEN", "")
CONSOLE_SSH_HOST = os.environ.get("CONSOLE_SSH_HOST", "192.168.100.10")
CONSOLE_SSH_USUARIO = os.environ.get("CONSOLE_SSH_USUARIO", "vboxuser")
CONSOLE_SSH_CHAVE = os.environ.get("CONSOLE_SSH_CHAVE", str(Path.home() / ".ssh" / "id_ed25519"))
CONSOLE_KNOWN_HOSTS = os.environ.get("CONSOLE_KNOWN_HOSTS", str(BASE_DIR / "known_hosts"))

# ---- Internacionalização, estáticos ------------------------------------------------
LANGUAGE_CODE = "pt-br"
TIME_ZONE = "America/Fortaleza"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "painel" / "static"]

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"simples": {"format": "%(levelname)s %(name)s %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "simples"}},
    "loggers": {
        "painel": {"handlers": ["console"], "level": "INFO"},
        "django.request": {"handlers": ["console"], "level": "WARNING"},
    },
}
