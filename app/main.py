"""PotetVision — plateforme IA de détection, segmentation et comptage des potets.

Lancement : uvicorn app.main:app --host 0.0.0.0 --port 8000   (ou ./run.sh)
Documentation API : /docs (Swagger) et /redoc
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import logging
import os
import uuid
import zipfile
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler

import rasterio
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel
from rasterio.enums import Resampling
from shapely.geometry import mapping, shape
from sqlalchemy import case, func

from . import config, geo, services
from .config import APP_NAME, APP_VERSION, DATA_DIR
from .db import (AuthLog, Consumption, Detection, EditLog, Evaluation, Image, Job, License,
                 ModelProfile, Project, SessionLocal, Ticket, TicketMessage, User, Zone, init_db, now)
from .evaluation import evaluate
from .exports import build_export, parse_zones, safe_name

# --------------------------------------------------------------------------- journalisation
_h = RotatingFileHandler(os.path.join(DATA_DIR, "logs", "potetvision.log"), maxBytes=10 * 1024 ** 2,
                         backupCount=10, encoding="utf-8")
_h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s : %(message)s"))
log = logging.getLogger("potetvision")
log.setLevel(logging.INFO)
if not log.handlers:
    log.addHandler(_h)
    log.addHandler(logging.StreamHandler())

# --------------------------------------------------------------------------- secret de session
_secret_path = os.path.join(DATA_DIR, ".secret")
if not config.SECRET and (not os.path.exists(_secret_path) or os.path.getsize(_secret_path) == 0):
    with open(_secret_path, "w") as f:
        f.write(uuid.uuid4().hex + uuid.uuid4().hex)
    os.chmod(_secret_path, 0o600)
SECRET = config.SECRET or open(_secret_path).read().strip()
signer = URLSafeTimedSerializer(SECRET, salt="session")
FORMATS = (".tif", ".tiff", ".jp2", ".img", ".vrt")
CSRF_HEADER = "x-requested-with"

init_db()
services.seed()


@asynccontextmanager
async def lifespan(_app):
    services.recover_jobs()
    log.info("%s %s démarré", APP_NAME, APP_VERSION)
    yield


app = FastAPI(
    title=f"{APP_NAME} — API",
    version=APP_VERSION,
    lifespan=lifespan,
    description=("API de la solution de détection, segmentation et comptage des potets sur orthophotographies "
                 "de drone.\n\n**Authentification** : en-tête `Authorization: Bearer <jeton API>` (jeton visible "
                 "dans « Comptes → Mon compte »).\n\n**Quotas** : aucun quota d'appels ; seuls les traitements "
                 "consomment le crédit surfacique de la licence. **Limites** : 20 Go par fichier image "
                 "(paramétrable) ; 50 000 détections par requête de lecture (utiliser `bbox`)."),
)
STATIC = os.path.join(os.path.dirname(__file__), "static")
app.mount("/static", StaticFiles(directory=STATIC), name="static")

CSP = ("default-src 'self'; img-src 'self' data: blob: https://*.tile.openstreetmap.org https://tile.openstreetmap.org "
       "https://server.arcgisonline.com; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    # Protection CSRF : toute requête modifiante authentifiée par cookie doit porter l'en-tête applicatif
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.url.path.startswith("/api/") \
            and not request.headers.get("authorization", "").lower().startswith("bearer ") \
            and request.headers.get(CSRF_HEADER) != APP_NAME:
        return JSONResponse({"detail": "Requête refusée (protection CSRF)."}, status_code=403)
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if config.COOKIE_SECURE:
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if not request.url.path.startswith(("/docs", "/redoc", "/openapi")):
        resp.headers.setdefault("Content-Security-Policy", CSP)
    if request.url.path.startswith("/api/"):
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp


# --------------------------------------------------------------------------- dépendances
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    return (fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "")) or ""


PW_FREE_PATHS = ("/api/me", "/api/me/password", "/api/auth/logout", "/api/license/public")


def _authenticate(request: Request, db) -> User | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return db.query(User).filter_by(api_token=auth[7:].strip(), active=True).first()
    tok = request.cookies.get("session")
    if not tok:
        return None
    try:
        data = signer.loads(tok, max_age=config.SESSION_HOURS * 3600)
        u = db.query(User).filter_by(id=data["u"], active=True).first()
        return u if u and u.session_version == data.get("v") else None
    except (BadSignature, KeyError, TypeError):
        return None


def current_user(request: Request, db=Depends(get_db)) -> User:
    user = _authenticate(request, db)
    if not user:
        raise HTTPException(401, "Authentification requise")
    if user.must_change_password and request.url.path not in PW_FREE_PATHS:
        raise HTTPException(403, "Changement de mot de passe obligatoire avant de continuer.")
    if user.role == "fournisseur" and not _support_path_allowed(request, db):
        raise HTTPException(403, "Accès du support aux données non autorisé. Un administrateur DRANEF "
                                 "doit autoriser l'accès temporaire (page Assistance).")
    return user


def _support_path_allowed(request: Request, db) -> bool:
    p = request.url.path
    if p.startswith(("/api/tickets", "/api/me", "/api/auth", "/api/license", "/api/health", "/api/system")):
        return True
    lic = db.query(License).first()
    return bool(lic.support_access_until and lic.support_access_until > now())


def admin_user(user: User = Depends(current_user)) -> User:
    if user.role != "administrateur":
        raise HTTPException(403, "Réservé à l'administrateur")
    return user


def writable(user: User = Depends(current_user), db=Depends(get_db)) -> User:
    """Opérations interdites après l'échéance (lecture seule) ou à la clôture."""
    phase = services.license_status(db)["phase"]
    if phase == "close":
        raise HTTPException(403, "Licence clôturée : la période de consultation est terminée.")
    return user


def processing_allowed(user: User = Depends(writable), db=Depends(get_db)) -> User:
    st = services.license_status(db)
    if st["phase"] != "active":
        raise HTTPException(403, "Licence échue : import et traitements désactivés. Consultation et export "
                                 f"disponibles jusqu'au {st['fin_consultation'][:10]}.")
    return user


def readable(user: User = Depends(current_user), db=Depends(get_db)) -> User:
    if services.license_status(db)["phase"] == "close" and user.role != "administrateur":
        raise HTTPException(403, "Licence clôturée : la période de consultation est terminée.")
    return user


def get_or_404(db, model, id_):
    obj = db.get(model, id_)
    if not obj:
        raise HTTPException(404, f"{model.__name__} introuvable")
    return obj


def owner_or_admin(user: User, owner_id):
    if user.role != "administrateur" and owner_id != user.id:
        raise HTTPException(403, "Seuls l'auteur et l'administrateur peuvent supprimer cet élément.")


def audit(db, request: Request, username: str, event: str, user_id=None):
    db.add(AuthLog(username=username, user_id=user_id, event=event, ip=client_ip(request),
                   user_agent=(request.headers.get("user-agent") or "")[:250]))


def user_dict(u: User, with_token=False):
    d = {"id": u.id, "username": u.username, "full_name": u.full_name, "email": u.email, "role": u.role,
         "active": u.active, "must_change_password": u.must_change_password,
         "locked": bool(u.locked_until and u.locked_until > now()),
         "last_login": u.last_login.isoformat(timespec="minutes") if u.last_login else None}
    if with_token:
        d["api_token"] = u.api_token
    return d


# --------------------------------------------------------------------------- pages
@app.get("/", include_in_schema=False)
def index():
    return FileResponse(os.path.join(STATIC, "index.html"), headers={"Cache-Control": "no-cache"})


@app.get("/api/health", tags=["Système"])
def health():
    return {"status": "ok", "app": APP_NAME, "version": APP_VERSION}


