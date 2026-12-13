"""Exports SIG (KML, GeoJSON, Shapefile, CSV) et import des limites de parcelles."""
from __future__ import annotations

import csv
import io
import json
import os
import re
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from collections import defaultdict
from xml.sax.saxutils import escape

import shapefile
from pyproj import CRS
from shapely.geometry import MultiPolygon, Polygon, mapping, shape

from . import geo

WGS84_PRJ = CRS.from_epsg(4326).to_wkt("WKT1_ESRI")

FIELDS = [
    # (csv/geojson, shapefile (≤10 car.), type, description)
    ("id_unique", "ID_UNIQUE", "C", "Identifiant unique et pérenne du potet"),
    ("longitude", "LONGITUDE", "N", "Longitude du centroïde (degrés décimaux, WGS84 / EPSG:4326)"),
    ("latitude", "LATITUDE", "N", "Latitude du centroïde (degrés décimaux, WGS84 / EPSG:4326)"),
    ("score_confiance", "SCORE", "N", "Score de confiance du modèle (0 à 1) ; 1,0 pour un ajout manuel"),
    ("id_parcelle", "ID_PARCEL", "C", "Identifiant de la parcelle / zone d'intérêt"),
    ("date_acquisition", "DATE_ACQ", "C", "Date d'acquisition de l'orthophotographie (AAAA-MM-JJ)"),
    ("version_modele", "VERS_MOD", "C", "Version du modèle ayant produit la détection"),
    ("statut_validation", "STATUT", "C", "non_valide | valide | rejete"),
    ("origine", "ORIGINE", "C", "auto (modèle) | manuel (ajout par un agent)"),
    ("contour_modifie", "MODIFIE", "C", "oui si le contour a été corrigé manuellement"),
    ("surface_m2", "SURF_M2", "N", "Surface de l'emprise du potet (m²), calculée en UTM"),
    ("projet", "PROJET", "C", "Nom du projet"),
]


def rows_from(dets, zone_names, project_name):
    for d in dets:
        yield {
            "id_unique": d.uid, "longitude": round(d.lon, 8), "latitude": round(d.lat, 8),
            "score_confiance": round(d.score, 4), "id_parcelle": zone_names.get(d.zone_id, ""),
            "date_acquisition": d.acquisition_date or "", "version_modele": d.model_version or "",
            "statut_validation": d.validation, "origine": d.source,
            "contour_modifie": "oui" if d.modified else "non", "surface_m2": round(d.area_m2 or 0, 4),
            "projet": project_name,
        }, geo.load(d.geometry_wkt)


def dictionary_txt(fmt):
    lines = ["DICTIONNAIRE DES CHAMPS — Résultats de détection des potets", "=" * 62, "",
             "Système de coordonnées : WGS 84 (EPSG:4326), coordonnées en degrés décimaux.",
             "Géométrie : polygone représentant l'emprise (contour) de chaque potet.", "",
             f"{'Champ' if fmt != 'shp' else 'Champ SHP':<20}{'Type':<8}Description", "-" * 62]
    for f, s, t, desc in FIELDS:
        name = s if fmt == "shp" else f
        lines.append(f"{name:<20}{'texte' if t == 'C' else 'nombre':<8}{desc}")
    lines += ["", "Fichier totaux_par_parcelle.csv : nombre de potets actifs, validés, non validés,",
              "ajoutés manuellement et surface moyenne, par parcelle."]
    return "\n".join(lines)


def totals_csv(dets, zone_names, zone_area):
    agg = defaultdict(lambda: {"total": 0, "valide": 0, "non_valide": 0, "rejete": 0, "manuel": 0, "surf": 0.0})
    for d in dets:
        a = agg[d.zone_id]
        a["total"] += 1
        a[d.validation] += 1
        a["manuel"] += d.source == "manuel"
        a["surf"] += d.area_m2 or 0
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["id_parcelle", "surface_parcelle_ha", "nb_potets", "densite_potets_ha", "nb_valides",
                "nb_non_valides", "nb_rejetes", "nb_ajouts_manuels", "surface_moyenne_potet_m2"])
    for zid, a in sorted(agg.items(), key=lambda kv: zone_names.get(kv[0], "")):
        ha = zone_area.get(zid) or 0
        w.writerow([zone_names.get(zid, zid), round(ha, 4), a["total"], round(a["total"] / ha, 1) if ha else "",
                    a["valide"], a["non_valide"], a["rejete"], a["manuel"], round(a["surf"] / max(a["total"], 1), 3)])
    return buf.getvalue()


