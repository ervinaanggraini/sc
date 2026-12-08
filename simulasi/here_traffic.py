"""Integrasi HERE Traffic API v7 (real-time flow) ke graf OSM Surabaya.

Fitur utama:
1. Pengambilan data traffic flow real-time dari HERE Traffic API v7
   (`locationReferencing=shape`) dengan autentikasi env var `HERE_API_KEY`.
2. Caching JSON lokal per jam dan error handling + fallback ke kecepatan default OSM.
3. Spatial mapping menggunakan `scipy.spatial.cKDTree` dengan validasi arah
   (directional matching via cosine similarity) agar jalur berlawanan tidak tertukar.
4. Pembaruan dinamis atribut kecepatan (`v`, km/jam) dan bobot waktu tempuh
   (`t`, detik) pada graf NetworkX `G` dengan perlindungan edge-case kecepatan nol /
   jalan tertutup / jamFactor ekstrem.
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError as UrllibHTTPError
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
from scipy.spatial import cKDTree

try:
    import requests
except ImportError:  # pragma: no cover - fallback ke urllib bawaan Python
    requests = None

HERE_FLOW_URL = "https://data.traffic.hereapi.com/v7/flow"
HERE_ROUTING_URL = "https://router.hereapi.com/v8/routes"

_FLEX_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
_FLEX_DECODE_TABLE = {ch: idx for idx, ch in enumerate(_FLEX_ALPHABET)}

# Bounding box jaringan jalan Surabaya (west, south, east, north) sesuai model.py
SURABAYA_BBOX: tuple[float, float, float, float] = (112.585, -7.399, 112.861, -7.166)

# Skala proyeksi lokal (derajat -> meter) konsisten dengan model.py pada lintang Surabaya (~ -7.27)
LON_TO_METERS = 110300.0
LAT_TO_METERS = 111195.0

WIB = timezone(timedelta(hours=7))

# Parameter default spatial mapping dan batas kecepatan aman
DEFAULT_DISTANCE_THRESHOLD_M = 40.0
DEFAULT_MAX_ANGLE_DEG = 45.0
DEFAULT_OSM_SAMPLE_STEP_M = 30.0
DEFAULT_HERE_SAMPLE_STEP_M = 15.0
MIN_SPEED_KMH = 3.0
CLOSED_SPEED_KMH = 1.0
MAX_SPEED_KMH = 120.0
DEFAULT_TIMEOUT_S = 20.0
DEFAULT_CACHE_TTL_S = 3600

LOGGER = logging.getLogger("here_traffic")


def load_env_file(env_path: str | Path | None = None) -> Path | None:
    """Muat variabel dari file `.env` tanpa menimpa env var yang sudah diset di shell.

    Jika `env_path` tidak diberikan, otomatis mencari di direktori modul (`simulasi/.env`),
    root proyek (`.env`), dan working directory saat ini.
    """
    candidates: list[Path] = []
    if env_path is not None:
        candidates.append(Path(env_path))
    else:
        here_dir = Path(__file__).resolve().parent
        candidates.extend([here_dir / ".env", here_dir.parent / ".env", Path.cwd() / ".env"])

    seen: set[Path] = set()
    for path in candidates:
        resolved = path.resolve()
        if resolved in seen or not resolved.is_file():
            continue
        seen.add(resolved)
        try:
            for raw_line in resolved.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                if key and key not in os.environ:
                    os.environ[key] = value
            return resolved
        except OSError:
            continue
    return None


def _emit_log(message: str, level: int = logging.INFO, logger: logging.Logger | None = None) -> None:
    """Cetak ringkasan log ke stdout (konsisten dengan model.py/per_jam.py) serta logger."""
    active_logger = logger or LOGGER
    if active_logger.hasHandlers():
        active_logger.log(level, message)
    print(message, flush=True)


def _redact_secret(text: str, secret: str | None) -> str:
    if secret:
        return text.replace(secret, "***")
    return text


def project_xy(lon: float, lat: float) -> tuple[float, float]:
    """Konversi (lon, lat) ke koordinat metrik lokal (meter) sesuai model.py."""
    return (lon * LON_TO_METERS, lat * LAT_TO_METERS)


def compute_graph_bbox(
    pos: dict[Any, tuple[float, float]],
    pad_deg: float = 0.002,
) -> tuple[float, float, float, float]:
    """Hitung bounding box (west, south, east, north) dari koordinat simpul graf."""
    if not pos:
        return SURABAYA_BBOX
    lons = [p[0] for p in pos.values()]
    lats = [p[1] for p in pos.values()]
    return (
        round(min(lons) - pad_deg, 6),
        round(min(lats) - pad_deg, 6),
        round(max(lons) + pad_deg, 6),
        round(max(lats) + pad_deg, 6),
    )


def hourly_cache_key(timestamp: datetime | None = None, slot_key: str | None = None) -> str:
    """Hasilkan kunci cache per jam (WIB), misal `2026-12-08_07`."""
    if slot_key:
        cleaned = "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in slot_key.strip())
        if cleaned:
            return cleaned
    ts = timestamp or datetime.now(WIB)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=WIB)
    else:
        ts = ts.astimezone(WIB)
    return ts.strftime("%Y-%m-%d_%H")


def _load_valid_payload(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            return data
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    return None


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".here-", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
        tmp_path.replace(path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _http_get_json(
    url: str,
    params: dict[str, str] | list[tuple[str, str]],
    timeout: float,
) -> tuple[int, dict[str, Any]]:
    """Lakukan HTTP GET JSON memakai `requests` (atau `urllib` jika tidak tersedia)."""
    if requests is not None:
        resp = requests.get(url, params=params, timeout=timeout)
        status = resp.status_code
        if status == 429:
            raise RuntimeError("HTTP 429 (API rate limit / kuota terlampaui)")
        if status in (401, 403):
            raise RuntimeError(f"HTTP {status} (autentikasi HERE_API_KEY ditolak)")
        resp.raise_for_status()
        return status, resp.json()

    full_url = f"{url}?{urlencode(params)}"
    req = Request(full_url, headers={"Accept": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            body = resp.read().decode("utf-8")
            return status, json.loads(body)
    except UrllibHTTPError as exc:
        if exc.code == 429:
            raise RuntimeError("HTTP 429 (API rate limit / kuota terlampaui)") from exc
        if exc.code in (401, 403):
            raise RuntimeError(f"HTTP {exc.code} (autentikasi HERE_API_KEY ditolak)") from exc
        raise


def fetch_here_traffic(
    bbox: tuple[float, float, float, float] = SURABAYA_BBOX,
    *,
    api_key: str | None = None,
    cache_dir: str | Path | None = None,
    slot_key: str | None = None,
    timestamp: datetime | None = None,
    traffic_file: str | Path | None = None,
    timeout: float | None = None,
    cache_ttl: int = DEFAULT_CACHE_TTL_S,
    logger: logging.Logger | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Ambil data HERE Traffic API v7 (flow) dengan caching per jam dan fallback aman.

    Urutan resolusi sumber data:
    1. `traffic_file` (atau env `HERE_TRAFFIC_FILE`) jika diberikan dan valid.
    2. Cache JSON lokal per jam di `cache_dir` (atau env `HERE_CACHE_DIR`).
    3. Request live ke HERE Traffic API v7 menggunakan env `HERE_API_KEY` (mendukung `.env`).
    4. Fallback `(None, "fallback:<alasan>")` bila terjadi kegagalan.
    """
    load_env_file()
    explicit_file = traffic_file or os.environ.get("HERE_TRAFFIC_FILE", "").strip()
    if explicit_file:
        path = Path(explicit_file)
        payload = _load_valid_payload(path)
        if payload is not None:
            return payload, "file"
        _emit_log(
            f"[HERE Traffic] File cache/snapshot tidak valid ({path}); melanjutkan ke sumber lain.",
            logging.WARNING,
            logger,
        )

    effective_cache_dir: Path | None = None
    if cache_dir is not None:
        effective_cache_dir = Path(cache_dir)
    else:
        env_cache = os.environ.get("HERE_CACHE_DIR", "").strip()
        if env_cache:
            effective_cache_dir = Path(env_cache)

    effective_slot = slot_key or os.environ.get("HERE_SLOT_KEY", "").strip() or None
    cache_path: Path | None = None
    if effective_cache_dir is not None:
        key = hourly_cache_key(timestamp=timestamp, slot_key=effective_slot)
        cache_path = effective_cache_dir / f"here_flow_{key}.json"
        if cache_path.is_file():
            age_s = time.time() - cache_path.stat().st_mtime
            if effective_slot is not None or cache_ttl <= 0 or age_s <= cache_ttl:
                cached = _load_valid_payload(cache_path)
                if cached is not None:
                    return cached, "cache"

    key_value = (api_key if api_key is not None else os.environ.get("HERE_API_KEY", "")).strip()
    if not key_value:
        _emit_log(
            "[HERE Traffic] Env var HERE_API_KEY belum diset; fallback ke kecepatan default OSM.",
            logging.WARNING,
            logger,
        )
        return None, "fallback:missing_api_key"

    west, south, east, north = bbox
    params = {
        "in": f"bbox:{west},{south},{east},{north}",
        "locationReferencing": "shape",
        "apiKey": key_value,
    }
    req_timeout = timeout if timeout is not None else float(os.environ.get("HERE_TIMEOUT", DEFAULT_TIMEOUT_S))

    try:
        _, payload = _http_get_json(HERE_FLOW_URL, params, timeout=req_timeout)
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise ValueError("Respons HERE Traffic API v7 tidak memuat daftar 'results'")
        if cache_path is not None:
            try:
                _atomic_write_json(cache_path, payload)
            except OSError as exc:
                _emit_log(
                    f"[HERE Traffic] Gagal menulis cache lokal ({cache_path}): {exc}",
                    logging.WARNING,
                    logger,
                )
        return payload, "api"
    except Exception as exc:
        reason = type(exc).__name__
        msg = _redact_secret(str(exc), key_value)
        low = msg.lower()
        if "timeout" in low or "timed out" in low or "timeout" in reason.lower() or isinstance(exc, TimeoutError):
            reason = "timeout"
        elif "429" in msg:
            reason = "rate_limit"
        elif "401" in msg or "403" in msg:
            reason = "auth_error"
        elif "http" in reason.lower() or "http " in low:
            reason = "http_error"
        elif isinstance(exc, (URLError, OSError)):
            reason = "network_error"
        _emit_log(
            f"[HERE Traffic] Gagal mengambil data API ({reason}: {msg}); fallback ke kecepatan default OSM.",
            logging.WARNING,
            logger,
        )
        return None, f"fallback:{reason}"


