"""Moteur de détection, segmentation et comptage des potets.

Pipeline (CPU, OpenCV) — modèle « PV-Seg » :
  1. lecture tuilée de l'orthophoto (fenêtres avec recouvrement) limitée à l'emprise de la zone ;
  2. normalisation radiométrique et estimation du fond local (sol) ;
  3. carte de « dépression » (contraste potet / sol) + masque végétation (indice ExG) ;
  4. segmentation adaptative, morphologie, extraction des contours ;
  5. filtrage géométrique (diamètre, circularité, compacité) et score de confiance ;
  6. dédoublonnage aux bordures des tuiles (règle du cœur de tuile + NMS spatiale) ;
  7. vectorisation des contours en coordonnées terrain, rattachement à la zone.

L'architecture est indépendante du moteur : `detect_zone` peut être remplacée par un
réseau de segmentation d'instances (ex. Mask R-CNN / YOLO-seg) sur GPU sans changer
le reste de la plateforme (même format de sortie).
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import cv2
import numpy as np
import rasterio
from rasterio.windows import Window, from_bounds
from shapely.geometry import Point, Polygon
from shapely.prepared import prep

BASE_VERSION = "PV-Seg 1.0"


@dataclass
class Params:
    diam_min_m: float = 0.30
    diam_max_m: float = 1.20
    sensibilite: float = 0.4        # 0 = strict, 1 = très sensible
    score_min: float = 0.40
    circularite_min: float = 0.70
    elongation_max: float = 1.8
    hysteresis: float = 1.0  # < 1 : contours étendus par hystérésis
    exclure_vegetation: bool = True
    tile_px: int = 2048

    @classmethod
    def from_dict(cls, d: dict | None):
        p = cls()
        for k, v in (d or {}).items():
            if hasattr(p, k) and v is not None:
                setattr(p, k, type(getattr(p, k))(v))
        return p

    def to_dict(self):
        return asdict(self)


def _gsd_m(src) -> float:
    if src.crs.is_geographic:
        lat = (src.bounds.top + src.bounds.bottom) / 2
        return abs(src.res[0]) * 111_320 * math.cos(math.radians(lat))
    f = src.crs.linear_units_factor[1] if src.crs.linear_units_factor else 1.0
    return abs(src.res[0]) * f


def _analyse_tile(rgb: np.ndarray, valid: np.ndarray, gsd: float, p: Params):
    """Retourne la liste des candidats (contour en px locaux, score, aire px)."""
    rgb = rgb.astype(np.float32)
    if rgb.max() > 255:
        hi = np.percentile(rgb[:, valid], 99.5) if valid.any() else rgb.max()
        rgb = np.clip(rgb / max(hi, 1) * 255, 0, 255)
    r, g, b = rgb
    gray = 0.299 * r + 0.587 * g + 0.114 * b

    dmin = max(p.diam_min_m / gsd, 3)
    dmax = max(p.diam_max_m / gsd, dmin + 2)

    # Fond local (sol) estimé à basse résolution pour la rapidité
    scale = 4
    small = cv2.resize(gray, (gray.shape[1] // scale, gray.shape[0] // scale), interpolation=cv2.INTER_AREA)
    sig = max(dmax * 1.5 / scale, 2)
    bg = cv2.GaussianBlur(small, (0, 0), sig)
    bg = cv2.resize(bg, (gray.shape[1], gray.shape[0]), interpolation=cv2.INTER_LINEAR)

    dark = bg - gray
    dark = cv2.GaussianBlur(dark, (0, 0), max(dmin / 8, 0.8))
    dv = dark[valid]
    if dv.size < 100:
        return []
    med = np.median(dv)
    mad = np.median(np.abs(dv - med)) * 1.4826 + 1e-3
    k = 4.2 - 2.6 * float(np.clip(p.sensibilite, 0, 1))
    thr = med + k * mad

    # seuillage par hystérésis : germes au seuil fort, extension au seuil faible
    thr_low = med + p.hysteresis * k * mad
    high = ((dark > thr) & valid).astype(np.uint8)
    low = ((dark > thr_low) & valid).astype(np.uint8)
    ks = max(int(dmin / 4), 1) | 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ks, ks))
    low = cv2.morphologyEx(low, cv2.MORPH_OPEN, kernel)
    n, lab = cv2.connectedComponents(low, connectivity=8)
    seeded = np.zeros(n, bool)
    seeded[np.unique(lab[high > 0])] = True
    seeded[0] = False
    binary = seeded[lab].astype(np.uint8)
    binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel)

    exg = None
    if p.exclure_vegetation:
        s = r + g + b + 1e-3
        exg = (2 * g - r - b) / s

    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    amin = math.pi * (dmin / 2) ** 2
    amax = math.pi * (dmax / 2) ** 2
    out = []
    for c in contours:
        a = cv2.contourArea(c)
        if a < amin or a > amax * 1.3 or len(c) < 5:
            continue
        hull = cv2.convexHull(c)
        per = cv2.arcLength(hull, True)  # périmètre de l'enveloppe : robuste au crénelage
        circ = 4 * math.pi * a / (per * per + 1e-6)
        if circ < p.circularite_min:
            continue
        (_, _), (ea, eb), _ = cv2.fitEllipse(c)
        elong = max(ea, eb) / (min(ea, eb) + 1e-6)
        if elong > p.elongation_max:
            continue
        sol = a / (cv2.contourArea(hull) + 1e-6)
        x, y, w, h = cv2.boundingRect(c)
        m = np.zeros((h, w), np.uint8)
        cv2.drawContours(m, [c - [x, y]], -1, 1, -1)
        m = m.astype(bool)
        contrast = float(dark[y:y + h, x:x + w][m].mean())
        if exg is not None:
            veg = float(exg[y:y + h, x:x + w][m].mean())
            if veg > 0.06:
                continue
        c_term = np.clip((contrast - thr) / (3 * mad), 0, 1)
        s_term = np.clip((circ - 0.35) / 0.5, 0, 1)
        o_term = np.clip((sol - 0.70) / 0.25, 0, 1)
        d_eq = math.sqrt(4 * a / math.pi)
        size_term = 1.0 if dmin * 1.1 <= d_eq <= dmax * 0.9 else 0.6
        score = float(0.30 + 0.70 * (0.45 * c_term + 0.30 * s_term + 0.25 * o_term) * size_term)
        if score < p.score_min:
            continue
        M = cv2.moments(c)
        cx, cy = M["m10"] / (M["m00"] + 1e-9), M["m01"] / (M["m00"] + 1e-9)
        eps = max(0.6, d_eq * 0.03)
        poly = cv2.approxPolyDP(c, eps, True).reshape(-1, 2)
        if len(poly) < 4:
            poly = c.reshape(-1, 2)
        out.append({"poly": poly.astype(np.float64), "cx": cx, "cy": cy,
                    "score": min(score, 0.999), "d_px": d_eq})
    return out


def detect_zone(path: str, zone_geom_raster_crs, params: Params, progress_cb=None):
    """Détecte les potets dans la zone (géométrie exprimée dans le SCR du raster).

    Retour : liste de dicts {geom (shapely, SCR raster), score, area_m2}.
    """
    p = params
    results = []
    with rasterio.open(path) as src:
        gsd = _gsd_m(src)
        tf = src.transform
        zb = zone_geom_raster_crs.bounds
        win = from_bounds(*zb, transform=tf).round_offsets().round_lengths()
        win = win.intersection(Window(0, 0, src.width, src.height))
        col0, row0, W, H = int(win.col_off), int(win.row_off), int(win.width), int(win.height)
        T = p.tile_px
        ov = int(math.ceil(p.diam_max_m / gsd * 1.5)) + 8
        step = T - 2 * ov
        tiles = [(c, r) for r in range(row0, row0 + H, step) for c in range(col0, col0 + W, step)]
        zone_p = prep(zone_geom_raster_crs)
        bands = [1, 2, 3] if src.count >= 3 else [1, 1, 1]
        for i, (c, r) in enumerate(tiles):
            rw = Window(c - ov, r - ov, step + 2 * ov, step + 2 * ov)
            rgb = src.read(bands, window=rw, boundless=True, fill_value=0)
            msk = src.read_masks(1, window=rw, boundless=True) > 0
            valid = msk & (rgb.sum(axis=0) > 0)
            for d in _analyse_tile(rgb, valid, gsd, p):
                # règle du cœur de tuile : un objet n'appartient qu'à une seule tuile
                if not (ov <= d["cx"] < ov + step and ov <= d["cy"] < ov + step):
                    continue
                gx, gy = d["cx"] + c - ov, d["cy"] + r - ov
                X, Y = tf * (gx + 0.5, gy + 0.5)
                if not zone_p.contains(Point(X, Y)):
                    continue
                pts = [tf * (px + c - ov + 0.5, py + r - ov + 0.5) for px, py in d["poly"]]
                g = Polygon(pts)
                if not g.is_valid:
                    g = g.buffer(0)
                if g.is_empty:
                    continue
                results.append({"geom": g, "score": d["score"], "gx": gx, "gy": gy,
                                "d_px": d["d_px"], "area_m2": g.area if not src.crs.is_geographic else None})
            if progress_cb:
                progress_cb((i + 1) / len(tiles))
        # NMS spatiale de sécurité (doublons résiduels aux jonctions)
        results.sort(key=lambda d: -d["score"])
        kept, grid = [], {}
        cell = max(p.diam_min_m / gsd, 4)
        for d in results:
            key = (int(d["gx"] // cell), int(d["gy"] // cell))
            dup = False
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for o in grid.get((key[0] + dx, key[1] + dy), []):
                        if math.hypot(o["gx"] - d["gx"], o["gy"] - d["gy"]) < 0.5 * min(o["d_px"], d["d_px"]):
                            dup = True
            if not dup:
                kept.append(d)
                grid.setdefault(key, []).append(d)
    return kept