def _kml(rows):
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>Potets</name>',
           '<Style id="p"><LineStyle><color>ff00d7ff</color><width>1.5</width></LineStyle>'
           '<PolyStyle><color>5500d7ff</color></PolyStyle></Style>']
    for props, g in rows:
        polys = g.geoms if isinstance(g, MultiPolygon) else [g]
        ext = "".join(f'<Data name="{k}"><value>{escape(str(v))}</value></Data>' for k, v in props.items())
        geoms = "".join(
            "<Polygon><outerBoundaryIs><LinearRing><coordinates>"
            + " ".join(f"{x:.8f},{y:.8f},0" for x, y in p.exterior.coords)
            + "</coordinates></LinearRing></outerBoundaryIs></Polygon>" for p in polys)
        if len(polys) > 1:
            geoms = f"<MultiGeometry>{geoms}</MultiGeometry>"
        out.append(f'<Placemark><name>{props["id_unique"]}</name><styleUrl>#p</styleUrl>'
                   f'<ExtendedData>{ext}</ExtendedData>{geoms}</Placemark>')
    out.append("</Document></kml>")
    return "\n".join(out)


def build_export(fmt, dets, zone_names, zone_area, project_name, base_name):
    """Retourne (bytes_zip, nom_fichier)."""
    rows = list(rows_from(dets, zone_names, project_name))
    mem = io.BytesIO()
    with zipfile.ZipFile(mem, "w", zipfile.ZIP_DEFLATED) as z:
        if fmt == "geojson":
            fc = {"type": "FeatureCollection", "name": base_name,
                  "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}},
                  "features": [{"type": "Feature", "properties": p, "geometry": mapping(g)} for p, g in rows]}
            z.writestr(f"{base_name}.geojson", json.dumps(fc, ensure_ascii=False))
        elif fmt == "kml":
            z.writestr(f"{base_name}.kml", _kml(rows))
        elif fmt == "csv":
            buf = io.StringIO()
            w = csv.writer(buf, delimiter=";")
            w.writerow([f[0] for f in FIELDS] + ["contour_wkt"])
            for p, g in rows:
                w.writerow([p[f[0]] for f in FIELDS] + [g.wkt])
            z.writestr(f"{base_name}.csv", "﻿" + buf.getvalue())
        elif fmt == "shp":
            with tempfile.TemporaryDirectory() as td:
                path = os.path.join(td, base_name)
                w = shapefile.Writer(path, shapeType=shapefile.POLYGON, encoding="utf-8")
                for f, s, t, _ in FIELDS:
                    if t == "N":
                        w.field(s, "N", 18, 8)
                    else:
                        w.field(s, "C", 80)
                for p, g in rows:
                    polys = g.geoms if isinstance(g, MultiPolygon) else [g]
                    parts = []
                    for poly in polys:
                        ext = list(poly.exterior.coords)
                        if Polygon(ext).exterior.is_ccw:
                            ext = ext[::-1]  # anneau extérieur horaire (norme ESRI)
                        parts.append(ext)
                    w.poly(parts)
                    w.record(*[p[f[0]] for f in FIELDS])
                w.close()
                for ext in ("shp", "shx", "dbf"):
                    z.write(f"{path}.{ext}", f"{base_name}.{ext}")
                z.writestr(f"{base_name}.prj", WGS84_PRJ)
                z.writestr(f"{base_name}.cpg", "UTF-8")
        else:
            raise ValueError("Format inconnu")
        z.writestr("dictionnaire_des_champs.txt", dictionary_txt(fmt))
        z.writestr("systeme_de_coordonnees.txt",
                   "WGS 84 — EPSG:4326 (longitude, latitude en degrés décimaux)\n\n" + WGS84_PRJ)
        z.writestr("totaux_par_parcelle.csv", "﻿" + totals_csv(dets, zone_names, zone_area))
    return mem.getvalue()