def parse_here_speed_kmh(
    current_flow: dict[str, Any] | None,
    *,
    min_speed_kmh: float = MIN_SPEED_KMH,
    closed_speed_kmh: float = CLOSED_SPEED_KMH,
    max_speed_kmh: float = MAX_SPEED_KMH,
) -> float | None:
    """Konversi `currentFlow.speed` (m/s) ke km/jam dengan proteksi edge-case.

    - `speed` (m/s) dikonversi menggunakan `speed * 3.6`.
    - Jalan tertutup (`traversability == 'closed'` atau `jamFactor >= 10.0`) diberi
      kecepatan minimum aman `closed_speed_kmh` (> 0) agar tidak terjadi division by zero
      namun tetap memberi penalti waktu tempuh tinggi.
    - `speed == 0` atau `jamFactor >= 9.5` dibatasi minimal `min_speed_kmh`.
    """
    if not isinstance(current_flow, dict):
        return None

    traversability = str(current_flow.get("traversability", "open") or "open").lower()
    raw_jf = current_flow.get("jamFactor")
    jam_factor: float | None = None
    if raw_jf is not None:
        try:
            jf_val = float(raw_jf)
            if math.isfinite(jf_val):
                jam_factor = jf_val
        except (TypeError, ValueError):
            jam_factor = None

    if traversability == "closed" or (jam_factor is not None and jam_factor >= 10.0):
        return float(max(0.5, closed_speed_kmh))

    raw_speed = current_flow.get("speed")
    if raw_speed is None:
        raw_speed = current_flow.get("speedUncapped")

    if raw_speed is None:
        return None

    try:
        speed_ms = float(raw_speed)
    except (TypeError, ValueError):
        return None

    if not math.isfinite(speed_ms) or speed_ms < 0.0:
        return None

    speed_kmh = speed_ms * 3.6
    if speed_kmh <= 0.0:
        return float(min_speed_kmh)

    if jam_factor is not None and jam_factor >= 9.5:
        speed_kmh = min(speed_kmh, max(min_speed_kmh, 5.0))

    return float(max(min_speed_kmh, min(max_speed_kmh, speed_kmh)))