@app.get("/api/system", tags=["Système"], summary="Informations publiques de la plateforme")
def system_info():
    return {"app": APP_NAME, "version": APP_VERSION, "fournisseur": config.VENDOR_NAME,
            "support_email": config.SUPPORT_EMAIL, "support_tel": config.SUPPORT_PHONE,
            "titulaire": config.LICENSE_HOLDER, "reference": config.LICENSE_REFERENCE,
            "hebergeur": config.HOSTING_PROVIDER, "pays_stockage": config.HOSTING_COUNTRY,
            "pays_traitement": config.PROCESSING_COUNTRY, "retention_jours": config.RETENTION_DAYS,
            "taille_max_go": config.MAX_UPLOAD_GB, "formats": ["GeoTIFF", "COG", "JPEG2000", "ERDAS IMG", "VRT"],
            "mdp_longueur_min": config.PASSWORD_MIN_LENGTH, "session_heures": config.SESSION_HOURS}


# --------------------------------------------------------------------------- authentification
class LoginIn(BaseModel):
    username: str
    password: str


@app.post("/api/auth/login", tags=["Authentification"])
def login(body: LoginIn, request: Request, db=Depends(get_db)):
    uname = body.username.strip().lower()
    u = db.query(User).filter(func.lower(User.username) == uname).first()
    generic = "Identifiant ou mot de passe incorrect."
    if u and u.locked_until and u.locked_until > now():
        mins = int((u.locked_until - now()).total_seconds() // 60) + 1
        audit(db, request, uname, "tentative_compte_verrouille", u.id)
        db.commit()
        raise HTTPException(423, f"Compte temporairement verrouillé après plusieurs échecs. Réessayez dans {mins} min "
                                 "ou contactez l'administrateur.")
    if not u or not u.active or not services.check_password(body.password, u.password_hash):
        if u:
            u.failed_attempts = (u.failed_attempts or 0) + 1
            left = config.LOGIN_MAX_ATTEMPTS - u.failed_attempts
            if left <= 0:
                u.locked_until = now() + dt.timedelta(minutes=config.LOCKOUT_MINUTES)
                u.failed_attempts = 0
                audit(db, request, uname, "verrouillage", u.id)
                db.commit()
                log.warning("Compte %s verrouillé (%s)", uname, client_ip(request))
                raise HTTPException(423, f"Trop de tentatives : compte verrouillé {config.LOCKOUT_MINUTES} min.")
            audit(db, request, uname, "echec", u.id)
            db.commit()
            if left <= 2:
                raise HTTPException(401, f"{generic} Attention : {left} tentative(s) avant verrouillage.")
        else:
            audit(db, request, uname, "echec")
            db.commit()
        raise HTTPException(401, generic)
    u.failed_attempts, u.locked_until, u.last_login = 0, None, now()
    audit(db, request, u.username, "connexion", u.id)
    db.commit()
    r = JSONResponse(user_dict(u))
    r.set_cookie("session", signer.dumps({"u": u.id, "v": u.session_version}), httponly=True, samesite="strict",
                 secure=config.COOKIE_SECURE, max_age=config.SESSION_HOURS * 3600)
    return r


@app.post("/api/auth/logout", tags=["Authentification"])
def logout(request: Request, db=Depends(get_db)):
    u = _authenticate(request, db)
    if u:
        audit(db, request, u.username, "deconnexion", u.id)
        db.commit()
    r = JSONResponse({"ok": True})
    r.delete_cookie("session")
    return r


@app.get("/api/me", tags=["Authentification"])
def me(user: User = Depends(current_user)):
    return user_dict(user, with_token=True)


class PwIn(BaseModel):
    old: str
    new: str


@app.post("/api/me/password", tags=["Authentification"])
def change_pw(body: PwIn, request: Request, user: User = Depends(current_user), db=Depends(get_db)):
    u = db.get(User, user.id)
    if not services.check_password(body.old, u.password_hash):
        raise HTTPException(400, "Mot de passe actuel incorrect.")
    if body.new == body.old:
        raise HTTPException(400, "Le nouveau mot de passe doit être différent de l'actuel.")
    errs = services.password_problems(body.new, u.username)
    if errs:
        raise HTTPException(400, "Le mot de passe doit contenir " + ", ".join(errs) + ".")
    u.password_hash = services.hash_password(body.new)
    u.must_change_password, u.password_changed_at = False, now()
    u.session_version = (u.session_version or 1) + 1
    audit(db, request, u.username, "mot_de_passe", u.id)
    db.commit()
    r = JSONResponse({"ok": True})
    r.set_cookie("session", signer.dumps({"u": u.id, "v": u.session_version}), httponly=True, samesite="strict",
                 secure=config.COOKIE_SECURE, max_age=config.SESSION_HOURS * 3600)
    return r


@app.post("/api/me/token", tags=["Authentification"], summary="Régénérer mon jeton API")
def regen_token(user: User = Depends(current_user), db=Depends(get_db)):
    u = db.get(User, user.id)
    u.api_token = uuid.uuid4().hex
    db.commit()
    return {"api_token": u.api_token}


# --------------------------------------------------------------------------- licence
@app.get("/api/license", tags=["Licence"])
def license_info(user: User = Depends(current_user), db=Depends(get_db)):
    st = services.license_status(db)
    rows = (db.query(Project.name, Consumption.project_id, func.sum(Consumption.area_ha))
            .join(Project, Project.id == Consumption.project_id).group_by(Consumption.project_id, Project.name).all())
    st["par_projet"] = [{"projet": n, "project_id": pid, "consomme_ha": round(a or 0, 4)} for n, pid, a in rows]
    lic = db.query(License).first()
    st["acces_support_jusqu_au"] = (lic.support_access_until.isoformat(timespec="minutes")
                                    if lic.support_access_until and lic.support_access_until > now() else None)
    return st


@app.get("/api/license/consumption", tags=["Licence"])
def consumption(user: User = Depends(readable), db=Depends(get_db), format: str = "json"):
    q = (db.query(Consumption, Project.name, Image.filename, Image.acquisition_date, User.username)
         .outerjoin(Project, Project.id == Consumption.project_id)
         .outerjoin(Image, Image.id == Consumption.image_id)
         .outerjoin(User, User.id == Consumption.user_id)
         .order_by(Consumption.id))
    lic = db.query(License).first()
    solde = lic.credit_ha
    rows = []
    for c, pname, fname, adate, uname in q:
        solde -= c.area_ha
        rows.append({"id": c.id, "date": c.created_at.isoformat(sep=" ", timespec="minutes"), "projet": pname,
                     "traitement": c.job_id, "image": fname, "date_acquisition": adate, "type": c.kind,
                     "hectares": round(c.area_ha, 4), "solde_apres_ha": round(solde, 4),
                     "utilisateur": uname, "commentaire": c.comment})
    if format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(["Licence", lic.numero, "Titulaire", lic.titulaire])
        w.writerow(["Crédit initial (ha)", lic.credit_ha, "Solde (ha)", round(solde, 4)])
        w.writerow([])
        cols = ["id", "date", "projet", "traitement", "image", "date_acquisition", "type", "hectares",
                "solde_apres_ha", "utilisateur", "commentaire"]
        w.writerow(cols)
        for r in rows:
            w.writerow([r[c] for c in cols])
        return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=historique_consommation.csv"})
    return rows


def _logo_tag(height=70):
    return f'<img src="/static/img/anef_logo.png" alt="ANEF" style="height:{height}px">'


@app.get("/licence/justificatif", include_in_schema=False)
def license_certificate(request: Request, db=Depends(get_db)):
    user = _authenticate(request, db)
    if not user:
        return HTMLResponse('<meta http-equiv="refresh" content="0;url=/">', status_code=401)
    lic = db.query(License).first()
    st = services.license_status(db)
    users = db.query(User).filter(User.role != "fournisseur").order_by(User.id).all()
    trs = "".join(f"<tr><td>{i + 1}</td><td>{u.username}</td><td>{u.full_name}</td><td>{u.role}</td>"
                  f"<td>{'actif' if u.active else 'inactif'}</td></tr>" for i, u in enumerate(users))
    return HTMLResponse(f"""<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8">
<title>Justificatif de licence {lic.numero}</title><style>
body{{font-family:"Segoe UI",Calibri,sans-serif;max-width:820px;margin:30px auto;color:#1c2b22;line-height:1.5}}
.top{{display:flex;justify-content:space-between;align-items:center;border-bottom:3px solid #2D594A;padding-bottom:12px}}
h1{{font-size:21px;color:#2D594A;margin:22px 0 12px}} table{{border-collapse:collapse;width:100%}}
td,th{{border:1px solid #c9d3cc;padding:6px 10px;text-align:left;font-size:13.5px}} th{{background:#eef3ef}}
.k{{width:38%;font-weight:600;background:#f6f8f6}} .foot{{margin-top:36px;font-size:12px;color:#555}}
.sign{{margin-top:40px;display:flex;justify-content:space-between;font-size:13px}}
button{{position:fixed;top:14px;right:14px;padding:8px 14px}} @media print{{button{{display:none}}}}</style></head><body>
<button onclick="print()">Imprimer / PDF</button>
<div class="top">{_logo_tag(78)}<div style="text-align:right;font-size:13px"><b>{lic.titulaire}</b><br>{lic.reference}<br>
N° {lic.numero}</div></div>
<h1>Justificatif de licence — {APP_NAME}</h1>
<table>
<tr><td class=k>N° de licence</td><td>{lic.numero}</td></tr>
<tr><td class=k>Titulaire</td><td>{lic.titulaire}</td></tr>
<tr><td class=k>Référence de la commande</td><td>{lic.reference}</td></tr>
<tr><td class=k>Fournisseur</td><td>{config.VENDOR_NAME}</td></tr>
<tr><td class=k>Objet</td><td>Licence d'utilisation de la solution d'intelligence artificielle de détection, segmentation et comptage des potets sur orthophotographies de drone</td></tr>
<tr><td class=k>Date d'activation</td><td>{lic.activated_at:%d/%m/%Y à %H:%M}</td></tr>
<tr><td class=k>Date d'expiration</td><td>{lic.expires_at:%d/%m/%Y à %H:%M} ({lic.validity_months} mois)</td></tr>
<tr><td class=k>Crédit initial</td><td>{lic.credit_ha:,.0f} hectares cumulés</td></tr>
<tr><td class=k>Solde au {now():%d/%m/%Y}</td><td>{st['solde_ha']:,.4f} ha</td></tr>
<tr><td class=k>Comptes nominatifs</td><td>{lic.max_accounts} (1 administrateur + {lic.max_accounts - 1} utilisateurs), utilisables simultanément, réaffectables sans frais</td></tr>
<tr><td class=k>Échéance</td><td>Épuisement du crédit ou expiration des {lic.validity_months} mois, la première des deux échéances atteinte. Aucun renouvellement ni facturation automatique.</td></tr>
<tr><td class=k>Conservation et export</td><td>Accès de consultation et d'export maintenu au moins {config.RETENTION_DAYS} jours après la mise à disposition des derniers résultats ou après l'échéance si plus tardive.</td></tr>
<tr><td class=k>Hébergement</td><td>{config.HOSTING_PROVIDER} — stockage : {config.HOSTING_COUNTRY} ; traitement : {config.PROCESSING_COUNTRY}</td></tr>
</table>
<h1 style="font-size:16px">Comptes nominatifs</h1>
<table><tr><th>#</th><th>Identifiant</th><th>Nom</th><th>Rôle</th><th>État</th></tr>{trs}</table>
<div class="sign"><div>Pour le fournisseur<br><br><br>Signature et cachet</div><div>Pour la DRANEF de l'Oriental<br><br><br>Signature et cachet</div></div>
<p class=foot>Document généré le {now():%d/%m/%Y à %H:%M} par {APP_NAME} {APP_VERSION}.</p>
</body></html>""")


@app.post("/api/license/support-access", tags=["Licence"],
          summary="Autoriser (ou révoquer) l'accès temporaire du support du fournisseur aux données")
def support_access(hours: int = 24, request: Request = None, admin: User = Depends(admin_user), db=Depends(get_db)):
    lic = db.query(License).first()
    if hours <= 0:
        lic.support_access_until, lic.support_access_by = None, None
        audit(db, request, admin.username, "acces_support_revoque", admin.id)
    else:
        lic.support_access_until, lic.support_access_by = now() + dt.timedelta(hours=min(hours, 168)), admin.id
        audit(db, request, admin.username, f"acces_support_autorise_{hours}h", admin.id)
    db.commit()
    return {"acces_support_jusqu_au": lic.support_access_until.isoformat(timespec="minutes")
            if lic.support_access_until else None}


# --------------------------------------------------------------------------- comptes
class UserIn(BaseModel):
    username: str | None = None
    full_name: str | None = None
    email: str | None = None
    password: str | None = None
    active: bool | None = None


@app.get("/api/users", tags=["Comptes"])
def list_users(user: User = Depends(current_user), db=Depends(get_db)):
    return [user_dict(u) for u in db.query(User).order_by(User.id)]


@app.put("/api/users/{uid}", tags=["Comptes"], summary="Réaffecter un compte à un agent")
def update_user(uid: int, body: UserIn, request: Request, admin: User = Depends(admin_user), db=Depends(get_db)):
    u = get_or_404(db, User, uid)
    changed = []
    if body.username and body.username != u.username:
        if db.query(User).filter(func.lower(User.username) == body.username.lower()).first():
            raise HTTPException(400, "Identifiant déjà utilisé")
        u.username = body.username.strip()
        changed.append("identifiant")
    for k in ("full_name", "email"):
        if getattr(body, k) is not None and getattr(body, k) != getattr(u, k):
            setattr(u, k, getattr(body, k))
            changed.append(k)
    if body.active is not None and u.id != admin.id:
        u.active = body.active
        u.session_version = (u.session_version or 1) + 1
        changed.append("etat")
    if body.password:
        errs = services.password_problems(body.password, u.username)
        if errs:
            raise HTTPException(400, "Mot de passe provisoire : " + ", ".join(errs) + ".")
        u.password_hash = services.hash_password(body.password)
        u.must_change_password = True          # l'agent choisit son propre mot de passe
        u.api_token = uuid.uuid4().hex         # révocation de l'ancien jeton
        u.session_version = (u.session_version or 1) + 1
        u.failed_attempts, u.locked_until = 0, None
        changed.append("mot_de_passe")
    audit(db, request, u.username, "reaffectation:" + ",".join(changed), admin.id)
    db.commit()
    return user_dict(u)


@app.post("/api/users/{uid}/unlock", tags=["Comptes"], summary="Déverrouiller un compte")
def unlock_user(uid: int, request: Request, admin: User = Depends(admin_user), db=Depends(get_db)):
    u = get_or_404(db, User, uid)
    u.failed_attempts, u.locked_until = 0, None
    audit(db, request, u.username, "deverrouillage", admin.id)
    db.commit()
    return user_dict(u)


@app.post("/api/users", tags=["Comptes"])
def create_user(body: UserIn, admin: User = Depends(admin_user), db=Depends(get_db)):
    lic = db.query(License).first()
    if db.query(User).filter(User.role != "fournisseur").count() >= lic.max_accounts:
        raise HTTPException(400, f"La licence comprend {lic.max_accounts} comptes : réaffectez un compte existant.")
    if not body.username or not body.password or services.password_problems(body.password, body.username):
        raise HTTPException(400, "Identifiant et mot de passe provisoire conforme requis.")
    u = User(username=body.username, full_name=body.full_name or "", email=body.email or "",
             password_hash=services.hash_password(body.password), must_change_password=True)
    db.add(u)
    db.commit()
    return user_dict(u)


@app.get("/api/security/log", tags=["Comptes"], summary="Journal de sécurité (connexions, échecs, verrouillages)")
def security_log(admin: User = Depends(admin_user), db=Depends(get_db), limit: int = 300):
    return [{"date": e.at.isoformat(sep=" ", timespec="seconds"), "utilisateur": e.username, "evenement": e.event,
             "ip": e.ip, "navigateur": e.user_agent} for e in
            db.query(AuthLog).order_by(AuthLog.id.desc()).limit(min(limit, 5000))]


# --------------------------------------------------------------------------- projets
class ProjectIn(BaseModel):
    name: str
    description: str = ""
    province: str = ""


def _project_counts(db):
    n = dict(db.query(Detection.project_id, func.count()).filter(Detection.state == "actif")
             .group_by(Detection.project_id).all())
    c = dict(db.query(Consumption.project_id, func.sum(Consumption.area_ha)).group_by(Consumption.project_id).all())
    return n, c


def project_dict(db, p: Project, counts=None):
    n, c = counts or _project_counts(db)
    return {"id": p.id, "name": p.name, "description": p.description, "province": p.province,
            "created_at": p.created_at.isoformat(timespec="minutes"), "n_images": len(p.images),
            "n_zones": len(p.zones), "n_potets": n.get(p.id, 0), "consomme_ha": round(c.get(p.id) or 0, 4)}


@app.get("/api/projects", tags=["Projets"])
def list_projects(user: User = Depends(readable), db=Depends(get_db)):
    counts = _project_counts(db)
    return [project_dict(db, p, counts) for p in db.query(Project).order_by(Project.id.desc())]


@app.post("/api/projects", tags=["Projets"])
def create_project(body: ProjectIn, user: User = Depends(processing_allowed), db=Depends(get_db)):
    if not body.name.strip():
        raise HTTPException(400, "Nom du projet requis")
    p = Project(name=body.name.strip(), description=body.description, province=body.province, created_by=user.id)
    db.add(p)
    db.commit()
    return project_dict(db, p)


def image_dict(i: Image):
    return {"id": i.id, "filename": i.filename, "size_mb": i.size_mb, "crs": i.crs, "gsd_cm": i.gsd_cm,
            "width": i.width, "height": i.height, "bands": i.bands, "footprint_ha": i.footprint_ha,
            "acquisition_date": i.acquisition_date, "bounds": geo.load(i.footprint_wkt).bounds,
            "uploaded_at": i.uploaded_at.isoformat(timespec="minutes"), "uploaded_by": i.uploaded_by,
            "conforme_gsd": i.gsd_cm is not None and i.gsd_cm <= 2.0 + 1e-6}


def zone_dict(z: Zone, counts=None):
    return {"id": z.id, "name": z.name, "parcel_id": z.parcel_id, "area_ha": round(z.area_ha, 4),
            "source": z.source, "validated": z.validated, "n_potets": (counts or {}).get(z.id, 0),
            "created_by": z.created_by, "geometry": mapping(geo.load(z.geometry_wkt))}


def _zone_counts(db, pid, image_id=None):
    q = db.query(Detection.zone_id, func.count()).filter(Detection.project_id == pid, Detection.state == "actif")
    if image_id:
        q = q.filter(Detection.image_id == image_id)
    return dict(q.group_by(Detection.zone_id).all())


@app.get("/api/projects/{pid}", tags=["Projets"])
def get_project(pid: int, user: User = Depends(readable), db=Depends(get_db)):
    p = get_or_404(db, Project, pid)
    d = project_dict(db, p)
    d["images"] = [image_dict(i) for i in p.images]
    zc = _zone_counts(db, pid)
    d["zones"] = [zone_dict(z, zc) for z in p.zones]
    return d


@app.put("/api/projects/{pid}", tags=["Projets"])
def update_project(pid: int, body: ProjectIn, user: User = Depends(writable), db=Depends(get_db)):
    p = get_or_404(db, Project, pid)
    p.name, p.description, p.province = body.name.strip() or p.name, body.description, body.province
    db.commit()
    return project_dict(db, p)


@app.delete("/api/projects/{pid}", tags=["Projets"])
def delete_project(pid: int, admin: User = Depends(admin_user), db=Depends(get_db)):
    p = get_or_404(db, Project, pid)
    if db.query(Job).filter(Job.project_id == pid, Job.status.in_(["en_attente", "en_cours"])).count():
        raise HTTPException(409, "Un traitement est en cours sur ce projet.")
    for img in p.images:
        try:
            os.remove(img.path)
        except OSError:
            pass
    db.query(Detection).filter_by(project_id=pid).delete()
    db.query(Evaluation).filter_by(project_id=pid).delete()
    db.delete(p)
    db.commit()
    log.info("Projet %s supprimé par %s", pid, admin.username)
    return {"ok": True}


# --------------------------------------------------------------------------- images
@app.post("/api/projects/{pid}/images", tags=["Images"],
          summary="Importer une orthophotographie géoréférencée (GeoTIFF/COG, JPEG2000, IMG)")
async def upload_image(pid: int, file: UploadFile = File(...), acquisition_date: str = Form(""),
                       user: User = Depends(processing_allowed), db=Depends(get_db)):
    get_or_404(db, Project, pid)
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in FORMATS:
        raise HTTPException(400, f"Format non pris en charge ({ext or 'inconnu'}). Formats : GeoTIFF, COG, JPEG2000, IMG.")
    if acquisition_date:
        try:
            dt.date.fromisoformat(acquisition_date)
        except ValueError:
            raise HTTPException(400, "Date d'acquisition invalide (AAAA-MM-JJ)")
    dest_dir = os.path.join(DATA_DIR, "images", str(pid))
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, f"{uuid.uuid4().hex[:8]}_{safe_name(os.path.splitext(file.filename)[0])}{ext}")
    size = 0
    with open(dest, "wb") as out:
        while chunk := await file.read(8 * 1024 * 1024):
            size += len(chunk)
            if size > config.MAX_UPLOAD_GB * 1024 ** 3:
                out.close()
                os.remove(dest)
                raise HTTPException(413, f"Fichier supérieur à {config.MAX_UPLOAD_GB:g} Go : fractionnez-le.")
            out.write(chunk)
    try:
        info = geo.raster_info(dest)
    except Exception as e:
        os.remove(dest)
        raise HTTPException(400, f"Fichier illisible ou non géoréférencé : {e}")
    try:
        with rasterio.open(dest, "r+") as ds:
            if not ds.overviews(1):
                ds.build_overviews([2, 4, 8, 16, 32, 64], Resampling.average)
    except Exception:
        log.warning("Pyramides non créées pour %s", dest)
    img = Image(project_id=pid, filename=file.filename, path=dest, size_mb=round(size / 1024 ** 2, 2),
                uploaded_by=user.id, **{**info, "acquisition_date": acquisition_date or info["acquisition_date"]
                                        or dt.date.today().isoformat()})
    db.add(img)
    db.commit()
    log.info("Image %s importée (%s Mo, GSD %s cm) par %s", file.filename, img.size_mb, img.gsd_cm, user.username)
    return image_dict(img)


