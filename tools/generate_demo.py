"""Génère un jeu de démonstration réaliste :
  - orthophotos GeoTIFF RGB à 2 cm/pixel (UTM 30N, région de l'Oriental) ;
  - parcelles (GeoJSON) dont une sans potets ;
  - annotations de référence (vérité terrain) pour l'essai de conformité.

Usage : python tools/generate_demo.py [dossier_sortie]
"""
import json
import math
import os
import sys

import cv2
import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from shapely.geometry import Polygon, box, mapping
from shapely.ops import transform as stransform

GSD = 0.02
W, H = 6000, 5000            # 120 m x 100 m = 1,2 ha
LON0, LAT0 = -2.0710, 34.5530  # secteur de reboisement fictif, Oriental

to_utm = Transformer.from_crs(4326, 32630, always_xy=True).transform
to_wgs = Transformer.from_crs(32630, 4326, always_xy=True).transform


def noise(rng, h, w, scale, amp):
    sh, sw = max(h // scale, 2), max(w // scale, 2)
    n = rng.standard_normal((sh, sw)).astype(np.float32)
    n = cv2.GaussianBlur(n, (0, 0), 1.2)
    n = cv2.resize(n, (w, h), interpolation=cv2.INTER_CUBIC)
    return n / (n.std() + 1e-6) * amp


def near(pts, x, y, dist):
    return bool((((pts[:, 0] - x) ** 2 + (pts[:, 1] - y) ** 2) < dist * dist).any())


def make_scene(seed, date, out_tif, x0, y0, potets_extra=0.0):
    rng = np.random.default_rng(seed)
    # --- sol
    lum = 158 + noise(rng, H, W, 400, 10) + noise(rng, H, W, 60, 6) + noise(rng, H, W, 8, 4) + \
        rng.normal(0, 3.0, (H, W)).astype(np.float32)
    tint = noise(rng, H, W, 300, 0.04)
    img = np.empty((H, W, 3), np.float32)
    img[..., 0] = lum * (1.12 + tint)
    img[..., 1] = lum * (0.95 + tint * 0.5)
    img[..., 2] = lum * 0.74

    # --- traces de pneus (bandes légèrement plus sombres)
    delta = np.zeros((H, W), np.float32)
    for _ in range(2):
        yy = int(rng.integers(500, H - 500))
        dy = int(rng.integers(-300, 300))
        for off in (0, 90):
            cv2.line(delta, (0, yy + off), (W, yy + off + dy), -12.0, 22)
    # --- cailloux (petits, sous la taille minimale d'un potet)
    for _ in range(9000):
        x, y = int(rng.integers(0, W)), int(rng.integers(0, H))
        r = int(rng.integers(2, 6))
        v = float(rng.choice([45.0, -40.0]))
        cv2.circle(delta, (x, y), r, v, -1, lineType=cv2.LINE_AA)
    delta = cv2.GaussianBlur(delta, (0, 0), 0.8)
    img += delta[..., None]

    # --- potets : rangées suivant les courbes de niveau
    refs = []
    row_sp = 3.5 / GSD
    along = 3.0 / GSD
    xmax_potets = 100 / GSD  # la bande est (P-03) reste sans potets
    k = 0
    yrow = 180.0
    while yrow < H - 150:
        phase = rng.uniform(0, 2 * np.pi)
        amp = rng.uniform(40, 110)
        x = rng.uniform(80, 160)
        while x < xmax_potets - 60:
            yc = yrow + amp * math.sin(2 * math.pi * x / 4200 + phase) + rng.normal(0, 6)
            xc = x + rng.normal(0, 8)
            x += along * rng.uniform(0.9, 1.1)
            if rng.random() < 0.04:
                continue  # potet non creusé
            # espacement minimal réaliste entre deux potets (1,4 m)
            if any((q.centroid.x - (x0 + xc * GSD)) ** 2 + (q.centroid.y - (y0 - yc * GSD)) ** 2 < 1.96
                   for q in refs[-60:]):
                continue
            rx = rng.uniform(0.27, 0.40) / GSD
            ry = rx * rng.uniform(0.75, 0.95)
            ang = rng.uniform(-25, 25)
            depth = rng.uniform(0.28, 0.48) if rng.random() > 0.08 else rng.uniform(0.18, 0.26)
            # patch local
            R = int(max(rx, ry) * 1.9)
            x0p, y0p = int(xc) - R, int(yc) - R
            if x0p < 0 or y0p < 0 or x0p + 2 * R >= W or y0p + 2 * R >= H:
                continue
            yy, xx = np.mgrid[-R:R, -R:R].astype(np.float32)
            t = math.radians(ang)
            u = (xx * math.cos(t) + yy * math.sin(t)) / rx
            v = (-xx * math.sin(t) + yy * math.cos(t)) / ry
            d = np.sqrt(u * u + v * v)
            prof = 1 / (1 + np.exp((d - 1) * 9))          # cuvette
            rim = np.exp(-((d - 1.3) ** 2) / 0.04) * np.clip(v, 0, None)  # bourrelet aval
            f = 1 - depth * prof + 0.16 * rim
            patch = img[y0p:y0p + 2 * R, x0p:x0p + 2 * R]
            patch *= f[..., None]
            patch[..., 0] *= 1 - 0.05 * prof  # terre fraîche, légèrement plus froide
            # vérité terrain : contour de la cuvette (d = 1)
            angs = np.linspace(0, 2 * np.pi, 32, endpoint=False)
            pts = []
            for a in angs:
                pu, pv = math.cos(a) * rx, math.sin(a) * ry
                px = xc + pu * math.cos(t) - pv * math.sin(t)
                py = yc + pu * math.sin(t) + pv * math.cos(t)
                pts.append((x0 + px * GSD, y0 - py * GSD))
            refs.append(Polygon(pts))
            k += 1
        yrow += row_sp * rng.uniform(0.92, 1.08)

    # --- arbustes (végétation verte) et leurs ombres
    centers = np.array([[p.centroid.x, p.centroid.y] for p in refs]) if refs else np.zeros((0, 2))
    centers_px = np.c_[(centers[:, 0] - x0) / GSD, (y0 - centers[:, 1]) / GSD] if len(centers) else centers
    placed = 0
    while placed < 140:
        x, y = int(rng.integers(0, W)), int(rng.integers(0, H))
        r = int(rng.uniform(0.3, 1.0) / GSD)
        # conditions de visibilité : la végétation ne masque pas les potets
        if len(centers_px) and near(centers_px, x, y, r * 1.6 + 45):
            continue
        placed += 1
        m = np.zeros((2 * r + 40, 2 * r + 40), np.uint8)
        for _ in range(6):
            cv2.circle(m, (r + 20 + int(rng.normal(0, r / 3)), r + 20 + int(rng.normal(0, r / 3))),
                       int(r * rng.uniform(0.4, 0.8)), 1, -1)
        m = cv2.GaussianBlur(m.astype(np.float32), (0, 0), 2)
        ys, xs = y - r - 20, x - r - 20
        if xs < 0 or ys < 0 or xs + m.shape[1] >= W or ys + m.shape[0] >= H:
            continue
        sh = np.roll(np.roll(m, 14, 0), 10, 1)  # ombre portée
        reg = img[ys:ys + m.shape[0], xs:xs + m.shape[1]]
        reg *= (1 - 0.35 * sh * (1 - m))[..., None]
        green = np.array([70, 98, 52], np.float32)
        reg[:] = reg * (1 - m[..., None]) + (green + rng.normal(0, 6, 3)) * m[..., None]

    img = np.clip(img, 0, 255).astype(np.uint8)
    transform = from_origin(x0, y0, GSD, GSD)
    prof = dict(driver="GTiff", width=W, height=H, count=3, dtype="uint8", crs="EPSG:32630",
                transform=transform, compress="DEFLATE", tiled=True, blockxsize=512, blockysize=512,
                photometric="RGB")
    with rasterio.open(out_tif, "w", **prof) as dst:
        for i in range(3):
            dst.write(img[..., i], i + 1)
        dst.update_tags(DATE_ACQUISITION=date, CAPTEUR="Drone RGB 20MP (démo)")
        dst.build_overviews([2, 4, 8, 16, 32], Resampling.average)
    return refs


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "demo_data")
    os.makedirs(out, exist_ok=True)
    x0, y0 = to_utm(LON0, LAT0)
    print("Génération de l'orthophoto 1 (2026-10-15)…")
    refs = make_scene(7, "2026-10-15", os.path.join(out, "ortho_Ain-Lehjar_2026-10-15.tif"), x0, y0)

    # parcelles (WGS84)
    def P(xa, xb, ya, yb):
        g = box(x0 + xa, y0 - yb, x0 + xb, y0 - ya)
        return stransform(to_wgs, g)
    parcels = [("P-01", "Parcelle 01 - versant ouest", P(2, 55, 2, 98)),
               ("P-02", "Parcelle 02 - versant centre", P(55, 99, 2, 98)),
               ("P-03", "Parcelle 03 - témoin sans potets", P(101, 118, 2, 98))]
    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"id_parcelle": pid, "nom": nom}, "geometry": mapping(g)}
        for pid, nom, g in parcels]}
    with open(os.path.join(out, "parcelles_Ain-Lehjar.geojson"), "w") as f:
        json.dump(fc, f, ensure_ascii=False)

    # vérité terrain par parcelle (WGS84)
    for pid, _, g in parcels:
        gu = stransform(to_utm, g)
        feats = [{"type": "Feature", "properties": {"id": i},
                  "geometry": mapping(stransform(to_wgs, r))}
                 for i, r in enumerate(refs) if gu.contains(r.centroid)]
        with open(os.path.join(out, f"reference_{pid}.geojson"), "w") as f:
            json.dump({"type": "FeatureCollection", "features": feats}, f)
        print(f"  {pid} : {len(feats)} potets de référence")

    print("Génération de l'orthophoto 2 (nouvelle acquisition 2026-11-20)…")
    refs2 = make_scene(11, "2026-11-20", os.path.join(out, "ortho_Ain-Lehjar_2026-11-20.tif"), x0, y0)
    for pid, _, g in parcels:
        gu = stransform(to_utm, g)
        feats = [{"type": "Feature", "properties": {"id": i},
                  "geometry": mapping(stransform(to_wgs, r))}
                 for i, r in enumerate(refs2) if gu.contains(r.centroid)]
        with open(os.path.join(out, f"reference_{pid}_2026-11-20.geojson"), "w") as f:
            json.dump({"type": "FeatureCollection", "features": feats}, f)
    print("Terminé :", os.path.abspath(out))


if __name__ == "__main__":
    main()
