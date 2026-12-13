"""Indicateurs de performance (Article 4 du CPT).

- Précision = VP / (VP + FP) ; Rappel = VP / (VP + FN)
- Appariement univoque (un-à-un) avec les annotations de référence, IoU ≥ 0,50
- Erreur de comptage = |détecté − référence| / référence × 100
- Parcelles sans potets : nombre de fausses détections (et densité par ha)
- Qualité de segmentation : IoU moyen / médian des paires appariées
"""
from __future__ import annotations

import numpy as np
from shapely.strtree import STRtree

from .geo import area_ha, to_metric


def match(preds, refs, iou_thr=0.5):
    """preds : [(geom, score)] ; refs : [geom] — géométries en mètres (même SCR).

    Appariement glouton par IoU décroissant (équivalent à l'appariement optimal
    lorsque les objets ne se chevauchent pas, cas des potets).
    """
    tree = STRtree(refs) if refs else None
    cands = []
    for i, (g, _s) in enumerate(preds):
        if tree is None:
            break
        for j in tree.query(g):
            r = refs[j]
            inter = g.intersection(r).area
            if inter <= 0:
                continue
            iou = inter / (g.area + r.area - inter)
            if iou >= iou_thr:
                cands.append((iou, i, int(j)))
    cands.sort(reverse=True)
    used_p, used_r, pairs = set(), set(), []
    for iou, i, j in cands:
        if i in used_p or j in used_r:
            continue
        used_p.add(i)
        used_r.add(j)
        pairs.append((i, j, iou))
    return pairs


def evaluate(pred_geoms_4326, pred_scores, ref_geoms_4326, zone_geom_4326, iou_thr=0.5):
    preds = [(to_metric(g), s) for g, s in zip(pred_geoms_4326, pred_scores)]
    refs = [to_metric(g) for g in ref_geoms_4326]
    n_ref, n_pred = len(refs), len(preds)
    zone_ha = area_ha(zone_geom_4326) if zone_geom_4326 is not None else None
    if n_ref == 0:
        return {
            "type": "parcelle_sans_potets",
            "n_reference": 0, "n_detecte": n_pred,
            "fausses_detections": n_pred,
            "fausses_detections_par_ha": round(n_pred / zone_ha, 2) if zone_ha else None,
            "surface_ha": round(zone_ha, 4) if zone_ha else None,
            "seuil_iou": iou_thr,
        }
    pairs = match(preds, refs, iou_thr)
    vp = len(pairs)
    fp = n_pred - vp
    fn = n_ref - vp
    prec = vp / (vp + fp) if (vp + fp) else 0.0
    rec = vp / (vp + fn) if (vp + fn) else 0.0
    f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
    ious = np.array([p[2] for p in pairs]) if pairs else np.array([0.0])
    err = abs(n_pred - n_ref) / n_ref * 100
    return {
        "type": "parcelle_avec_potets",
        "n_reference": n_ref, "n_detecte": n_pred,
        "VP": vp, "FP": fp, "FN": fn,
        "precision": round(prec * 100, 2), "rappel": round(rec * 100, 2), "f1": round(f1 * 100, 2),
        "erreur_comptage_pct": round(err, 2),
        "iou_moyen": round(float(ious.mean()), 3), "iou_median": round(float(np.median(ious)), 3),
        "iou_p10": round(float(np.percentile(ious, 10)), 3),
        "seuil_iou": iou_thr,
        "surface_ha": round(zone_ha, 4) if zone_ha else None,
        "conforme_precision": prec >= 0.97, "conforme_rappel": rec >= 0.97, "conforme_comptage": err < 3,
    }