@app.put("/api/images/{iid}", tags=["Images"], summary="Corriger la date d'acquisition")
def update_image(iid: int, acquisition_date: str = Form(...), user: User = Depends(writable), db=Depends(get_db)):
    img = get_or_404(db, Image, iid)
    try:
        dt.date.fromisoformat(acquisition_date)
    except ValueError:
        raise HTTPException(400, "Date invalide (AAAA-MM-JJ)")
    img.acquisition_date = acquisition_date
    db.query(Detection).filter_by(image_id=iid).update({"acquisition_date": acquisition_date})
    db.commit()
    return image_dict(img)


@app.delete("/api/images/{iid}", tags=["Images"])
def delete_image(iid: int, user: User = Depends(writable), db=Depends(get_db)):
    img = get_or_404(db, Image, iid)
    owner_or_admin(user, img.uploaded_by)
    if db.query(Job).filter(Job.image_id == iid, Job.status.in_(["en_attente", "en_cours"])).count():
        raise HTTPException(409, "Un traitement est en cours sur cette image.")
    db.query(Detection).filter_by(image_id=iid).delete()
    try:
        os.remove(img.path)
    except OSError:
        pass
    db.delete(img)
    db.commit()
    return {"ok": True}


@app.get("/tiles/{iid}/{z}/{x}/{y}.png", include_in_schema=False)
def tile(iid: int, z: int, x: int, y: int, request: Request, db=Depends(get_db)):
    if not _authenticate(request, db):
        raise HTTPException(401)
    img = get_or_404(db, Image, iid)
    if z > 25 or z < 0:
        return Response(geo.empty_png(), media_type="image/png")
    return Response(geo.render_tile(img.path, z, x, y), media_type="image/png",
                    headers={"Cache-Control": "private, max-age=86400"})


