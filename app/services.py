"""Services métier : comptes, licence & crédit surfacique, traitements, adaptation, SAV."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import rasterio
from shapely.geometry import mapping
from sqlalchemy import func

from . import config, geo
from .db import (Consumption, Detection, EditLog, Image, Job, License, ModelProfile,
                 SessionLocal, Ticket, TicketMessage, User, Zone, new_uid, now)
from .detector import BASE_VERSION, Params, detect_zone

log = logging.getLogger("potetvision")

# --------------------------------------------------------------------------- mots de passe


def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 310_000).hex()
    return f"pbkdf2$310000${salt}${h}"


def check_password(pw: str, stored: str) -> bool:
    parts = (stored or "").split("$")
    if len(parts) == 4:
        _, it, salt, h = parts
    elif len(parts) == 3:
        (_, salt, h), it = parts, "200000"
    else:
        return False
    calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), int(it)).hex()
    return secrets.compare_digest(calc, h)


def password_problems(pw: str, username: str = "") -> list[str]:
    errs = []
    if len(pw) < config.PASSWORD_MIN_LENGTH:
        errs.append(f"au moins {config.PASSWORD_MIN_LENGTH} caractères")
    if not re.search(r"[A-Za-zÀ-ÿ]", pw) or not re.search(r"\d", pw):
        errs.append("des lettres et des chiffres")
    if not re.search(r"[A-Z]", pw) or not re.search(r"[a-z]", pw):
        errs.append("des majuscules et des minuscules")
    if username and username.lower() in pw.lower():
        errs.append("ne pas contenir l'identifiant")
    return errs


def user_counts_in_license(u: User) -> bool:
    return u.role != "fournisseur"


# --------------------------------------------------------------------------- jours ouvrables (Maroc)
FERIES_FIXES = {(1, 1), (1, 11), (1, 14), (5, 1), (7, 30), (8, 14), (8, 20), (8, 21), (10, 31), (11, 6), (11, 18)}


def is_business_day(d: dt.date) -> bool:
    return d.weekday() < 5 and (d.month, d.day) not in FERIES_FIXES


def add_business_days(start: dt.datetime, days: int) -> dt.datetime:
    """Échéance à N jours ouvrables (support 9 h–17 h, heure du Maroc, hors week-end et jours fériés).

    Un signalement reçu hors plage horaire est réputé reçu au début du jour ouvrable suivant.
    """
    d = start
    if not is_business_day(d.date()) or d.hour >= 17:
        d = d.replace(hour=9, minute=0, second=0, microsecond=0)
        d += dt.timedelta(days=1)
        while not is_business_day(d.date()):
            d += dt.timedelta(days=1)
    elif d.hour < 9:
        d = d.replace(hour=9, minute=0, second=0, microsecond=0)
    added = 0
    while added < days:
        d += dt.timedelta(days=1)
        if is_business_day(d.date()):
            added += 1
    return d


# --------------------------------------------------------------------------- initialisation
def seed():
    db = SessionLocal()
    try:
        if not db.query(License).first():
            act = now()
            try:
                exp = act.replace(year=act.year + config.LICENSE_MONTHS // 12)
            except ValueError:  # 29 février
                exp = act + dt.timedelta(days=365 * config.LICENSE_MONTHS // 12)
            db.add(License(numero=config.LICENSE_NUMBER, titulaire=config.LICENSE_HOLDER,
                           reference=config.LICENSE_REFERENCE, credit_ha=config.LICENSE_CREDIT_HA,
                           max_accounts=config.LICENSE_ACCOUNTS, validity_months=config.LICENSE_MONTHS,
                           activated_at=act, expires_at=exp))
        if not db.query(User).first():
            db.add(User(username="admin", full_name="Administrateur DRANEF", role="administrateur",
                        password_hash=hash_password(config.ADMIN_PASSWORD), must_change_password=True))
            for i in range(1, config.LICENSE_ACCOUNTS):
                db.add(User(username=f"agent{i}", full_name=f"Agent {i}", role="utilisateur",
                            password_hash=hash_password(config.AGENT_PASSWORD), must_change_password=True))
            db.add(User(username="support", full_name=f"Support {config.VENDOR_NAME}", role="fournisseur",
                        password_hash=hash_password(config.SUPPORT_PASSWORD), must_change_password=True))
        if not db.query(ModelProfile).first():
            db.add(ModelProfile(version=BASE_VERSION, params_json=json.dumps(Params().to_dict()),
                                description="Modèle de base opérationnel dès l'activation", is_active=True))
        db.commit()
    finally:
        db.close()


# --------------------------------------------------------------------------- licence & crédit
def consumed_ha(db) -> float:
    return float(db.query(func.coalesce(func.sum(Consumption.area_ha), 0.0)).scalar() or 0.0)


def license_status(db):
    lic = db.query(License).first()
    consumed = consumed_ha(db)
    remaining = max(lic.credit_ha - consumed, 0.0)
    t = now()
    expired = t > lic.expires_at
    exhausted = remaining <= 1e-6
    end = lic.expires_at
    if exhausted and lic.exhausted_at:
        end = min(end, lic.exhausted_at)
    last_result = db.query(func.max(Job.finished_at)).filter(Job.status == "termine").scalar()
    consult_until = max(end, last_result or end) + dt.timedelta(days=config.RETENTION_DAYS)
    if not expired and not exhausted:
        phase = "active"
    elif t <= consult_until:
        phase = "consultation"
    else:
        phase = "close"
    n_users = db.query(User).filter(User.role != "fournisseur").count()
    return {
        "numero": lic.numero, "titulaire": lic.titulaire, "reference": lic.reference,
        "credit_initial_ha": lic.credit_ha, "consomme_ha": round(consumed, 4),
        "solde_ha": round(remaining, 4), "taux_consommation": round(consumed / lic.credit_ha * 100, 3),
        "activation": lic.activated_at.isoformat(timespec="minutes"),
        "expiration": lic.expires_at.isoformat(timespec="minutes"),
        "jours_restants": max((lic.expires_at - t).days, 0),
        "comptes_max": lic.max_accounts, "comptes_utilises": n_users,
        "expiree": expired, "epuisee": exhausted, "phase": phase,
        "fin_consultation": consult_until.isoformat(timespec="minutes"),
        "nouveaux_traitements_autorises": phase == "active",
        "retention_jours": config.RETENTION_DAYS,
    }


def estimate_charge(db, image: Image, zones: list[Zone]):
    """Surface à décompter : emprise des zones ∩ image, sans double comptage.

    Les relances / ajustements sur la même image et les mêmes emprises sont gratuits :
    seule la partie jamais décomptée pour cette image est facturée au crédit.
    """
    fp = geo.load(image.footprint_wkt)
    target = geo.union_wkt([z.geometry_wkt for z in zones])
    target = target.intersection(fp) if target is not None else None
    if target is None or target.is_empty:
        return {"analyse_ha": 0.0, "a_decompter_ha": 0.0, "deja_decompte_ha": 0.0, "target": None, "new": None}
    already = geo.load(image.charged_wkt)
    new = target.difference(already) if already is not None else target
    a_t, a_n = geo.area_ha(target), geo.area_ha(new)
    if a_n < 1e-4:  # tolérance numérique (arrondis de reprojection)
        a_n = 0.0
    return {"analyse_ha": round(a_t, 4), "a_decompter_ha": round(a_n, 4),
            "deja_decompte_ha": round(a_t - a_n, 4), "target": target, "new": new}


# --------------------------------------------------------------------------- traitements
executor = ThreadPoolExecutor(max_workers=config.WORKERS, thread_name_prefix="traitement")
_lock = threading.Lock()


def active_profile(db) -> ModelProfile:
    return db.query(ModelProfile).filter_by(is_active=True).first()


def launch_job(db, user: User, image: Image, zones: list[Zone], params_override: dict | None = None):
    with _lock:
        st = license_status(db)
        if st["phase"] != "active":
            raise ValueError("Licence échue (expiration ou épuisement du crédit) : le lancement de nouveaux "
                             "traitements n'est plus autorisé. Consultation et export restent disponibles "
                             f"jusqu'au {st['fin_consultation'][:10]}.")
        est = estimate_charge(db, image, zones)
        if est["analyse_ha"] <= 0:
            raise ValueError("Les zones sélectionnées ne recouvrent pas l'orthophoto.")
        if est["a_decompter_ha"] > st["solde_ha"] + 1e-6:
            raise ValueError(f"Crédit insuffisant : {est['a_decompter_ha']:.4f} ha requis, "
                             f"solde {st['solde_ha']:.4f} ha.")
        prof = active_profile(db)
        params = json.loads(prof.params_json)
        allowed = set(Params().to_dict())
        params.update({k: v for k, v in (params_override or {}).items() if k in allowed})
        job = Job(project_id=image.project_id, image_id=image.id, zone_ids=",".join(str(z.id) for z in zones),
                  status="en_attente", model_version=prof.version, params_json=json.dumps(params),
                  area_analyzed_ha=est["analyse_ha"], area_charged_ha=est["a_decompter_ha"], created_by=user.id)
        db.add(job)
        db.flush()
        db.add(Consumption(job_id=job.id, project_id=image.project_id, image_id=image.id,
                           area_ha=est["a_decompter_ha"],
                           kind="traitement" if est["a_decompter_ha"] > 0 else "relance_gratuite",
                           comment=f"Analyse {est['analyse_ha']:.4f} ha (dont {est['deja_decompte_ha']:.4f} ha déjà décomptés)",
                           user_id=user.id))
        if est["new"] is not None and not est["new"].is_empty:
            already = geo.load(image.charged_wkt)
            image.charged_wkt = (already.union(est["new"]) if already is not None else est["new"]).wkt
        if st["solde_ha"] - est["a_decompter_ha"] <= 1e-6:
            db.query(License).first().exhausted_at = now()
        db.commit()
    log.info("Traitement #%s lancé par %s : %.4f ha analysés, %.4f ha décomptés",
             job.id, user.username, est["analyse_ha"], est["a_decompter_ha"])
    executor.submit(_run_job, job.id)
    return job


def recover_jobs():
    """Au démarrage : relance les traitements interrompus (arrêt du serveur), sans nouveau décompte."""
    db = SessionLocal()
    try:
        jobs = db.query(Job).filter(Job.status.in_(["en_attente", "en_cours"])).all()
        for j in jobs:
            j.status, j.progress, j.message = "en_attente", 0.0, "Repris après redémarrage du serveur"
        db.commit()
        for j in jobs:
            log.warning("Reprise du traitement #%s", j.id)
            executor.submit(_run_job, j.id)
    finally:
        db.close()


def _run_job(job_id: int):
    db = SessionLocal()
    job = db.get(Job, job_id)
    try:
        image = db.get(Image, job.image_id)
        zones = [db.get(Zone, int(z)) for z in job.zone_ids.split(",")]
        params = Params.from_dict(json.loads(job.params_json))
        job.status, job.started_at = "en_cours", now()
        db.commit()
        with rasterio.open(image.path) as src:
            rcrs = src.crs.to_string()
        total = 0
        for zi, zone in enumerate(zones):
            if zone is None:
                continue
            zg = geo.load(zone.geometry_wkt).intersection(geo.load(image.footprint_wkt))
            if zg.is_empty:
                continue
            zg_r = geo.reproject_geom(zg, "EPSG:4326", rcrs)
            last = [0.0]

            def cb(f, zi=zi):
                p = round((zi + f) / len(zones) * 100, 1)
                if p - last[0] >= 2 or f >= 1:
                    last[0] = p
                    job.progress = p
                    db.commit()
            dets = detect_zone(image.path, zg_r, params, progress_cb=cb)
            # archivage des résultats précédents (même image, même zone) : rien n'est effacé
            db.query(Detection).filter(Detection.image_id == image.id, Detection.zone_id == zone.id,
                                       Detection.state != "archive").update({"state": "archive"})
            rows = []
            for d in dets:
                g = geo.reproject_geom(d["geom"], rcrs, "EPSG:4326")
                c = g.centroid
                rows.append(dict(uid=new_uid(), project_id=image.project_id, image_id=image.id, zone_id=zone.id,
                                 job_id=job.id, geometry_wkt=g.wkt, original_wkt=g.wkt, lon=c.x, lat=c.y,
                                 area_m2=round(d["area_m2"] if d["area_m2"] else geo.area_m2(g), 4),
                                 score=round(d["score"], 4), source="auto", state="actif", modified=False,
                                 validation="non_valide", model_version=job.model_version,
                                 acquisition_date=image.acquisition_date, created_at=now()))
                if len(rows) >= 5000:
                    db.bulk_insert_mappings(Detection, rows)
                    rows = []
            if rows:
                db.bulk_insert_mappings(Detection, rows)
            if zone.validated:  # nouveaux résultats : la zone doit être revalidée
                zone.validated, zone.validated_by, zone.validated_at = False, None, None
            total += len(dets)
            db.commit()
        job.n_detections = total
        job.status, job.progress, job.finished_at = "termine", 100.0, now()
        job.message = f"{total} potets détectés"
        db.commit()
        log.info("Traitement #%s terminé : %s potets en %.1f s", job.id, total,
                 (job.finished_at - job.started_at).total_seconds())
    except Exception as e:  # échec imputable à la plateforme : rétablissement du crédit
        log.exception("Échec du traitement #%s", job_id)
        db.rollback()
        job = db.get(Job, job_id)
        job.status, job.finished_at, job.message = "echec", now(), f"Erreur : {e}"
        if job.area_charged_ha > 0:
            db.add(Consumption(job_id=job.id, project_id=job.project_id, image_id=job.image_id,
                               area_ha=-job.area_charged_ha, kind="retablissement",
                               comment="Crédit rétabli automatiquement (échec de traitement)",
                               user_id=job.created_by))
            image = db.get(Image, job.image_id)
            zones = [db.get(Zone, int(z)) for z in job.zone_ids.split(",")]
            if image is not None and image.charged_wkt:
                zu = geo.union_wkt([z.geometry_wkt for z in zones if z is not None])
                rest = geo.load(image.charged_wkt).difference(zu) if zu is not None else geo.load(image.charged_wkt)
                image.charged_wkt = None if rest.is_empty else rest.wkt
            lic = db.query(License).first()
            lic.exhausted_at = None
        db.commit()
    finally:
        db.close()


# --------------------------------------------------------------------------- adaptation du modèle (facultative)
def adapt_model(db, user: User, project_id: int | None = None):
    q = db.query(Detection)
    if project_id:
        q = q.filter(Detection.project_id == project_id)
    good = q.filter(Detection.state == "actif",
                    (Detection.validation == "valide") | (Detection.source == "manuel")).all()
    deleted_auto = q.filter(Detection.source == "auto",
                            (Detection.state == "supprime") | (Detection.validation == "rejete")).count()
    added = q.filter(Detection.source == "manuel", Detection.state == "actif").count()
    n_auto = q.filter(Detection.source == "auto", Detection.state != "archive").count()
    if len(good) < 20:
        raise ValueError("Au moins 20 potets validés ou ajoutés manuellement sont nécessaires pour adapter le modèle.")
    base = json.loads(active_profile(db).params_json)
    diam = np.array([2 * np.sqrt(d.area_m2 / np.pi) for d in good if d.area_m2])
    p = dict(base)
    p["diam_min_m"] = round(float(max(0.12, np.percentile(diam, 2) * 0.75)), 3)
    p["diam_max_m"] = round(float(np.percentile(diam, 98) * 1.35), 3)
    fn_rate = added / max(n_auto, 1)
    fp_rate = deleted_auto / max(n_auto, 1)
    p["sensibilite"] = round(float(np.clip(base["sensibilite"] + 2.0 * (fn_rate - fp_rate), 0.1, 0.9)), 3)
    n = db.query(ModelProfile).count()
    version = f"{BASE_VERSION}-a{n}"
    prof = ModelProfile(version=version, params_json=json.dumps(p), created_by=user.id, is_active=False,
                        description=(f"Adapté sur {len(good)} potets validés/ajoutés ; "
                                     f"{added} ajouts manuels, {deleted_auto} suppressions/rejets. "
                                     f"Diamètre {p['diam_min_m']}–{p['diam_max_m']} m, sensibilité {p['sensibilite']}."))
    db.add(prof)
    db.commit()
    return prof


# --------------------------------------------------------------------------- SAV
TICKET_STATUSES = {"recu": "Reçu", "pris_en_charge": "Pris en charge", "contournement": "Contournement en place",
                   "resolu": "Résolu", "clos": "Clos"}


def create_ticket(db, user: User, category: str, blocking: bool, description: str):
    n = db.query(Ticket).count() + 1
    t0 = now()
    t = Ticket(numero=f"SAV-{t0.year}-{n:04d}", category=category, blocking=blocking, description=description,
               user_id=user.id, created_at=t0,
               due_take_charge=add_business_days(t0, 1 if blocking else 2),
               due_resolution=add_business_days(t0, 2 if blocking else 5))
    db.add(t)
    db.flush()
    db.add(TicketMessage(ticket_id=t.id, user_id=user.id, kind="statut", body="Signalement reçu"))
    db.commit()
    log.info("Ticket %s créé par %s (%s)", t.numero, user.username, "bloquant" if blocking else "non bloquant")
    return t


def ticket_overdue(t: Ticket) -> dict:
    n = now()
    return {"retard_prise_en_charge": (t.taken_at or n) > t.due_take_charge,
            "retard_resolution": t.status not in ("resolu", "clos", "contournement")
            and n > t.due_resolution and not t.schedule_note}


# --------------------------------------------------------------------------- résultats
def log_edit(db, det: Detection, action: str, before, after, user: User):
    db.add(EditLog(detection_uid=det.uid, zone_id=det.zone_id, action=action,
                   before=json.dumps(before) if before is not None else None,
                   after=json.dumps(after) if after is not None else None, user_id=user.id))


def det_feature(d: Detection, zone_names=None):
    g = geo.load(d.geometry_wkt)
    return {"type": "Feature", "geometry": mapping(g), "properties": {
        "uid": d.uid, "score": d.score, "source": d.source, "state": d.state, "modified": d.modified,
        "validation": d.validation, "zone_id": d.zone_id,
        "id_parcelle": (zone_names or {}).get(d.zone_id), "area_m2": d.area_m2,
        "lon": round(d.lon, 7), "lat": round(d.lat, 7), "model_version": d.model_version,
        "acquisition_date": d.acquisition_date}}