def _extract_point_lon_lat(pt: dict[str, Any]) -> tuple[float, float] | None:
    if not isinstance(pt, dict):
        return None
    lat = pt.get("lat")
    lon = pt.get("lng", pt.get("lon"))
    if lat is None or lon is None:
        return None
    try:
        lon_f = float(lon)
        lat_f = float(lat)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lon_f) and math.isfinite(lat_f)):
        return None
    return (lon_f, lat_f)


def extract_here_segments(
    payload: dict[str, Any],
    *,
    min_speed_kmh: float = MIN_SPEED_KMH,
    closed_speed_kmh: float = CLOSED_SPEED_KMH,
    max_speed_kmh: float = MAX_SPEED_KMH,
) -> tuple[list[dict[str, Any]], int]:
    """Ekstrak daftar segmen berarah dari payload HERE Traffic API v7.

    Mengembalikan `(segments, total_results)` di mana tiap item `segments` berisi:
    `points` (list `(lon, lat)`), `speed_kmh`, `jam_factor`, `traversability`.
    """
    results = payload.get("results", []) if isinstance(payload, dict) else []
    segments: list[dict[str, Any]] = []

    for item in results:
        if not isinstance(item, dict):
            continue
        flow = item.get("currentFlow")
        base_speed = parse_here_speed_kmh(
            flow,
            min_speed_kmh=min_speed_kmh,
            closed_speed_kmh=closed_speed_kmh,
            max_speed_kmh=max_speed_kmh,
        )
        loc = item.get("location") or {}
        shape = loc.get("shape") or {}
        links = shape.get("links") or []
        if not isinstance(links, list) or not links:
            continue

        # Jika subSegments tersedia, bangun peta kecepatan per jarak kumulatif sepanjang links.
        sub_segments = flow.get("subSegments") if isinstance(flow, dict) else None
        sub_bounds: list[tuple[float, float, float]] = []
        if isinstance(sub_segments, list) and sub_segments:
            cursor = 0.0
            for sub in sub_segments:
                if not isinstance(sub, dict):
                    continue
                sub_len = float(sub.get("length") or 0.0)
                sub_speed = parse_here_speed_kmh(
                    sub,
                    min_speed_kmh=min_speed_kmh,
                    closed_speed_kmh=closed_speed_kmh,
                    max_speed_kmh=max_speed_kmh,
                )
                if sub_speed is None:
                    sub_speed = base_speed
                if sub_len > 0.0 and sub_speed is not None:
                    sub_bounds.append((cursor, cursor + sub_len, sub_speed))
                cursor += max(0.0, sub_len)

        cum_dist = 0.0
        for link in links:
            if not isinstance(link, dict):
                continue
            raw_pts = link.get("points") or []
            pts: list[tuple[float, float]] = []
            for p in raw_pts:
                parsed = _extract_point_lon_lat(p)
                if parsed is not None:
                    pts.append(parsed)
            if len(pts) < 2:
                continue

            link_len = float(link.get("length") or 0.0)
            if link_len <= 0.0:
                link_len = sum(
                    math.hypot(
                        (b[0] - a[0]) * LON_TO_METERS,
                        (b[1] - a[1]) * LAT_TO_METERS,
                    )
                    for a, b in zip(pts, pts[1:])
                )

            seg_speed = base_speed
            if sub_bounds:
                mid_pos = cum_dist + 0.5 * link_len
                for start_d, end_d, s_val in sub_bounds:
                    if start_d <= mid_pos <= end_d:
                        seg_speed = s_val
                        break
            cum_dist += link_len

            if seg_speed is None:
                continue

            segments.append(
                {
                    "points": pts,
                    "speed_kmh": seg_speed,
                    "jam_factor": flow.get("jamFactor") if isinstance(flow, dict) else None,
                    "traversability": flow.get("traversability", "open") if isinstance(flow, dict) else "open",
                }
            )

    return segments, len(results)