# --------------------------------------------------------------------------- zones d'intérêt
class ZoneIn(BaseModel):
    name: str
    geometry: dict


@app.post("/api/projects/{pid}/zones", tags=["Zones d'intérêt"], summary="Créer une zone dessinée")
def create_zone(pid: int, body: ZoneIn, user: User = Depends(writable), db=Depends(get_db)):
    get_or_404(db, Project, pid)
    try:
        g = shape(body.geometry)
    except Exception:
        raise HTTPException(400, "Géométrie invalide")
    if not g.is_valid:
        g = g.buffer(0)
    if g.is_empty or g.geom_type not in ("Polygon", "MultiPolygon"):
        raise HTTPException(400, "La zone doit être un polygone valide")
    z = Zone(project_id=pid, name=body.name, parcel_id=body.name, geometry_wkt=g.wkt,
             area_ha=geo.area_ha(g), source="dessin", created_by=user.id)
    db.add(z)
    db.commit()
    return zone_dict(z)


@app.post("/api/projects/{pid}/zones/import", tags=["Zones d'intérêt"],
          summary="Importer des limites de parcelles (GeoJSON, KML, Shapefile zippé)")
async def import_zones(pid: int, file: UploadFile = File(...), user: User = Depends(writable), db=Depends(get_db)):
    get_or_404(db, Project, pid)
    try:
        items = parse_zones(file.filename, await file.read())
    except Exception as e:
        raise HTTPException(400, f"Import impossible : {e}")
    out = []
    for pid_, g in items:
        z = Zone(project_id=pid, name=pid_, parcel_id=pid_, geometry_wkt=g.wkt, area_ha=geo.area_ha(g),
                 source="import", created_by=user.id)
        db.add(z)
        db.flush()
        out.append(z)
    db.commit()
    return [zone_dict(z) for z in out]


