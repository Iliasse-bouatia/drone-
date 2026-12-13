"""Outils géospatiaux : emprises, surfaces, reprojections, tuiles XYZ."""
from __future__ import annotations

import io
import math
import threading
from functools import lru_cache

import numpy as np
import rasterio
from PIL import Image as PILImage
from pyproj import CRS, Transformer
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_geom
from rasterio.windows import from_bounds
from shapely import wkt as swkt
from shapely.geometry import box, mapping, shape
from shapely.ops import transform as stransform, unary_union

WGS84 = CRS.from_epsg(4326)


def utm_crs_for(lon: float, lat: float) -> CRS:
    zone = int((lon + 180) // 6) + 1
    return CRS.from_epsg((32600 if lat >= 0 else 32700) + zone)


def to_metric(geom_4326):
    """Reprojette une géométrie WGS84 dans l'UTM local (pour surfaces en m²)."""
    c = geom_4326.centroid
    crs = utm_crs_for(c.x, c.y)
    tr = Transformer.from_crs(WGS84, crs, always_xy=True).transform
    return stransform(tr, geom_4326)


def area_ha(geom_4326) -> float:
    if geom_4326 is None or geom_4326.is_empty:
        return 0.0
    return to_metric(geom_4326).area / 10_000.0


def area_m2(geom_4326) -> float:
    return to_metric(geom_4326).area


def load(wkt_str):
    return swkt.loads(wkt_str) if wkt_str else None


def reproject_geom(geom, src_crs, dst_crs):
    if CRS.from_user_input(src_crs) == CRS.from_user_input(dst_crs):
        return geom
    return shape(transform_geom(src_crs, dst_crs, mapping(geom)))


def raster_info(path: str) -> dict:
    with rasterio.open(path) as src:
        if src.crs is None:
            raise ValueError("Le fichier n'est pas géoréférencé (aucun système de coordonnées).")
        fp = box(*src.bounds)
        fp4326 = reproject_geom(fp, src.crs, "EPSG:4326")
        # GSD : taille de pixel au sol en cm
        if src.crs.is_geographic:
            c = fp4326.centroid
            m_per_deg = 111_320 * math.cos(math.radians(c.y))
            gsd = abs(src.res[0]) * m_per_deg * 100
        else:
            unit = src.crs.linear_units_factor[1] if src.crs.linear_units_factor else 1.0
            gsd = abs(src.res[0]) * unit * 100
        date = None
        tags = src.tags()
        for k in ("TIFFTAG_DATETIME", "DATE_ACQUISITION", "ACQUISITION_DATE"):
            if k in tags:
                date = tags[k][:10].replace(":", "-")
        return {
            "crs": src.crs.to_string(),
            "gsd_cm": round(gsd, 3),
            "width": src.width,
            "height": src.height,
            "bands": src.count,
            "footprint_wkt": fp4326.wkt,
            "footprint_ha": round(area_ha(fp4326), 4),
            "acquisition_date": date,
        }


# --------------------------------------------------------------------------- tuiles
_vrt_lock = threading.Lock()


@lru_cache(maxsize=16)
def _open_src(path: str):
    return rasterio.open(path)


@lru_cache(maxsize=16)
def _bounds_3857(path: str):
    src = _open_src(path)
    return reproject_geom(box(*src.bounds), src.crs, "EPSG:3857").bounds


def tile_bounds_3857(z, x, y):
    n = 2 ** z
    size = 2 * 20037508.342789244 / n
    minx = -20037508.342789244 + x * size
    maxy = 20037508.342789244 - y * size
    return minx, maxy - size, minx + size, maxy


_EMPTY_PNG = None


def empty_png():
    global _EMPTY_PNG
    if _EMPTY_PNG is None:
        buf = io.BytesIO()
        PILImage.new("RGBA", (256, 256), (0, 0, 0, 0)).save(buf, "PNG")
        _EMPTY_PNG = buf.getvalue()
    return _EMPTY_PNG


@lru_cache(maxsize=4096)
def render_tile(path: str, z: int, x: int, y: int) -> bytes:
    from rasterio.transform import from_bounds as tf_from_bounds
    b = tile_bounds_3857(z, x, y)
    vb = _bounds_3857(path)
    if b[2] <= vb[0] or b[0] >= vb[2] or b[3] <= vb[1] or b[1] >= vb[3]:
        return empty_png()
    with _vrt_lock:
        src = _open_src(path)
        has_alpha = rasterio.enums.ColorInterp.alpha in src.colorinterp
        with WarpedVRT(src, crs="EPSG:3857", transform=tf_from_bounds(*b, 256, 256), width=256, height=256,
                       resampling=rasterio.enums.Resampling.bilinear, add_alpha=not has_alpha) as vrt:
            bands = [1, 2, 3] if src.count >= 3 else [1, 1, 1]
            data = vrt.read(bands)
            alpha_idx = (src.colorinterp.index(rasterio.enums.ColorInterp.alpha) + 1) if has_alpha else vrt.count
            mask = np.where(vrt.read(alpha_idx) > 0, 255, 0).astype(np.uint8)  # transparent hors emprise
    if data.dtype != np.uint8:
        lo, hi = np.percentile(data[data > 0], (2, 98)) if (data > 0).any() else (0, 1)
        data = np.clip((data - lo) / max(hi - lo, 1e-6) * 255, 0, 255).astype(np.uint8)
    rgba = np.dstack([data[0], data[1], data[2], mask])
    buf = io.BytesIO()
    PILImage.fromarray(rgba, "RGBA").save(buf, "PNG")
    return buf.getvalue()


def union_wkt(wkts):
    geoms = [swkt.loads(w) for w in wkts if w]
    return unary_union(geoms) if geoms else None
