"""Modèle de données de la plateforme PotetVision (SQLite par défaut, PostgreSQL possible)."""
from __future__ import annotations

import datetime as dt
import os
import uuid

from sqlalchemy import (Boolean, Column, DateTime, Float, ForeignKey, Index, Integer,
                        String, Text, create_engine, event, inspect, text)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

from .config import DATA_DIR, DATABASE_URL

_sqlite = DATABASE_URL.startswith("sqlite")
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False, "timeout": 30} if _sqlite else {},
                       pool_pre_ping=True)
if _sqlite:
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
Base = declarative_base()


def now():
    return dt.datetime.now()


def new_uid():
    return uuid.uuid4().hex[:12].upper()


class License(Base):
    __tablename__ = "license"
    id = Column(Integer, primary_key=True)
    numero = Column(String)
    titulaire = Column(String)
    reference = Column(String)
    credit_ha = Column(Float)
    max_accounts = Column(Integer)
    validity_months = Column(Integer)
    activated_at = Column(DateTime)
    expires_at = Column(DateTime)
    exhausted_at = Column(DateTime)       # date d'épuisement du crédit (le cas échéant)
    support_access_until = Column(DateTime)  # accès du fournisseur aux données, autorisé par un agent habilité
    support_access_by = Column(Integer)


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    username = Column(String, unique=True, nullable=False)
    full_name = Column(String, default="")
    email = Column(String, default="")
    password_hash = Column(String, nullable=False)
    role = Column(String, default="utilisateur")  # administrateur | utilisateur | fournisseur (hors licence)
    active = Column(Boolean, default=True)
    api_token = Column(String, unique=True, default=lambda: uuid.uuid4().hex)
    must_change_password = Column(Boolean, default=True)
    password_changed_at = Column(DateTime)
    failed_attempts = Column(Integer, default=0)
    locked_until = Column(DateTime)
    session_version = Column(Integer, default=1)   # incrémenté => sessions existantes révoquées
    created_at = Column(DateTime, default=now)
    last_login = Column(DateTime)


class AuthLog(Base):
    """Journal de sécurité : connexions, échecs, verrouillages, changements de mot de passe."""
    __tablename__ = "auth_log"
    id = Column(Integer, primary_key=True)
    username = Column(String, index=True)
    user_id = Column(Integer, nullable=True)
    event = Column(String)  # connexion | echec | verrouillage | deconnexion | mot_de_passe | reaffectation
    ip = Column(String)
    user_agent = Column(String)
    at = Column(DateTime, default=now, index=True)


class Project(Base):
    __tablename__ = "projects"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    description = Column(Text, default="")
    province = Column(String, default="")
    created_by = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, default=now)
    images = relationship("Image", back_populates="project", cascade="all, delete-orphan")
    zones = relationship("Zone", back_populates="project", cascade="all, delete-orphan")


class Image(Base):
    __tablename__ = "images"
    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey("projects.id"))
    filename = Column(String)
    path = Column(String)
    size_mb = Column(Float)
    crs = Column(String)
    gsd_cm = Column(Float)
    width = Column(Integer)
    height = Column(Integer)
    bands = Column(Integer)
    footprint_wkt = Column(Text)        # EPSG:4326
    footprint_ha = Column(Float)
    acquisition_date = Column(String)   # YYYY-MM-DD
    charged_wkt = Column(Text)          # emprise déjà décomptée (EPSG:4326)
    uploaded_by = Column(Integer, ForeignKey("users.id"))
    uploaded_at = Column(DateTime, default=now)
    project = relationship("Project", back_populates="images")


class Zone(Base):
    __tablename__ = "zones"
    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey("projects.id"))
    name = Column(String)
    parcel_id = Column(String)
    geometry_wkt = Column(Text)   # EPSG:4326
    area_ha = Column(Float)
    source = Column(String, default="dessin")  # dessin | import
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    validated = Column(Boolean, default=False)
    validated_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    validated_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=now)
    project = relationship("Project", back_populates="zones")


class Job(Base):
    __tablename__ = "jobs"
    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey("projects.id"))
    image_id = Column(Integer, ForeignKey("images.id"))
    zone_ids = Column(String)  # "1,2,3"
    status = Column(String, default="en_attente")  # en_attente|en_cours|termine|echec
    progress = Column(Float, default=0.0)
    message = Column(Text, default="")
    area_analyzed_ha = Column(Float, default=0.0)
    area_charged_ha = Column(Float, default=0.0)
    model_version = Column(String)
    params_json = Column(Text)
    n_detections = Column(Integer, default=0)
    created_by = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, default=now)
    started_at = Column(DateTime)
    finished_at = Column(DateTime)