@app.put("/api/zones/{zid}", tags=["Zones d'intérêt"], summary="Renommer une zone")
def rename_zone(zid: int, name: str = Form(...), user: User = Depends(writable), db=Depends(get_db)):
    z = get_or_404(db, Zone, zid)
    z.name = z.parcel_id = name.strip() or z.parcel_id
    db.commit()
    return zone_dict(z)


@app.delete("/api/zones/{zid}", tags=["Zones d'intérêt"])
def delete_zone(zid: int, user: User = Depends(writable), db=Depends(get_db)):
    z = get_or_404(db, Zone, zid)
    owner_or_admin(user, z.created_by)
    db.query(Detection).filter_by(zone_id=zid).delete()
    db.delete(z)
    db.commit()
    return {"ok": True}


@app.post("/api/zones/{zid}/validate", tags=["Contrôle qualité"], summary="Valider (ou dévalider) une zone")
def validate_zone(zid: int, validated: bool = True, user: User = Depends(writable), db=Depends(get_db)):
    z = get_or_404(db, Zone, zid)
    z.validated = validated
    z.validated_by, z.validated_at = (user.id, now()) if validated else (None, None)
    n = 0
    if validated:
        n = (db.query(Detection).filter_by(zone_id=zid, state="actif", validation="non_valide")
             .update({"validation": "valide"}))
    db.add(EditLog(detection_uid="*", zone_id=zid, action="validation_zone" if validated else "devalidation_zone",
                   after=json.dumps({"n_valides": n}), user_id=user.id))
    db.commit()
    return zone_dict(z, _zone_counts(db, z.project_id))


# --------------------------------------------------------------------------- traitements
class JobIn(BaseModel):
    image_id: int
    zone_ids: list[int]
    params: dict | None = None


def job_dict(j: Job):
    return {"id": j.id, "project_id": j.project_id, "image_id": j.image_id,
            "zone_ids": [int(x) for x in j.zone_ids.split(",")], "status": j.status, "progress": j.progress,
            "message": j.message, "analyse_ha": j.area_analyzed_ha, "decompte_ha": j.area_charged_ha,
            "model_version": j.model_version, "n_detections": j.n_detections,
            "created_at": j.created_at.isoformat(timespec="seconds"),
            "duree_s": round((j.finished_at - j.started_at).total_seconds(), 1)
            if j.finished_at and j.started_at else None}


def _load_job_inputs(db, body: JobIn):
    img = get_or_404(db, Image, body.image_id)
    zones = [get_or_404(db, Zone, z) for z in body.zone_ids]
    if not zones:
        raise HTTPException(400, "Sélectionnez au moins une zone d'intérêt")
    if any(z.project_id != img.project_id for z in zones):
        raise HTTPException(400, "Zones et image de projets différents")
    return img, zones


@app.post("/api/jobs/estimate", tags=["Traitements"], summary="Estimer la surface décomptée avant lancement")
def estimate(body: JobIn, user: User = Depends(readable), db=Depends(get_db)):
    img, zones = _load_job_inputs(db, body)
    e = services.estimate_charge(db, img, zones)
    st = services.license_status(db)
    return {k: v for k, v in e.items() if k not in ("target", "new")} | {
        "solde_ha": st["solde_ha"], "solde_apres_ha": round(st["solde_ha"] - e["a_decompter_ha"], 4),
        "autorise": st["nouveaux_traitements_autorises"] and e["a_decompter_ha"] <= st["solde_ha"] + 1e-6,
        "phase": st["phase"]}


@app.post("/api/jobs", tags=["Traitements"], summary="Lancer la détection sur des zones d'une orthophoto")
def create_job(body: JobIn, user: User = Depends(writable), db=Depends(get_db)):
    img, zones = _load_job_inputs(db, body)
    if db.query(Job).filter(Job.image_id == img.id, Job.status.in_(["en_attente", "en_cours"])).count():
        raise HTTPException(409, "Un traitement est déjà en cours sur cette image : attendez sa fin.")
    try:
        j = services.launch_job(db, user, img, zones, body.params)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return job_dict(j)


@app.get("/api/jobs", tags=["Traitements"])
def list_jobs(project_id: int | None = None, user: User = Depends(readable), db=Depends(get_db)):
    q = db.query(Job)
    if project_id:
        q = q.filter_by(project_id=project_id)
    return [job_dict(j) for j in q.order_by(Job.id.desc()).limit(200)]


@app.get("/api/jobs/{jid}", tags=["Traitements"])
def get_job(jid: int, user: User = Depends(readable), db=Depends(get_db)):
    return job_dict(get_or_404(db, Job, jid))


# --------------------------------------------------------------------------- résultats & contrôle qualité
def _zone_names(db, pid):
    return {z.id: z.parcel_id or z.name for z in db.query(Zone).filter_by(project_id=pid)}


MAX_FEATURES = 50_000


@app.get("/api/projects/{pid}/detections", tags=["Résultats"],
         summary="Détections (GeoJSON). bbox=ouest,sud,est,nord pour limiter à l'emprise affichée")
