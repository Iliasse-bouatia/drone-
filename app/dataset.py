"""Export d'un jeu d'entraînement à partir des annotations validées par les agents.

Produit une archive ZIP contenant :
  images/*.png             tuiles RGB à la résolution native
  annotations_coco.json    polygones au format COCO (segmentation d'instances)
  labels/*.txt             polygones normalisés au format YOLO-seg
  dataset.yaml             configuration YOLO
  LISEZMOI.txt

Seules les zones VALIDÉES sont exportées (tous leurs potets ont été revus) : un potet absent
d'une zone validée est donc réellement absent, condition indispensable pour un entraînement fiable.
"""
from __future__ import annotations

import io
import json
import zipfile

import numpy as np
import rasterio
from PIL import Image as PILImage
from rasterio.windows import Window, from_bounds
from shapely.geometry import box

from . import geo
from .db import Detection, Image, Zone


def build_dataset(db, project_id: int, tile_px: int = 1024, max_tiles: int = 2000) -> tuple[bytes, dict]:
    zones = db.query(Zone).filter_by(project_id=project_id, validated=True).all()
    if not zones:
        raise ValueError("Aucune zone validée : validez au moins une parcelle (onglet Résultats) avant l'export.")
    images = db.query(Image).filter_by(project_id=project_id).all()
    coco = {"info": {"description": "Potets — annotations validées DRANEF", "version": "1.0"},
            "categories": [{"id": 1, "name": "potet", "supercategory": "amenagement"}],
            "images": [], "annotations": []}
    mem = io.BytesIO()
    n_tiles = n_ann = 0
    with zipfile.ZipFile(mem, "w", zipfile.ZIP_DEFLATED) as z:
        for img in images:
            for zone in zones:
                dets = (db.query(Detection).filter(Detection.image_id == img.id, Detection.zone_id == zone.id,
                                                   Detection.state == "actif", Detection.validation != "rejete").all())
                if not dets:
                    continue
                with rasterio.open(img.path) as src:
                    crs = src.crs.to_string()
                    zg = geo.reproject_geom(geo.load(zone.geometry_wkt), "EPSG:4326", crs)
                    win = from_bounds(*zg.bounds, transform=src.transform).round_offsets().round_lengths()
                    win = win.intersection(Window(0, 0, src.width, src.height))
                    polys = [(geo.reproject_geom(geo.load(d.geometry_wkt), "EPSG:4326", crs)) for d in dets]
                    inv = ~src.transform
                    bands = [1, 2, 3] if src.count >= 3 else [1, 1, 1]
                    for r in range(int(win.row_off), int(win.row_off + win.height), tile_px):
                        for c in range(int(win.col_off), int(win.col_off + win.width), tile_px):
                            if n_tiles >= max_tiles:
                                break
                            tw = Window(c, r, tile_px, tile_px)
                            tb = box(*rasterio.windows.bounds(tw, src.transform))
                            # la tuile doit être entièrement dans la zone validée (pas d'objet non revu)
                            if not zg.buffer(1e-9).contains(tb):
                                continue
                            arr = src.read(bands, window=tw, boundless=True, fill_value=0)
                            if arr.dtype != np.uint8:
                                hi = np.percentile(arr, 99.5) or 1
                                arr = np.clip(arr / hi * 255, 0, 255).astype(np.uint8)
                            name = f"img{img.id}_z{zone.id}_{r}_{c}"
                            buf = io.BytesIO()
                            PILImage.fromarray(np.moveaxis(arr, 0, -1)).save(buf, "PNG")
                            z.writestr(f"images/{name}.png", buf.getvalue())
                            n_tiles += 1
                            iid = n_tiles
                            coco["images"].append({"id": iid, "file_name": f"images/{name}.png",
                                                   "width": tile_px, "height": tile_px,
                                                   "date_acquisition": img.acquisition_date,
                                                   "parcelle": zone.parcel_id, "gsd_cm": img.gsd_cm})
                            lines = []
                            for g in polys:
                                if not tb.contains(g.centroid):
                                    continue
                                gg = g.intersection(tb)
                                if gg.is_empty or gg.geom_type != "Polygon":
                                    continue
                                pts = [(inv * (x, y)) for x, y in gg.exterior.coords]
                                pts = [(px - c, py - r) for px, py in pts]
                                xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                                n_ann += 1
                                coco["annotations"].append({
                                    "id": n_ann, "image_id": iid, "category_id": 1, "iscrowd": 0,
                                    "segmentation": [[round(v, 2) for p in pts for v in p]],
                                    "bbox": [round(min(xs), 2), round(min(ys), 2),
                                             round(max(xs) - min(xs), 2), round(max(ys) - min(ys), 2)],
                                    "area": round(abs(0.5 * sum(xs[i] * ys[i + 1] - xs[i + 1] * ys[i]
                                                                for i in range(len(xs) - 1))), 2)})
                                lines.append("0 " + " ".join(f"{min(max(px / tile_px, 0), 1):.6f} "
                                                             f"{min(max(py / tile_px, 0), 1):.6f}" for px, py in pts[:-1]))
                            z.writestr(f"labels/{name}.txt", "\n".join(lines))
        if n_tiles == 0:
            raise ValueError("Aucune tuile entièrement comprise dans une zone validée : "
                             "agrandissez les zones validées ou réduisez la taille de tuile.")
        z.writestr("annotations_coco.json", json.dumps(coco))
        z.writestr("dataset.yaml", "path: .\ntrain: images\nval: images\nnames:\n  0: potet\n")
        z.writestr("LISEZMOI.txt",
                   "Jeu d'entraînement exporté depuis PotetVision.\n"
                   f"{n_tiles} tuiles de {tile_px}x{tile_px} px, {n_ann} potets annotés.\n"
                   "Formats : COCO (annotations_coco.json) et YOLO-seg (labels/*.txt).\n"
                   "Source : parcelles validées par les agents (contours corrigés inclus, rejets exclus).\n"
                   "Usage interne DRANEF : aucune réutilisation ni diffusion sans accord écrit (CPT Art. 3).\n")
    return mem.getvalue(), {"tuiles": n_tiles, "annotations": n_ann}