# --------------------------------------------------------------------------- import de parcelles
ID_KEYS = ["id_parcelle", "parcelle", "id_parcel", "code", "num", "numero", "id", "nom", "name"]


def _pick_id(props, i):
    low = {k.lower(): v for k, v in (props or {}).items()}
    for k in ID_KEYS:
        if k in low and low[k] not in (None, ""):
            return str(low[k])
    return f"Z-{i + 1:02d}"


def _polys(g):
    if g.geom_type in ("Polygon", "MultiPolygon"):
        return g if g.is_valid else g.buffer(0)
    return None


def parse_zones(filename: str, data: bytes):
    """Retourne une liste [(id_parcelle, géométrie WGS84)]."""
    name = filename.lower()
    out = []
    if name.endswith((".geojson", ".json")):
        gj = json.loads(data.decode("utf-8-sig"))
        crs_name = (gj.get("crs") or {}).get("properties", {}).get("name")
        feats = gj["features"] if gj.get("type") == "FeatureCollection" else [gj]
        for i, f in enumerate(feats):
            g = _polys(shape(f["geometry"]))
            if g is None:
                continue
            if crs_name and "CRS84" not in crs_name and "4326" not in crs_name:
                g = geo.reproject_geom(g, crs_name, "EPSG:4326")
            out.append((_pick_id(f.get("properties"), i), g))
    elif name.endswith(".kml"):
        root = ET.fromstring(data)
        ns = {"k": root.tag.split("}")[0].strip("{")} if root.tag.startswith("{") else {"k": ""}
        pre = "k:" if ns["k"] else ""
        for i, pm in enumerate(root.iter(f"{{{ns['k']}}}Placemark" if ns["k"] else "Placemark")):
            nm = pm.find(f"{pre}name", ns)
            polys = []
            for poly in pm.iter(f"{{{ns['k']}}}Polygon" if ns["k"] else "Polygon"):
                coords = poly.find(f".//{pre}outerBoundaryIs//{pre}coordinates", ns)
                if coords is None:
                    continue
                pts = [tuple(map(float, c.split(",")[:2])) for c in coords.text.split()]
                if len(pts) >= 3:
                    polys.append(Polygon(pts))
            if polys:
                g = _polys(polys[0] if len(polys) == 1 else MultiPolygon(polys))
                out.append((nm.text.strip() if nm is not None and nm.text else f"Z-{i + 1:02d}", g))
    elif name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            shp = [n for n in z.namelist() if n.lower().endswith(".shp")]
            if not shp:
                raise ValueError("Aucun fichier .shp dans l'archive.")
            base = shp[0][:-4]
            files = {ext: io.BytesIO(z.read(base + "." + ext)) for ext in ("shp", "shx", "dbf")
                     if base + "." + ext in z.namelist()}
            prj = z.read(base + ".prj").decode() if base + ".prj" in z.namelist() else None
            r = shapefile.Reader(shp=files["shp"], shx=files.get("shx"), dbf=files.get("dbf"))
            names = [f[0] for f in r.fields[1:]]
            src_crs = CRS.from_wkt(prj) if prj else CRS.from_epsg(4326)
            for i, sr in enumerate(r.iterShapeRecords()):
                g = _polys(shape(sr.shape.__geo_interface__))
                if g is None:
                    continue
                if not src_crs.equals(CRS.from_epsg(4326)):
                    g = geo.reproject_geom(g, src_crs.to_wkt(), "EPSG:4326")
                out.append((_pick_id(dict(zip(names, sr.record)), i), g))
    else:
        raise ValueError("Format non pris en charge : GeoJSON, KML ou Shapefile zippé (.zip).")
    if not out:
        raise ValueError("Aucun polygone trouvé dans le fichier.")
    return out


def safe_name(s):
    return re.sub(r"[^A-Za-z0-9_-]+", "_", s).strip("_")[:60] or "export"