def detections(pid: int, image_id: int | None = None, zone_id: int | None = None, bbox: str | None = None,
               include_deleted: bool = False, limit: int = MAX_FEATURES,
               user: User = Depends(readable), db=Depends(get_db)):
    q = db.query(Detection).filter(Detection.project_id == pid)
    q = q.filter(Detection.state.in_(["actif", "supprime"] if include_deleted else ["actif"]))
    if image_id:
        q = q.filter(Detection.image_id == image_id)
    if zone_id:
        q = q.filter(Detection.zone_id == zone_id)
    if bbox:
        try:
            w, s, e, n = (float(v) for v in bbox.split(","))
        except ValueError:
            raise HTTPException(400, "bbox : ouest,sud,est,nord")
        q = q.filter(Detection.lon.between(w, e), Detection.lat.between(s, n))
    limit = max(1, min(limit, MAX_FEATURES))
    rows = q.limit(limit + 1).all()
    names = _zone_names(db, pid)
    return {"type": "FeatureCollection", "tronque": len(rows) > limit,
            "features": [services.det_feature(d, names) for d in rows[:limit]]}


@app.get("/api/projects/{pid}/stats", tags=["Résultats"], summary="Totaux par parcelle")
def stats(pid: int, image_id: int | None = None, user: User = Depends(readable), db=Depends(get_db)):
    q = (db.query(Detection.zone_id, func.count(),
                  func.sum(case((Detection.validation == "valide", 1), else_=0)),
                  func.sum(case((Detection.validation == "rejete", 1), else_=0)),
                  func.sum(case((Detection.source == "manuel", 1), else_=0)),
                  func.sum(case((Detection.modified.is_(True), 1), else_=0)),
                  func.avg(Detection.score))
         .filter(Detection.project_id == pid, Detection.state == "actif"))
    if image_id:
        q = q.filter(Detection.image_id == image_id)
    agg = {r[0]: r[1:] for r in q.group_by(Detection.zone_id).all()}
    out = []
    for z in db.query(Zone).filter_by(project_id=pid).order_by(Zone.parcel_id):
        n, v, rj, m, md, sc = agg.get(z.id, (0, 0, 0, 0, 0, None))
        out.append({"zone_id": z.id, "id_parcelle": z.parcel_id, "surface_ha": round(z.area_ha, 4),
                    "nb_potets": n, "densite_ha": round(n / z.area_ha, 1) if z.area_ha else None,
                    "valides": v or 0, "rejetes": rj or 0, "manuels": m or 0, "modifies": md or 0,
                    "score_moyen": round(sc, 3) if sc is not None else None, "zone_validee": z.validated})
    return out


class DetIn(BaseModel):
    image_id: int
    zone_id: int
    geometry: dict


def _det_or_404(db, uid):
    d = db.query(Detection).filter_by(uid=uid).first()
    if not d:
        raise HTTPException(404, "Détection introuvable")
    return d


@app.post("/api/detections", tags=["Contrôle qualité"], summary="Ajouter manuellement un potet")
def add_detection(body: DetIn, user: User = Depends(writable), db=Depends(get_db)):
    img = get_or_404(db, Image, body.image_id)
    z = get_or_404(db, Zone, body.zone_id)
    g = shape(body.geometry)
    if not g.is_valid:
        g = g.buffer(0)
    c = g.centroid
    d = Detection(project_id=img.project_id, image_id=img.id, zone_id=z.id, geometry_wkt=g.wkt, original_wkt=None,
                  lon=c.x, lat=c.y, area_m2=round(geo.area_m2(g), 4), score=1.0, source="manuel",
                  validation="valide", model_version="manuel", acquisition_date=img.acquisition_date)
    db.add(d)
    db.flush()
    services.log_edit(db, d, "ajout", None, body.geometry, user)
    db.commit()
    return services.det_feature(d, _zone_names(db, img.project_id))


class DetUpd(BaseModel):
    geometry: dict | None = None
    validation: str | None = None


@app.put("/api/detections/{uid}", tags=["Contrôle qualité"], summary="Corriger un contour ou un statut")
def update_detection(uid: str, body: DetUpd, user: User = Depends(writable), db=Depends(get_db)):
    d = _det_or_404(db, uid)
    if body.geometry:
        before = mapping(geo.load(d.geometry_wkt))
        g = shape(body.geometry)
        if not g.is_valid:
            g = g.buffer(0)
        c = g.centroid
        d.geometry_wkt, d.lon, d.lat, d.area_m2, d.modified = g.wkt, c.x, c.y, round(geo.area_m2(g), 4), True
        services.log_edit(db, d, "modification", before, body.geometry, user)
    if body.validation:
        if body.validation not in ("valide", "non_valide", "rejete"):
            raise HTTPException(400, "Statut invalide")
        services.log_edit(db, d, "validation", d.validation, body.validation, user)
        d.validation = body.validation
    db.commit()
    return services.det_feature(d, _zone_names(db, d.project_id))


@app.delete("/api/detections/{uid}", tags=["Contrôle qualité"], summary="Supprimer une fausse détection")
def delete_detection(uid: str, user: User = Depends(writable), db=Depends(get_db)):
    d = _det_or_404(db, uid)
    d.state = "supprime"
    services.log_edit(db, d, "suppression", {"score": d.score}, None, user)
    db.commit()
    return {"ok": True}


@app.post("/api/detections/{uid}/restore", tags=["Contrôle qualité"],
          summary="Restaurer une détection et/ou son contour initial")
def restore_detection(uid: str, user: User = Depends(writable), db=Depends(get_db)):
    d = _det_or_404(db, uid)
    d.state = "actif"
    if d.original_wkt:
        g = geo.load(d.original_wkt)
        d.geometry_wkt, d.modified, d.lon, d.lat = d.original_wkt, False, g.centroid.x, g.centroid.y
        d.area_m2 = round(geo.area_m2(g), 4)
    services.log_edit(db, d, "restauration", None, None, user)
    db.commit()
    return services.det_feature(d, _zone_names(db, d.project_id))


@app.get("/api/projects/{pid}/history", tags=["Contrôle qualité"], summary="Historique des modifications")
def history(pid: int, format: str = "json", user: User = Depends(readable), db=Depends(get_db)):
    zids = [z.id for z in db.query(Zone).filter_by(project_id=pid)]
    names = _zone_names(db, pid)
    q = (db.query(EditLog, User.username).outerjoin(User, User.id == EditLog.user_id)
         .filter(EditLog.zone_id.in_(zids)).order_by(EditLog.id.desc()))
    rows = [{"date": e.at.isoformat(sep=" ", timespec="seconds"), "utilisateur": u, "action": e.action,
             "potet": e.detection_uid, "parcelle": names.get(e.zone_id),
             "avant": e.before if e.action != "modification" else "contour",
             "apres": e.after if e.action != "modification" else "contour corrigé"}
            for e, u in (q if format == "csv" else q.limit(500))]
    if format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(["date", "utilisateur", "action", "potet", "parcelle", "avant", "apres"])
        for r in rows:
            w.writerow([r[k] for k in ("date", "utilisateur", "action", "potet", "parcelle", "avant", "apres")])
        return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f"attachment; filename=historique_modifications_{pid}.csv"})
    return rows


# --------------------------------------------------------------------------- exports
@app.get("/api/projects/{pid}/export", tags=["Exports"],
         summary="Exporter les résultats : geojson | kml | shp | csv (archive ZIP avec SCR et dictionnaire)")
def export(pid: int, format: str = "geojson", image_id: int | None = None, zone_id: int | None = None,
           validated_only: bool = False, user: User = Depends(readable), db=Depends(get_db)):
    p = get_or_404(db, Project, pid)
    if format not in ("geojson", "kml", "shp", "csv"):
        raise HTTPException(400, "Format : geojson, kml, shp ou csv")
    q = db.query(Detection).filter_by(project_id=pid, state="actif")
    if image_id:
        q = q.filter_by(image_id=image_id)
    if zone_id:
        q = q.filter_by(zone_id=zone_id)
    if validated_only:
        q = q.filter_by(validation="valide")
    zones = db.query(Zone).filter_by(project_id=pid).all()
    names = {z.id: z.parcel_id or z.name for z in zones}
    areas = {z.id: z.area_ha for z in zones}
    base = f"potets_{safe_name(p.name)}_{dt.date.today():%Y%m%d}"
    data = build_export(format, q.all(), names, areas, p.name, base)
    log.info("Export %s du projet %s par %s", format, pid, user.username)
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f"attachment; filename={base}_{format}.zip"})