class Consumption(Base):
    """Journal du crédit surfacique (historique exportable)."""
    __tablename__ = "consumption"
    id = Column(Integer, primary_key=True)
    job_id = Column(Integer, ForeignKey("jobs.id"))
    project_id = Column(Integer, ForeignKey("projects.id"))
    image_id = Column(Integer, ForeignKey("images.id"))
    area_ha = Column(Float)
    kind = Column(String, default="traitement")  # traitement | relance_gratuite | retablissement
    comment = Column(Text, default="")
    user_id = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, default=now)


class Detection(Base):
    __tablename__ = "detections"
    id = Column(Integer, primary_key=True)
    uid = Column(String, unique=True, default=new_uid)
    project_id = Column(Integer, ForeignKey("projects.id"), index=True)
    image_id = Column(Integer, ForeignKey("images.id"), index=True)
    zone_id = Column(Integer, ForeignKey("zones.id"), index=True)
    job_id = Column(Integer, ForeignKey("jobs.id"), index=True)
    geometry_wkt = Column(Text)            # contour actuel (EPSG:4326)
    original_wkt = Column(Text)            # contour initial produit par le modèle
    lon = Column(Float)
    lat = Column(Float)
    area_m2 = Column(Float)
    score = Column(Float)
    source = Column(String, default="auto")    # auto | manuel
    state = Column(String, default="actif")    # actif | supprime
    modified = Column(Boolean, default=False)
    validation = Column(String, default="non_valide")  # non_valide | valide | rejete
    model_version = Column(String)
    acquisition_date = Column(String)
    created_at = Column(DateTime, default=now)


Index("ix_det_img_lonlat", Detection.image_id, Detection.state, Detection.lon, Detection.lat)
Index("ix_det_zone_state", Detection.zone_id, Detection.state)


class EditLog(Base):
    __tablename__ = "edit_log"
    id = Column(Integer, primary_key=True)
    detection_uid = Column(String, index=True)
    zone_id = Column(Integer)
    action = Column(String)  # ajout | suppression | modification | validation | restauration
    before = Column(Text)
    after = Column(Text)
    user_id = Column(Integer, ForeignKey("users.id"))
    at = Column(DateTime, default=now)


class ModelProfile(Base):
    """Versions du modèle (profil de base + adaptations facultatives)."""
    __tablename__ = "model_profiles"
    id = Column(Integer, primary_key=True)
    version = Column(String, unique=True)
    params_json = Column(Text)
    description = Column(Text)
    is_active = Column(Boolean, default=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=now)


class Evaluation(Base):
    __tablename__ = "evaluations"
    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey("projects.id"))
    zone_id = Column(Integer, ForeignKey("zones.id"))
    image_id = Column(Integer, ForeignKey("images.id"))
    reference_name = Column(String)
    result_json = Column(Text)
    created_by = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, default=now)


class Ticket(Base):
    """Service après-vente : signalement d'incidents."""
    __tablename__ = "tickets"
    id = Column(Integer, primary_key=True)
    numero = Column(String, unique=True)
    category = Column(String)
    blocking = Column(Boolean, default=False)
    description = Column(Text)
    status = Column(String, default="recu")  # recu | pris_en_charge | resolu | clos
    actions = Column(Text, default="")
    user_id = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, default=now)
    due_take_charge = Column(DateTime)
    due_resolution = Column(DateTime)
    taken_at = Column(DateTime)
    resolved_at = Column(DateTime)
    closed_at = Column(DateTime)
    schedule_note = Column(Text)   # calendrier motivé soumis à la DRANEF si délai > 5 j


class TicketMessage(Base):
    __tablename__ = "ticket_messages"
    id = Column(Integer, primary_key=True)
    ticket_id = Column(Integer, ForeignKey("tickets.id"), index=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    kind = Column(String, default="message")  # message | statut | action
    body = Column(Text)
    at = Column(DateTime, default=now)


def _auto_migrate():
    """Ajoute les colonnes manquantes (mise à jour d'une base existante sans perte de données)."""
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            existing = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name not in existing:
                    ctype = col.type.compile(dialect=engine.dialect)
                    conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {ctype}'))


def init_db():
    Base.metadata.create_all(engine)
    _auto_migrate()