def build_osm_edge_kdtree(
    G: Any,
    pos: dict[Any, tuple[float, float]],
    *,
    sample_step_m: float = DEFAULT_OSM_SAMPLE_STEP_M,
) -> tuple[cKDTree | None, np.ndarray, list[tuple[Any, Any]]]:
    """Bangun `scipy.spatial.cKDTree` dari titik midpoint/geometri setiap edge berarah di graf OSM.

    Setiap sub-segmen geometri pada `G[u][v]['path']` diproyeksikan ke meter lokal
    `(lon * 110300, lat * 111195)` dan disimpan bersama vektor arah satuan `(ux, uy)`
    untuk validasi arah (directional matching).
    """
    sample_coords: list[tuple[float, float]] = []
    sample_dirs: list[tuple[float, float]] = []
    sample_edges: list[tuple[Any, Any]] = []

    for u, v, attr in G.edges(data=True):
        path = attr.get("path") or [u, v]
        pts = [pos[n] for n in path if n in pos]
        if len(pts) < 2:
            if u in pos and v in pos:
                pts = [pos[u], pos[v]]
            else:
                continue

        for p0, p1 in zip(pts, pts[1:]):
            x0, y0 = project_xy(p0[0], p0[1])
            x1, y1 = project_xy(p1[0], p1[1])
            dx = x1 - x0
            dy = y1 - y0
            seg_len = math.hypot(dx, dy)
            if seg_len < 1e-3:
                continue
            ux = dx / seg_len
            uy = dy / seg_len

            n_sub = max(1, int(math.ceil(seg_len / sample_step_m))) if sample_step_m > 0 else 1
            for i in range(n_sub):
                frac = (i + 0.5) / n_sub
                sample_coords.append((x0 + dx * frac, y0 + dy * frac))
                sample_dirs.append((ux, uy))
                sample_edges.append((u, v))

    if not sample_coords:
        return None, np.empty((0, 2), dtype=float), []

    coords_arr = np.asarray(sample_coords, dtype=float)
    dirs_arr = np.asarray(sample_dirs, dtype=float)
    tree = cKDTree(coords_arr)
    return tree, dirs_arr, sample_edges


def decode_flexpolyline(encoded: str) -> list[tuple[float, float]]:
    """Dekode HERE Flexible Polyline menjadi daftar koordinat `(lon, lat)`."""
    if not encoded:
        return []

    n = len(encoded)
    idx = 0

    def next_unsigned() -> int:
        nonlocal idx
        result = 0
        shift = 0
        while idx < n:
            ch = encoded[idx]
            idx += 1
            val = _FLEX_DECODE_TABLE.get(ch)
            if val is None:
                raise ValueError(f"Karakter Flexible Polyline tidak valid: {ch!r}")
            result |= (val & 0x1F) << shift
            if (val & 0x20) == 0:
                return result
            shift += 5
        raise ValueError("Flexible Polyline terpotong")

    def next_signed() -> int:
        val = next_unsigned()
        return -(val >> 1) - 1 if (val & 1) else (val >> 1)

    version = next_unsigned()
    if version != 1:
        raise ValueError(f"Versi Flexible Polyline tidak didukung: {version}")

    header = next_unsigned()
    precision = header & 15
    third_dim = (header >> 4) & 7
    factor = float(10 ** precision)

    lat = 0
    lng = 0
    coords: list[tuple[float, float]] = []
    while idx < n:
        lat += next_signed()
        lng += next_signed()
        if third_dim:
            _ = next_signed()
        coords.append((lng / factor, lat / factor))
    return coords