@app.get("/api/projects/{pid}/training-dataset", tags=["Modèle"],
         summary="Exporter un jeu d'entraînement (COCO + YOLO-seg) à partir des parcelles validées")
def training_dataset(pid: int, tile_px: int = 1024, user: User = Depends(readable), db=Depends(get_db)):
    from .dataset import build_dataset
    p = get_or_404(db, Project, pid)
    try:
        data, info = build_dataset(db, pid, tile_px=max(256, min(tile_px, 4096)))
    except ValueError as e:
        raise HTTPException(400, str(e))
    name = f"jeu_entrainement_{safe_name(p.name)}_{dt.date.today():%Y%m%d}.zip"
    return Response(data, media_type="application/zip", headers={
        "Content-Disposition": f"attachment; filename={name}",
        "X-Tuiles": str(info["tuiles"]), "X-Annotations": str(info["annotations"])})


# --------------------------------------------------------------------------- évaluation (essai de conformité)
@app.post("/api/evaluations", tags=["Performances"],
          summary="Évaluer précision / rappel / erreur de comptage / IoU contre des annotations de référence")
async def run_evaluation(zone_id: int = Form(...), image_id: int = Form(...), iou: float = Form(0.5),
                         use_initial: bool = Form(True), file: UploadFile = File(...),
                         user: User = Depends(readable), db=Depends(get_db)):
    z = get_or_404(db, Zone, zone_id)
    get_or_404(db, Image, image_id)
    if not 0.1 <= iou <= 0.95:
        raise HTTPException(400, "Seuil IoU entre 0,1 et 0,95")
    zg = geo.load(z.geometry_wkt)
    try:
        refs = [g for _, g in parse_zones(file.filename, await file.read())]
    except ValueError as e:
        if "Aucun polygone" in str(e):
            refs = []
        else:
            raise HTTPException(400, str(e))
    refs = [r for r in refs if zg.contains(r.centroid)]
    # résultats automatiques AVANT correction manuelle (Art. 3) : contours initiaux, détections auto du dernier traitement
    q = db.query(Detection).filter_by(zone_id=zone_id, image_id=image_id, source="auto")
    q = q.filter(Detection.state.in_(["actif", "supprime"])) if use_initial else q.filter_by(state="actif")
    dets = q.all()
    if not dets and refs and not db.query(Job).filter(Job.image_id == image_id, Job.status == "termine").count():
        raise HTTPException(400, "Aucun traitement terminé sur cette image : lancez d'abord la détection.")
    preds = [geo.load(d.original_wkt if use_initial else d.geometry_wkt) for d in dets]
    res = evaluate(preds, [d.score for d in dets], refs, zg, iou)
    res.update({"parcelle": z.parcel_id, "reference": file.filename,
                "base": "résultats automatiques avant correction" if use_initial else "résultats après correction"})
    ev = Evaluation(project_id=z.project_id, zone_id=z.id, image_id=image_id, reference_name=file.filename,
                    result_json=json.dumps(res), created_by=user.id)
    db.add(ev)
    db.commit()
    res["id"] = ev.id
    return res


@app.get("/api/projects/{pid}/evaluations", tags=["Performances"])
def list_evaluations(pid: int, user: User = Depends(readable), db=Depends(get_db)):
    return [{"id": e.id, "date": e.created_at.isoformat(sep=" ", timespec="minutes"),
             **json.loads(e.result_json)} for e in
            db.query(Evaluation).filter_by(project_id=pid).order_by(Evaluation.id.desc())]


@app.get("/evaluations/{eid}/rapport", include_in_schema=False)
def evaluation_report(eid: int, request: Request, db=Depends(get_db)):
    if not _authenticate(request, db):
        return HTMLResponse('<meta http-equiv="refresh" content="0;url=/">', status_code=401)
    e = get_or_404(db, Evaluation, eid)
    r = json.loads(e.result_json)
    img = db.get(Image, e.image_id)
    p = db.get(Project, e.project_id)
    ok = lambda b: '<b style="color:#1f6a3b">CONFORME</b>' if b else '<b style="color:#c2412d">NON CONFORME</b>'  # noqa: E731
    if r["type"] == "parcelle_sans_potets":
        body = (f"<tr><td>Fausses détections</td><td>{r['fausses_detections']}</td><td>critère fixé avant consultation</td></tr>"
                f"<tr><td>Fausses détections / ha</td><td>{r['fausses_detections_par_ha']}</td><td></td></tr>")
    else:
        body = (f"<tr><td>Précision VP/(VP+FP)</td><td>{r['precision']} %</td><td>≥ 97 % — {ok(r['conforme_precision'])}</td></tr>"
                f"<tr><td>Rappel VP/(VP+FN)</td><td>{r['rappel']} %</td><td>≥ 97 % — {ok(r['conforme_rappel'])}</td></tr>"
                f"<tr><td>Erreur relative de comptage</td><td>{r['erreur_comptage_pct']} %</td><td>&lt; 3 % — {ok(r['conforme_comptage'])}</td></tr>"
                f"<tr><td>IoU moyen / médian / P10 des contours</td><td>{r['iou_moyen']} / {r['iou_median']} / {r['iou_p10']}</td><td>seuil fixé avant consultation</td></tr>"
                f"<tr><td>VP / FP / FN</td><td>{r['VP']} / {r['FP']} / {r['FN']}</td><td></td></tr>"
                f"<tr><td>Potets de référence / détectés</td><td>{r['n_reference']} / {r['n_detecte']}</td><td></td></tr>")
    return HTMLResponse(f"""<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><title>Rapport d'essai #{e.id}</title>
<style>body{{font-family:"Segoe UI",Calibri,sans-serif;max-width:820px;margin:30px auto;color:#1c2b22}}
.top{{display:flex;justify-content:space-between;align-items:center;border-bottom:3px solid #2D594A;padding-bottom:12px}}
h1{{font-size:20px;color:#2D594A}} table{{border-collapse:collapse;width:100%;margin:10px 0}} td,th{{border:1px solid #c9d3cc;padding:6px 10px;font-size:13.5px;text-align:left}}
button{{position:fixed;top:14px;right:14px}} @media print{{button{{display:none}}}}</style></head><body>
<button onclick="print()">Imprimer / PDF</button><div class="top">{_logo_tag(70)}<div style="text-align:right;font-size:13px">{config.LICENSE_HOLDER}<br>{config.LICENSE_REFERENCE}</div></div>
<h1>Rapport d'essai de performance n° {e.id}</h1>
<table><tr><td>Projet</td><td>{p.name if p else ''}</td></tr><tr><td>Parcelle de test</td><td>{r['parcelle']}</td></tr>
<tr><td>Orthophotographie</td><td>{img.filename if img else ''} — acquisition {img.acquisition_date if img else ''} — GSD {img.gsd_cm if img else ''} cm</td></tr>
<tr><td>Annotations de référence</td><td>{r['reference']}</td></tr><tr><td>Base évaluée</td><td>{r['base']}</td></tr>
<tr><td>Méthode</td><td>Appariement univoque (un-à-un) avec IoU ≥ {r['seuil_iou']} — CPT Article 4</td></tr>
<tr><td>Date de l'essai</td><td>{e.created_at:%d/%m/%Y %H:%M}</td></tr></table>
<table><tr><th>Indicateur</th><th>Résultat</th><th>Exigence</th></tr>{body}</table>
<p style="font-size:12px;color:#555">L'erreur de comptage ne remplace pas la précision et le rappel, car omissions et fausses détections peuvent se compenser.</p>
</body></html>""")


