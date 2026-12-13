"""Configuration centralisée (variables d'environnement ou fichier .env à la racine)."""
from __future__ import annotations

import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_env_file():
    path = os.path.join(BASE_DIR, ".env")
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env_file()


def env(key, default=None, cast=str):
    v = os.environ.get(key)
    if v is None or v == "":
        return default
    if cast is bool:
        return v.lower() in ("1", "true", "oui", "yes", "on")
    return cast(v)


APP_NAME = "PotetVision"
APP_VERSION = "1.1.0"

DATA_DIR = env("POTETS_DATA", os.path.join(BASE_DIR, "data"))
DATABASE_URL = env("DATABASE_URL", f"sqlite:///{os.path.join(DATA_DIR, 'potets.db')}")
SECRET = env("POTETS_SECRET")

MAX_UPLOAD_GB = env("POTETS_MAX_UPLOAD_GB", 20.0, float)
WORKERS = env("POTETS_WORKERS", 2, int)

# Sécurité
COOKIE_SECURE = env("POTETS_COOKIE_SECURE", False, bool)   # True derrière HTTPS
SESSION_HOURS = env("POTETS_SESSION_HOURS", 10, int)
LOGIN_MAX_ATTEMPTS = env("POTETS_LOGIN_MAX_ATTEMPTS", 5, int)
LOCKOUT_MINUTES = env("POTETS_LOCKOUT_MINUTES", 15, int)
PASSWORD_MIN_LENGTH = env("POTETS_PASSWORD_MIN_LENGTH", 10, int)

# Licence
LICENSE_NUMBER = env("POTETS_LICENSE_NUMBER", "LIC-DRANEF-O-2026-044")
LICENSE_HOLDER = env("POTETS_LICENSE_HOLDER", "DRANEF de l'Oriental")
LICENSE_REFERENCE = env("POTETS_LICENSE_REFERENCE", "Avis d'Achat n°44/DRANEF.O/2026")
LICENSE_CREDIT_HA = env("POTETS_LICENSE_CREDIT_HA", 6000.0, float)
LICENSE_ACCOUNTS = env("POTETS_LICENSE_ACCOUNTS", 10, int)
LICENSE_MONTHS = env("POTETS_LICENSE_MONTHS", 24, int)
RETENTION_DAYS = env("POTETS_RETENTION_DAYS", 90, int)

# Fournisseur / hébergement (à renseigner — soumis à validation de l'ANEF, Art. 3)
VENDOR_NAME = env("POTETS_VENDOR_NAME", "[Raison sociale du fournisseur]")
SUPPORT_EMAIL = env("POTETS_SUPPORT_EMAIL", "support@exemple.ma")
SUPPORT_PHONE = env("POTETS_SUPPORT_PHONE", "+212 5 00 00 00 00")
HOSTING_PROVIDER = env("POTETS_HOSTING_PROVIDER", "[Hébergeur à préciser]")
HOSTING_COUNTRY = env("POTETS_HOSTING_COUNTRY", "Maroc")
PROCESSING_COUNTRY = env("POTETS_PROCESSING_COUNTRY", "Maroc")

# Comptes initiaux
ADMIN_PASSWORD = env("POTETS_ADMIN_PASSWORD", "Admin@2026!")
AGENT_PASSWORD = env("POTETS_AGENT_PASSWORD", "Agent@2026!")
SUPPORT_PASSWORD = env("POTETS_SUPPORT_PASSWORD", "Support@2026!")

os.makedirs(DATA_DIR, exist_ok=True)
for sub in ("images", "exports", "logs", "backups"):
    os.makedirs(os.path.join(DATA_DIR, sub), exist_ok=True)