def resolve_departure_time(
    slot_wib: str | datetime,
    *,
    now: datetime | None = None,
    live_window_minutes: int = 45,
) -> tuple[str, bool]:
    """Konversi slot WIB (`06:30`, `2026-12-08T07:30:00+07:00`, dll.) menjadi `departureTime` valid.

    Mengembalikan `(departure_iso, is_live_window)`:
    - `is_live_window`: True bila jam slot dekat dengan waktu WIB saat ini (±45 menit).
    - Jika tanggal/jam slot sudah lewat dibanding `now`, tanggal digeser ke hari ini/besok
      dengan jam:menit WIB yang persis sama agar HERE Routing v8 mengembalikan pola kemacetan
      untuk jam tersebut.
    """
    current = now or datetime.now(WIB)
    if current.tzinfo is None:
        current = current.replace(tzinfo=WIB)
    else:
        current = current.astimezone(WIB)

    if isinstance(slot_wib, datetime):
        slot_dt = slot_wib.astimezone(WIB) if slot_wib.tzinfo else slot_wib.replace(tzinfo=WIB)
    else:
        text = str(slot_wib).strip()
        if len(text) == 5 and ":" in text:
            hh, mm = map(int, text.split(":"))
            slot_dt = current.replace(hour=hh, minute=mm, second=0, microsecond=0)
        else:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            slot_dt = parsed.astimezone(WIB) if parsed.tzinfo else parsed.replace(tzinfo=WIB)

    # Cek kedekatan waktu-harian terhadap waktu sekarang
    now_mins = current.hour * 60 + current.minute
    slot_mins = slot_dt.hour * 60 + slot_dt.minute
    diff_mins = abs(now_mins - slot_mins)
    diff_mins = min(diff_mins, 1440 - diff_mins)
    is_live_window = diff_mins <= live_window_minutes

    # HERE Routing v8 mensyaratkan departureTime >= sekarang (atau tanggal hari ini/mendatang)
    candidate = current.replace(hour=slot_dt.hour, minute=slot_dt.minute, second=0, microsecond=0)
    if candidate < current - timedelta(minutes=5):
        candidate += timedelta(days=1)

    return candidate.isoformat(timespec="seconds"), is_live_window