# --------------------------------------------------------------------------- modèle
@app.get("/api/model/profiles", tags=["Modèle"])
def profiles(user: User = Depends(readable), db=Depends(get_db)):
    return [{"id": m.id, "version": m.version, "params": json.loads(m.params_json), "description": m.description,
             "is_active": m.is_active, "created_at": m.created_at.isoformat(timespec="minutes")}
            for m in db.query(ModelProfile).order_by(ModelProfile.id)]


@app.post("/api/model/adapt", tags=["Modèle"],
          summary="Adapter le modèle (facultatif) à partir des validations et corrections des agents")
def adapt(project_id: int | None = None, user: User = Depends(writable), db=Depends(get_db)):
    try:
        m = services.adapt_model(db, user, project_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"id": m.id, "version": m.version, "description": m.description, "params": json.loads(m.params_json)}


@app.post("/api/model/profiles/{mid}/activate", tags=["Modèle"])
def activate(mid: int, user: User = Depends(writable), db=Depends(get_db)):
    m = get_or_404(db, ModelProfile, mid)
    db.query(ModelProfile).update({"is_active": False})
    m.is_active = True
    db.commit()
    log.info("Version de modèle %s activée par %s", m.version, user.username)
    return {"ok": True, "version": m.version}


# --------------------------------------------------------------------------- SAV
class TicketIn(BaseModel):
    category: str
    blocking: bool = False
    description: str


class TicketUpd(BaseModel):
    status: str | None = None
    message: str | None = None
    schedule_note: str | None = None


def ticket_dict(db, t: Ticket, with_messages=False):
    author = db.get(User, t.user_id)
    d = {"id": t.id, "numero": t.numero, "categorie": t.category, "bloquant": t.blocking,
         "description": t.description, "statut": t.status,
         "statut_libelle": services.TICKET_STATUSES.get(t.status, t.status),
         "auteur": author.username if author else None,
         "recu_le": t.created_at.isoformat(sep=" ", timespec="minutes"),
         "prise_en_charge_avant": t.due_take_charge.strftime("%d/%m/%Y %H:%M"),
         "resolution_avant": t.due_resolution.strftime("%d/%m/%Y %H:%M"),
         "pris_en_charge_le": t.taken_at.strftime("%d/%m/%Y %H:%M") if t.taken_at else None,
         "resolu_le": t.resolved_at.strftime("%d/%m/%Y %H:%M") if t.resolved_at else None,
         "calendrier": t.schedule_note, **services.ticket_overdue(t)}
    if with_messages:
        d["messages"] = [{"date": m.at.isoformat(sep=" ", timespec="minutes"), "kind": m.kind, "body": m.body,
                          "auteur": (db.get(User, m.user_id).username if m.user_id else None)}
                         for m in db.query(TicketMessage).filter_by(ticket_id=t.id).order_by(TicketMessage.id)]
    return d


@app.post("/api/tickets", tags=["Service après-vente"])
def new_ticket(body: TicketIn, user: User = Depends(current_user), db=Depends(get_db)):
    if not body.description.strip():
        raise HTTPException(400, "Décrivez le problème.")
    return ticket_dict(db, services.create_ticket(db, user, body.category, body.blocking, body.description.strip()))


@app.get("/api/tickets", tags=["Service après-vente"])
def tickets(user: User = Depends(current_user), db=Depends(get_db)):
    return [ticket_dict(db, t) for t in db.query(Ticket).order_by(Ticket.id.desc())]


@app.get("/api/tickets/{tid}", tags=["Service après-vente"])
def ticket_detail(tid: int, user: User = Depends(current_user), db=Depends(get_db)):
    return ticket_dict(db, get_or_404(db, Ticket, tid), with_messages=True)


@app.put("/api/tickets/{tid}", tags=["Service après-vente"],
         summary="Ajouter un message, changer le statut ou soumettre un calendrier motivé")
def update_ticket(tid: int, body: TicketUpd, user: User = Depends(current_user), db=Depends(get_db)):
    t = get_or_404(db, Ticket, tid)
    vendor = user.role == "fournisseur"
    if body.status:
        allowed = ({"pris_en_charge", "contournement", "resolu"} if vendor else {"clos", "pris_en_charge"})
        if body.status not in allowed:
            raise HTTPException(403, "Changement de statut non autorisé pour votre rôle.")
        if body.status == "pris_en_charge" and not vendor and t.status not in ("resolu", "contournement"):
            raise HTTPException(400, "Réouverture possible uniquement après résolution.")
        t.status = body.status
        if body.status == "pris_en_charge" and vendor and not t.taken_at:
            t.taken_at = now()
        if body.status in ("resolu", "contournement"):
            t.resolved_at = now()
            t.taken_at = t.taken_at or now()
        if body.status == "clos":
            t.closed_at = now()
        db.add(TicketMessage(ticket_id=t.id, user_id=user.id, kind="statut",
                             body=f"Statut : {services.TICKET_STATUSES[body.status]}"))
    if body.schedule_note:
        if not vendor:
            raise HTTPException(403, "Réservé au fournisseur")
        t.schedule_note = body.schedule_note
        db.add(TicketMessage(ticket_id=t.id, user_id=user.id, kind="action",
                             body="Calendrier motivé soumis à l'accord de la DRANEF : " + body.schedule_note))
    if body.message and body.message.strip():
        db.add(TicketMessage(ticket_id=t.id, user_id=user.id, kind="message", body=body.message.strip()))
    db.commit()
    return ticket_dict(db, t, with_messages=True)


# --------------------------------------------------------------------------- maîtrise des données
@app.get("/api/data/export-all", tags=["Maîtrise des données"],
         summary="Archive complète des données et résultats de la DRANEF (réversibilité)")
def export_all(admin: User = Depends(admin_user), db=Depends(get_db)):
    mem = io.BytesIO()
    with zipfile.ZipFile(mem, "w", zipfile.ZIP_DEFLATED) as z:
        for p in db.query(Project).all():
            names = {zz.id: zz.parcel_id for zz in p.zones}
            areas = {zz.id: zz.area_ha for zz in p.zones}
            dets = db.query(Detection).filter_by(project_id=p.id, state="actif").all()
            folder = f"{p.id:03d}_{safe_name(p.name)}"
            z.writestr(f"{folder}/resultats_geojson.zip", build_export("geojson", dets, names, areas, p.name, "potets"))
            z.writestr(f"{folder}/parcelles.geojson", json.dumps({"type": "FeatureCollection", "features": [
                {"type": "Feature", "properties": {"id_parcelle": zz.parcel_id, "surface_ha": zz.area_ha,
                                                   "validee": zz.validated},
                 "geometry": mapping(geo.load(zz.geometry_wkt))} for zz in p.zones]}, ensure_ascii=False))
            z.writestr(f"{folder}/historique_modifications.csv", history(p.id, "csv", admin, db).body)
            z.writestr(f"{folder}/images.csv", "﻿" + "fichier;date_acquisition;gsd_cm;surface_ha;scr\n" + "".join(
                f"{i.filename};{i.acquisition_date};{i.gsd_cm};{i.footprint_ha};{i.crs}\n" for i in p.images))
        z.writestr("historique_consommation.csv", consumption(admin, db, "csv").body)
        z.writestr("LISEZMOI.txt", f"Archive complète {APP_NAME} — {config.LICENSE_HOLDER}\nGénérée le {now():%d/%m/%Y %H:%M}.\n"
                   "Les orthophotographies originales restent la propriété de la DRANEF et sont restituables sur demande "
                   "(fichiers volumineux, transfert dédié).\n")
    log.info("Archive complète exportée par %s", admin.username)
    return Response(mem.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f"attachment; filename=archive_complete_{dt.date.today():%Y%m%d}.zip"})
