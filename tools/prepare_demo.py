"""Remet la plateforme à zéro et précharge un projet de démonstration.

  python tools/prepare_demo.py            # projet préchargé (image 1 traitée)
  python tools/prepare_demo.py --vide     # plateforme vierge (démo entièrement en direct)

Le serveur doit être ARRÊTÉ pendant l'exécution.
"""
import os
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
DATA = os.path.join(ROOT, "data")
DEMO = os.path.join(ROOT, "demo_data")

if not os.path.exists(os.path.join(DEMO, "ortho_Ain-Lehjar_2026-10-15.tif")):
    subprocess.run([sys.executable, os.path.join(ROOT, "tools", "generate_demo.py"), DEMO], check=True)

shutil.rmtree(DATA, ignore_errors=True)
print("Base réinitialisée.")
if "--vide" in sys.argv:
    sys.exit(0)

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

from app import config  # noqa: E402
from app.db import SessionLocal, User  # noqa: E402

# Démo : le compte admin est prêt à l'emploi ; les agents devront choisir leur mot de passe à la 1re connexion.
db = SessionLocal()
db.query(User).filter_by(username="admin").update({"must_change_password": False})
db.commit()
db.close()

c = TestClient(app, headers={"X-Requested-With": "PotetVision"})
c.post("/api/auth/login", json={"username": "admin", "password": config.ADMIN_PASSWORD})
p = c.post("/api/projects", json={"name": "Reboisement Aïn Lehjar 2026", "province": "Taourirt",
                                  "description": "Campagne de plantation automne 2026"}).json()
with open(os.path.join(DEMO, "ortho_Ain-Lehjar_2026-10-15.tif"), "rb") as f:
    img = c.post(f"/api/projects/{p['id']}/images", files={"file": ("ortho_Ain-Lehjar_2026-10-15.tif", f)}).json()
with open(os.path.join(DEMO, "parcelles_Ain-Lehjar.geojson"), "rb") as f:
    zs = c.post(f"/api/projects/{p['id']}/zones/import", files={"file": ("parcelles_Ain-Lehjar.geojson", f)}).json()
j = c.post("/api/jobs", json={"image_id": img["id"], "zone_ids": [z["id"] for z in zs]}).json()
while c.get(f"/api/jobs/{j['id']}").json()["status"] in ("en_attente", "en_cours"):
    time.sleep(0.5)
j = c.get(f"/api/jobs/{j['id']}").json()
print(f"Projet préchargé : {j['n_detections']} potets détectés en {j['duree_s']} s.")
print("Image 2026-11-20 et fichiers de référence disponibles dans demo_data/ pour la démo en direct.")
print(f"Connexion : admin / {config.ADMIN_PASSWORD}   ·   agents : agent1..agent9 / {config.AGENT_PASSWORD} "
      "(changement imposé à la 1re connexion)   ·   support fournisseur : support / " + config.SUPPORT_PASSWORD)