def fetch_here_routing_traffic(
    stops_list: list[dict[str, Any]],
    departure_time: str,
    *,
    route_code: str = "route",
    api_key: str | None = None,
    cache_dir: str | Path | None = None,
    slot_key: str | None = None,
    timeout: float | None = None,
    force_refresh: bool = False,
    logger: logging.Logger | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Ambil kecepatan per segmen untuk jam tertentu via HERE Routing API v8 (`departureTime`).

    Hasil dikonversi ke struktur kompatibel HERE Traffic v7 (`results[].location.shape.links` +
    `currentFlow.speed`) sehingga langsung bisa dipetakan dengan `cKDTree` + directional matching.
    """
    load_env_file()
    if len(stops_list) < 2:
        return None, "fallback:insufficient_stops"

    effective_cache_dir: Path | None = None
    if cache_dir is not None:
        effective_cache_dir = Path(cache_dir)
    else:
        env_cache = os.environ.get("HERE_CACHE_DIR", "").strip()
        if env_cache:
            effective_cache_dir = Path(env_cache)

    cache_path: Path | None = None
    if effective_cache_dir is not None and slot_key:
        safe_key = hourly_cache_key(slot_key=f"routing_{route_code}_{slot_key}")
        cache_path = effective_cache_dir / f"here_{safe_key}.json"
        if not force_refresh and cache_path.is_file():
            cached = _load_valid_payload(cache_path)
            if cached is not None:
                return cached, "routing_v8_cache"

    key_value = (api_key if api_key is not None else os.environ.get("HERE_API_KEY", "")).strip()
    if not key_value:
        _emit_log(
            "[HERE Traffic] Env var HERE_API_KEY belum diset; fallback ke kecepatan default OSM.",
            logging.WARNING,
            logger,
        )
        return None, "fallback:missing_api_key"

    req_timeout = timeout if timeout is not None else float(os.environ.get("HERE_TIMEOUT", DEFAULT_TIMEOUT_S))

    # Pecah jika jumlah halte sangat banyak agar URL tetap ringkas (tiap batch maks 30 titik)
    max_pts = 30
    batches: list[list[dict[str, Any]]] = []
    start = 0
    while start < len(stops_list) - 1:
        end = min(len(stops_list), start + max_pts)
        batches.append(stops_list[start:end])
        if end >= len(stops_list):
            break
        start = end - 1

    results: list[dict[str, Any]] = []
    total_duration = 0.0
    total_base_duration = 0.0
    total_length = 0.0

    try:
        for batch in batches:
            params: list[tuple[str, str]] = [
                ("transportMode", "car"),
                ("origin", f"{batch[0]['lat']},{batch[0]['lon']}"),
                ("destination", f"{batch[-1]['lat']},{batch[-1]['lon']}"),
                ("departureTime", departure_time),
                ("return", "polyline,summary"),
                ("spans", "dynamicSpeedInfo,duration,length"),
                ("apiKey", key_value),
            ]
            for st in batch[1:-1]:
                params.append(("via", f"{st['lat']},{st['lon']}!passThrough=true"))

            _, raw = _http_get_json(HERE_ROUTING_URL, params, timeout=req_timeout)
            routes = raw.get("routes") or []
            if not routes:
                continue

            for sec in routes[0].get("sections") or []:
                summary = sec.get("summary") or {}
                total_duration += float(summary.get("duration") or 0.0)
                total_base_duration += float(summary.get("baseDuration") or 0.0)
                total_length += float(summary.get("length") or 0.0)

                poly_str = sec.get("polyline")
                if not poly_str:
                    continue
                coords = decode_flexpolyline(poly_str)
                if len(coords) < 2:
                    continue

                spans = sec.get("spans") or []
                for idx_s, sp in enumerate(spans):
                    off = int(sp.get("offset", 0))
                    next_off = int(spans[idx_s + 1].get("offset", len(coords) - 1)) if idx_s + 1 < len(spans) else len(coords) - 1
                    seg_coords = coords[off : next_off + 1]
                    if len(seg_coords) < 2:
                        continue

                    dsi = sp.get("dynamicSpeedInfo") or {}
                    sp_len = float(sp.get("length") or 0.0)
                    sp_dur = float(sp.get("duration") or 0.0)
                    traffic_speed = dsi.get("trafficSpeed")
                    base_speed = dsi.get("baseSpeed")

                    # Utamakan trafficSpeed (m/s), atau hitung dari length/duration span
                    if traffic_speed is not None:
                        speed_ms = float(traffic_speed)
                    elif sp_len > 0.0 and sp_dur > 0.0:
                        speed_ms = sp_len / sp_dur
                    else:
                        continue

                    # Estimasi jamFactor (0..10) dari rasio trafficSpeed terhadap baseSpeed
                    jam_factor = 0.0
                    if base_speed and float(base_speed) > 0.0:
                        ratio = max(0.0, min(1.0, speed_ms / float(base_speed)))
                        jam_factor = round((1.0 - ratio) * 10.0, 2)

                    results.append(
                        {
                            "location": {
                                "length": sp_len,
                                "shape": {
                                    "links": [
                                        {
                                            "length": sp_len,
                                            "points": [{"lat": p[1], "lng": p[0]} for p in seg_coords],
                                        }
                                    ]
                                },
                            },
                            "currentFlow": {
                                "speed": speed_ms,
                                "freeFlow": float(base_speed) if base_speed else speed_ms,
                                "jamFactor": jam_factor,
                                "traversability": "open",
                            },
                        }
                    )

        if not results:
            raise ValueError("HERE Routing v8 tidak mengembalikan segmen polyline")

        payload = {
            "sourceUpdated": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "departureTime": departure_time,
            "summary": {
                "duration": total_duration,
                "baseDuration": total_base_duration,
                "length": total_length,
            },
            "results": results,
        }
        if cache_path is not None:
            try:
                _atomic_write_json(cache_path, payload)
            except OSError as exc:
                _emit_log(f"[HERE Traffic] Gagal menulis cache routing ({cache_path}): {exc}", logging.WARNING, logger)
        return payload, "routing_v8"
    except Exception as exc:
        reason = type(exc).__name__
        msg = _redact_secret(str(exc), key_value)
        low = msg.lower()
        if "timeout" in low or "timed out" in low or "timeout" in reason.lower() or isinstance(exc, TimeoutError):
            reason = "timeout"
        elif "429" in msg:
            reason = "rate_limit"
        elif "401" in msg or "403" in msg:
            reason = "auth_error"
        elif "http" in reason.lower() or "http " in low:
            reason = "http_error"
        elif isinstance(exc, (URLError, OSError)):
            reason = "network_error"
        _emit_log(
            f"[HERE Traffic] Gagal mengambil Routing v8 ({reason}: {msg}); fallback ke kecepatan default OSM.",
            logging.WARNING,
            logger,
        )
        return None, f"fallback:{reason}"


def fetch_here_traffic_for_slot(
    slot_wib: str | datetime,
    stops_list: list[dict[str, Any]],
    *,
    route_code: str = "R1",
    bbox: tuple[float, float, float, float] = SURABAYA_BBOX,
    api_key: str | None = None,
    cache_dir: str | Path | None = None,
    force_refresh: bool = False,
    now: datetime | None = None,
    logger: logging.Logger | None = None,
) -> tuple[dict[str, Any] | None, str, dict[str, Any]]:
    """Ambil data kemacetan HERE secara on-demand untuk slot jam yang dipilih di web.

    - Jika jam slot dekat dengan waktu WIB sekarang (±45 menit): gunakan **HERE Traffic API v7**
      (`/v7/flow`) real-time mencakup seluruh kota Surabaya.
    - Untuk slot jam lainnya (`05:30`–`22:00`): gunakan **HERE Routing API v8** dengan
      `departureTime` jam tersebut agar setiap jam punya profil kemacetan spesifiknya sendiri.
    """
    departure_iso, is_live = resolve_departure_time(slot_wib, now=now)
    hhmm = departure_iso[11:16].replace(":", "")
    slot_tag = f"{departure_iso[:10]}_{hhmm}"

    if is_live:
        payload, source = fetch_here_traffic(
            bbox=bbox,
            api_key=api_key,
            cache_dir=None if force_refresh else cache_dir,
            slot_key=departure_iso[:13].replace("T", "_"),
            logger=logger,
        )
        if payload is not None:
            return payload, f"live_{source}", {"mode": "live_flow_v7", "departure_time": departure_iso}

    payload, source = fetch_here_routing_traffic(
        stops_list,
        departure_iso,
        route_code=route_code,
        api_key=api_key,
        cache_dir=cache_dir,
        slot_key=slot_tag,
        force_refresh=force_refresh,
        logger=logger,
    )
    return payload, source, {"mode": "hourly_routing_v8", "departure_time": departure_iso}


def map_here_to_osm_edges(
    G: Any,
    pos: dict[Any, tuple[float, float]],
    payload: dict[str, Any],
    *,
    distance_threshold_m: float = DEFAULT_DISTANCE_THRESHOLD_M,
    max_angle_deg: float = DEFAULT_MAX_ANGLE_DEG,
    osm_sample_step_m: float = DEFAULT_OSM_SAMPLE_STEP_M,
    here_sample_step_m: float = DEFAULT_HERE_SAMPLE_STEP_M,
    min_speed_kmh: float = MIN_SPEED_KMH,
    closed_speed_kmh: float = CLOSED_SPEED_KMH,
    max_speed_kmh: float = MAX_SPEED_KMH,
    precomputed_index: tuple[cKDTree | None, np.ndarray, list[tuple[Any, Any]]] | None = None,
) -> tuple[dict[tuple[Any, Any], float], dict[str, Any]]:
    """Petakan segmen HERE Traffic v7 ke edge graf OSM menggunakan cKDTree + directional matching.

    Mengembalikan `(edge_speeds_kmh, details)`:
    - `edge_speeds_kmh`: mapping `{(u, v): speed_kmh}` untuk edge OSM yang terpetakan.
    - `details`: statistik proses pemetaan (jumlah hasil HERE, links, dsb.).
    """
    segments, total_results = extract_here_segments(
        payload,
        min_speed_kmh=min_speed_kmh,
        closed_speed_kmh=closed_speed_kmh,
        max_speed_kmh=max_speed_kmh,
    )
    if not segments:
        return {}, {
            "here_results": total_results,
            "here_links": 0,
            "matched_samples": 0,
            "rejected_direction": 0,
        }

    if precomputed_index is not None:
        tree, dirs_arr, edge_refs = precomputed_index
    else:
        tree, dirs_arr, edge_refs = build_osm_edge_kdtree(G, pos, sample_step_m=osm_sample_step_m)
    if tree is None:
        return {}, {
            "here_results": total_results,
            "here_links": len(segments),
            "matched_samples": 0,
            "rejected_direction": 0,
        }

    cos_threshold = math.cos(math.radians(max_angle_deg))
    tree_data = tree.data

    # Akumulasi rata-rata harmonik berbobot panjang untuk setiap edge OSM
    weight_sum: dict[tuple[Any, Any], float] = defaultdict(float)
    inv_speed_sum: dict[tuple[Any, Any], float] = defaultdict(float)
    matched_samples = 0
    rejected_direction = 0

    for seg in segments:
        pts = seg["points"]
        seg_speed = seg["speed_kmh"]

        for q0, q1 in zip(pts, pts[1:]):
            qx0, qy0 = project_xy(q0[0], q0[1])
            qx1, qy1 = project_xy(q1[0], q1[1])
            hdx = qx1 - qx0
            hdy = qy1 - qy0
            hlen = math.hypot(hdx, hdy)
            if hlen < 1e-3:
                continue
            hux = hdx / hlen
            huy = hdy / hlen

            n_sub = max(1, int(math.ceil(hlen / here_sample_step_m))) if here_sample_step_m > 0 else 1
            step_weight = hlen / n_sub

            for i in range(n_sub):
                frac = (i + 0.5) / n_sub
                mx = qx0 + hdx * frac
                my = qy0 + hdy * frac

                cand_list = tree.query_ball_point((mx, my), r=distance_threshold_m)
                if not cand_list:
                    continue

                cand_idx = np.asarray(cand_list, dtype=int)
                cos_sims = dirs_arr[cand_idx, 0] * hux + dirs_arr[cand_idx, 1] * huy
                aligned_mask = cos_sims >= cos_threshold
                if not np.any(aligned_mask):
                    rejected_direction += 1
                    continue

                valid_idx = cand_idx[aligned_mask]
                diffs = tree_data[valid_idx] - np.array([mx, my])
                dists_sq = diffs[:, 0] ** 2 + diffs[:, 1] ** 2
                best_pos = int(np.argmin(dists_sq))
                best_dist = math.sqrt(float(dists_sq[best_pos]))

                # Ambil edge terdekat searah (serta edge searah yang berimpit di sambungan <= +2m)
                chosen_edges: set[tuple[Any, Any]] = set()
                tie_sq = (best_dist + 2.0) ** 2
                for local_i, d_sq in enumerate(dists_sq):
                    if d_sq <= tie_sq:
                        chosen_edges.add(edge_refs[int(valid_idx[local_i])])

                for edge in chosen_edges:
                    weight_sum[edge] += step_weight
                    inv_speed_sum[edge] += step_weight / seg_speed
                matched_samples += 1

    edge_speeds: dict[tuple[Any, Any], float] = {}
    for edge, total_w in weight_sum.items():
        inv_s = inv_speed_sum[edge]
        if total_w > 0.0 and inv_s > 0.0:
            v_eff = total_w / inv_s
            edge_speeds[edge] = float(max(closed_speed_kmh, min(max_speed_kmh, v_eff)))

    return edge_speeds, {
        "here_results": total_results,
        "here_links": len(segments),
        "matched_samples": matched_samples,
        "rejected_direction": rejected_direction,
    }


def apply_here_traffic(
    G: Any,
    pos: dict[Any, tuple[float, float]],
    payload: dict[str, Any] | None = None,
    *,
    bbox: tuple[float, float, float, float] | None = None,
    api_key: str | None = None,
    cache_dir: str | Path | None = None,
    slot_key: str | None = None,
    timestamp: datetime | None = None,
    traffic_file: str | Path | None = None,
    skip_fetch: bool = False,
    distance_threshold_m: float = DEFAULT_DISTANCE_THRESHOLD_M,
    max_angle_deg: float = DEFAULT_MAX_ANGLE_DEG,
    min_speed_kmh: float = MIN_SPEED_KMH,
    closed_speed_kmh: float = CLOSED_SPEED_KMH,
    max_speed_kmh: float = MAX_SPEED_KMH,
    precomputed_index: tuple[cKDTree | None, np.ndarray, list[tuple[Any, Any]]] | None = None,
    source_label: str | None = None,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    """Perbarui kecepatan (`v`) dan bobot waktu tempuh (`t`) graf OSM memakai data HERE Traffic v7.

    - Edge yang terpetakan diperbarui atribut `v` (km/jam) dan `t = 3.6 * l / v` (detik).
    - Edge yang tidak tercakup HERE mempertahankan nilai kecepatan/bobot default yang sudah ada.
    - Jika pengambilan data gagal atau tidak tersedia, simulasi tetap berjalan memakai default OSM.
    """
    total_edges = G.number_of_edges()

    # Pastikan semua edge menyimpan kecepatan default dan bobot waktu tempuh awal.
    for _, _, attr in G.edges(data=True):
        if "v_default" not in attr:
            attr["v_default"] = float(attr["v"])
        v_safe = max(closed_speed_kmh, float(attr["v"]))
        attr["v"] = v_safe
        attr["t"] = 3.6 * float(attr["l"]) / v_safe
        attr["here_mapped"] = False

    source = source_label or "payload"
    if payload is None:
        if skip_fetch or os.environ.get("HERE_SKIP_FETCH", "").strip() in ("1", "true", "yes"):
            source = "fallback:skipped"
        else:
            effective_bbox = bbox or compute_graph_bbox(pos)
            payload, source = fetch_here_traffic(
                bbox=effective_bbox,
                api_key=api_key,
                cache_dir=cache_dir,
                slot_key=slot_key,
                timestamp=timestamp,
                traffic_file=traffic_file,
                logger=logger,
            )

    if payload is None:
        stats = {
            "active": False,
            "source": source,
            "source_updated": None,
            "here_results": 0,
            "here_links": 0,
            "total_edges": total_edges,
            "updated_edges": 0,
            "updated_pct": 0.0,
            "avg_speed_kmh": None,
            "min_speed_kmh": None,
            "max_speed_kmh": None,
        }
        _emit_log(
            f"[HERE Traffic] mode={source} | segmen_here=0 | "
            f"edge_osm_updated=0/{total_edges} (0.00%) | menggunakan kecepatan default OSM",
            logging.INFO,
            logger,
        )
        return stats

    edge_speeds, details = map_here_to_osm_edges(
        G,
        pos,
        payload,
        distance_threshold_m=distance_threshold_m,
        max_angle_deg=max_angle_deg,
        min_speed_kmh=min_speed_kmh,
        closed_speed_kmh=closed_speed_kmh,
        max_speed_kmh=max_speed_kmh,
        precomputed_index=precomputed_index,
    )

    updated_speeds: list[float] = []
    for (u, v), speed_kmh in edge_speeds.items():
        if not G.has_edge(u, v):
            continue
        attr = G[u][v]
        attr["v"] = speed_kmh
        attr["t"] = 3.6 * float(attr["l"]) / speed_kmh
        attr["here_mapped"] = True
        updated_speeds.append(speed_kmh)

    updated_count = len(updated_speeds)
    updated_pct = (100.0 * updated_count / total_edges) if total_edges > 0 else 0.0
    avg_speed = (sum(updated_speeds) / updated_count) if updated_count > 0 else None
    min_mapped = min(updated_speeds) if updated_count > 0 else None
    max_mapped = max(updated_speeds) if updated_count > 0 else None

    stats = {
        "active": updated_count > 0,
        "source": source,
        "source_updated": payload.get("sourceUpdated") if isinstance(payload, dict) else None,
        "here_results": details["here_results"],
        "here_links": details["here_links"],
        "matched_samples": details["matched_samples"],
        "rejected_direction": details["rejected_direction"],
        "total_edges": total_edges,
        "updated_edges": updated_count,
        "updated_pct": round(updated_pct, 2),
        "avg_speed_kmh": round(avg_speed, 2) if avg_speed is not None else None,
        "min_speed_kmh": round(min_mapped, 2) if min_mapped is not None else None,
        "max_speed_kmh": round(max_mapped, 2) if max_mapped is not None else None,
    }

    avg_str = f"{stats['avg_speed_kmh']:.2f} km/jam" if stats["avg_speed_kmh"] is not None else "N/A"
    _emit_log(
        f"[HERE Traffic] source={source} | segmen_here={stats['here_results']} "
        f"(links={stats['here_links']}) | edge_osm_updated={updated_count}/{total_edges} "
        f"({updated_pct:.2f}%) | rata_rata_kecepatan={avg_str}",
        logging.INFO,
        logger,
    )
    return stats
