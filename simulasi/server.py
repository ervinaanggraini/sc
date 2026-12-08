"""Server web lokal on-demand untuk Peta Rute Adaptif Surabaya + HERE Traffic.

Saat pengguna memilih jam pada dropdown "Jam jaringan OSM (WIB)" di browser,
server ini langsung mengambil data kemacetan dari HERE (API key dibaca aman dari
`.env` di sisi server), memetakannya ke graf OSM dengan `cKDTree` + directional
matching, menghitung ulang rute (GA, GA Hybrid, Greedy, Greedy Hybrid), lalu
mengirimkan jaringan hasil pembaruan ke frontend tanpa mengubah kontrak UI.

Jalankan:
    python3 simulasi/server.py
Lalu buka:
    http://localhost:8000
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import random
import re
import threading
import time
from collections import defaultdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import networkx as nx
import numpy as np
from scipy.spatial import cKDTree

from access import extra_ways
from here_traffic import (
    CLOSED_SPEED_KMH,
    SURABAYA_BBOX,
    apply_here_traffic,
    build_osm_edge_kdtree,
    fetch_here_traffic_for_slot,
    hourly_cache_key,
    load_env_file,
)

SIM_DIR = Path(__file__).resolve().parent

BASE_SPEEDS = {
    "motorway": 60,
    "trunk": 45,
    "primary": 40,
    "secondary": 35,
    "tertiary": 30,
    "service": 15,
    "unclassified": 20,
    "residential": 15,
    "busway": 25,
}
SCENARIOS = ["Dasar", "Perlambatan arteri", "Gangguan lokal", "Survei Dishub parsial"]
METHODS = ["GA", "GA Hybrid", "Greedy", "Greedy Hybrid"]
DISHUB_SURVEY = {
    "manyar": 43.37,
    "nginden": 43.19,
    "banyu urip": 43.2725,
    "jemursari": 43.795,
    "panjang jiwo": 43.4825,
}


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot((a[0] - b[0]) * 110300.0, (a[1] - b[1]) * 111195.0)


def _edges(p: list[Any]):
    return zip(p, p[1:])


def _splice(parts: list[list[Any]]) -> list[Any]:
    return list(itertools.chain.from_iterable(p[:-1] for p in parts)) + parts[-1][-1:]


def _erase_loops(path: list[Any]) -> list[Any]:
    out: list[Any] = []
    seen: dict[Any, int] = {}
    for u in path:
        if u in seen:
            while out[-1] != u:
                del seen[out.pop()]
        else:
            seen[u] = len(out)
            out.append(u)
    return out


def _window(path: list[Any], frac: float, rng: random.Random) -> tuple[int, int]:
    span = max(1, min(len(path) - 1, math.ceil((len(path) - 1) * frac)))
    i = rng.randrange(len(path) - span)
    return i, i + span


class TrafficSimEngine:
    """Engine simulasi OSM in-memory dengan cKDTree siap pakai untuk query on-demand."""

    def __init__(self, sim_dir: Path = SIM_DIR, cache_dir: Path | None = None) -> None:
        self.sim_dir = sim_dir
        default_cache = Path(os.environ.get("HERE_CACHE_DIR", str(sim_dir / "cache_here")))
        self.cache_dir = cache_dir or default_cache
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            self.cache_dir = Path("/tmp/cache_here")
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.web_cache_dir = self.cache_dir / "web_slots"
        self.lock = threading.Lock()
        self.mem_cache: dict[tuple[str, str], dict[str, Any]] = {}

        load_env_file()
        self._load_graph()
        self._load_initial_web_payload()

    def _load_graph(self) -> None:
        t0 = time.perf_counter()
        self.stops: dict[str, list[dict[str, Any]]] = json.loads((self.sim_dir / "stops.json").read_text(encoding="utf-8"))
        osm = json.loads((self.sim_dir / "osm2.json").read_text(encoding="utf-8"))
        self.osm_base = osm["osm3s"]["timestamp_osm_base"]

        pos: dict[Any, tuple[float, float]] = {}
        raw = nx.DiGraph()
        aux = extra_ways(self.sim_dir)

        for way in osm["elements"] + aux:
            t = way["tags"]
            cls = t["highway"].split("_")[0]
            if cls not in BASE_SPEEDS:
                continue
            access = next((t[k] for k in ["bus", "psv", "motor_vehicle", "vehicle", "access"] if k in t), "yes")
            if access in ["no", "private", "agricultural", "forestry"]:
                continue
            ids = way["nodes"]
            coords = [(p["lon"], p["lat"]) for p in way["geometry"]]
            one = t.get("oneway:bus", t.get("oneway", "yes" if t.get("junction") == "roundabout" or t["highway"] == "motorway" else "no"))
            if one == "-1":
                coords.reverse()
                ids = list(reversed(ids))
                one = "yes"
            speed = BASE_SPEEDS[cls] if "_link" not in t["highway"] else 25
            limit = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:km/h|kph)?", t.get("maxspeed", ""))
            if limit and float(limit[1]) > 0:
                speed = min(speed, float(limit[1]))
            name = t.get("name", "")
            way_id = way["id"]
            for u, v, a, b in zip(ids, ids[1:], coords, coords[1:]):
                if not all(112.585 <= p[0] <= 112.861 and -7.399 <= p[1] <= -7.166 for p in (a, b)):
                    continue
                length = _dist(a, b)
                if length < 0.01:
                    continue
                pos[u] = a
                pos[v] = b
                for src, dst in ([(u, v)] if one in ["1", "true", "yes"] else [(u, v), (v, u)]):
                    if raw.has_edge(src, dst) and raw[src][dst]["l"] <= length:
                        continue
                    raw.add_edge(
                        src,
                        dst,
                        l=length,
                        v=float(speed),
                        cls=cls,
                        name=name,
                        wid=way_id,
                        limit=float(limit[1]) if limit and float(limit[1]) > 0 else 200.0,
                    )

        raw = raw.subgraph(max(nx.strongly_connected_components(raw), key=len)).copy()
        ids = list(raw)
        stop_tree = cKDTree([(pos[i][0] * 110300.0, pos[i][1] * 111195.0) for i in ids])
        anchors: set[Any] = set()
        for st in self.stops.values():
            for s in st:
                d, idx = stop_tree.query([s["lon"] * 110300.0, s["lat"] * 111195.0])
                s["u"] = ids[idx]
                s["snap"] = round(float(d), 1)
                anchors.add(s["u"])

        for st in self.stops.values():
            for a, b in zip(st, st[1:]):
                if a["u"] == b["u"] and _dist((a["lon"], a["lat"]), (b["lon"], b["lat"])) > 10:
                    target = max((a, b), key=lambda s: s["snap"])
                    old = target["u"]
                    ds, ix_arr = stop_tree.query([target["lon"] * 110300.0, target["lat"] * 111195.0], k=8)
                    for dd, idx in zip(ds, ix_arr):
                        if ids[idx] != old and dd <= 100:
                            target.update(u=ids[idx], snap=round(float(dd), 1))
                            anchors.add(ids[idx])
                            break

        neighbors = {u: set(raw.successors(u)) | set(raw.predecessors(u)) for u in raw}
        for u, nei in neighbors.items():
            if len(nei) != 2 or len({a["wid"] for _, _, a in itertools.chain(raw.in_edges(u, data=True), raw.out_edges(u, data=True))}) != 1:
                anchors.add(u)

        G = nx.DiGraph()
        for u in anchors:
            for v in raw.successors(u):
                path = [u, v]
                p = u
                while v not in anchors:
                    nxt = [n for n in raw.successors(v) if n != p]
                    if len(nxt) != 1:
                        break
                    p, v = v, nxt[0]
                    path.append(v)
                if v not in anchors or v == u:
                    continue
                a = raw[path[0]][path[1]]
                length = sum(raw[x][y]["l"] for x, y in zip(path, path[1:]))
                if not G.has_edge(u, v) or length < G[u][v]["l"]:
                    G.add_edge(
                        u,
                        v,
                        l=length,
                        path=path,
                        v=float(a["v"]),
                        v_default=float(a["v"]),
                        cls=a["cls"],
                        name=a["name"],
                        wid=a["wid"],
                        limit=a["limit"],
                    )

        self.pos = pos
        self.G = G
        self.edgelist = list(G.edges())
        self.edge_ix = {e: i for i, e in enumerate(self.edgelist)}
        self.geometry_nodes = sorted({u for _, _, a in G.edges(data=True) for u in a["path"]})
        self.node_ix = {u: i for i, u in enumerate(self.geometry_nodes)}
        self.nodes_payload = [[round(pos[u][0], 7), round(pos[u][1], 7)] for u in self.geometry_nodes]
        self.edge_paths_packed = [[self.node_ix[x] for x in G[u][v]["path"]] for u, v in self.edgelist]
        self.kdtree_index = build_osm_edge_kdtree(G, pos)

        # Precompute wid insiden (ruas terpanjang per koridor) persis seperti model.py
        self.route_meta: dict[str, dict[str, Any]] = {}
        for code, st in self.stops.items():
            chunks = [[a["u"], b["u"]] for a, b in zip(st, st[1:])]
            totals: dict[int, float] = defaultdict(float)
            for ch in chunks:
                for u, v in _edges(ch):
                    sp = nx.shortest_path(G, u, v, weight="l")
                    for a, b in _edges(sp):
                        e = G[a][b]
                        totals[e["wid"]] += e["l"]
            wid = max(totals, key=totals.get)
            incident = next((a["name"] for _, _, a in G.edges(data=True) if a["wid"] == wid and a["name"]), str(wid))
            self.route_meta[code] = {"chunks": chunks, "wid": wid, "incident": incident}

        elapsed = time.perf_counter() - t0
        print(
            f"[Server] Graf OSM siap ({len(G)} simpul, {G.number_of_edges()} edge) + cKDTree dibangun dalam {elapsed:.2f} dtk",
            flush=True,
        )

    def _load_initial_web_payload(self) -> None:
        data = json.loads((self.sim_dir / "data.json").read_text(encoding="utf-8"))
        meta = json.loads((self.sim_dir / "metadata.json").read_text(encoding="utf-8"))
        data["capture"] = meta["slot_wib"]
        records = json.loads((self.sim_dir / "slot_historis.json").read_text(encoding="utf-8"))
        data["archive"] = {"slots": records, "primary": records[0]["snapshot_id"], "networks": {}}
        for key in sorted({r["snapshot_id"] for r in records} - {records[0]["snapshot_id"]}):
            path = self.sim_dir / "historis" / meta["tanggal_studi"] / key / "data.json"
            if path.is_file():
                data["archive"]["networks"][key] = json.loads(path.read_text(encoding="utf-8"))
        self.initial_data = data
        self.template_html = (self.sim_dir / "template.html").read_text(encoding="utf-8")

    def render_html(self) -> str:
        encoded = json.dumps(self.initial_data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
        page = self.template_html.replace("__DATA__", encoded)
        hook_script = _build_ondemand_client_hook()
        if "</body>" in page:
            return page.replace("</body>", hook_script + "</body>", 1)
        return page + hook_script

    def _cost(self, p: list[Any], key: str) -> float:
        G = self.G
        return sum(G[u][v][key] for u, v in _edges(p))

    def _greedy(self, u: Any, v: Any) -> list[Any]:
        G = self.G
        pos = self.pos
        stack: list[tuple[Any, Any]] = [(u, None)]
        visited = {u}
        while stack:
            n, ne = stack[-1]
            if n == v:
                return [s for s, _ in stack]
            if ne is None:
                ne = iter(sorted(G[n], key=lambda j: G[n][j]["t"] + _dist(pos[j], pos[v]) / (15.0 / 3.6)))
                stack[-1] = (n, ne)
            j = next(ne, None)
            if j is None:
                stack.pop()
            elif j not in visited:
                visited.add(j)
                stack.append((j, None))
        raise ValueError("Jalur tidak tersedia")

    def _vns(self, initial: list[Any], rng: random.Random) -> list[Any]:
        G = self.G
        best = initial
        best_t = self._cost(best, "t")
        k = 0
        for _ in range(24):
            if len(best) < 3:
                break
            width = (0.25, 0.5, 0.8)[k]
            i, j = _window(best, width, rng)
            avoid = set(_edges(best[i : j + 1]))

            def shake_weight(u, v, a):
                return a["t"] * (3 if (u, v) in avoid else 1)

            shook = _erase_loops(best[:i] + nx.dijkstra_path(G, best[i], best[j], weight=shake_weight) + best[j + 1 :])
            i, j = _window(shook, width, rng)
            candidate = _erase_loops(shook[:i] + nx.dijkstra_path(G, shook[i], shook[j], weight="t") + shook[j + 1 :])
            value = self._cost(candidate, "t")
            if value < best_t - 1e-8:
                best, best_t, k = candidate, value, 0
            else:
                k = (k + 1) % 3
        return best

    def _candidates(self, ch: list[Any], seed: int) -> list[list[Any]]:
        G = self.G
        pairs = list(_edges(ch))
        rng = random.Random(seed)
        pool = [_splice([nx.shortest_path(G, u, v, weight="l") for u, v in pairs])]
        for i in range(12):
            weights: dict[tuple[Any, Any], float] = {}

            def weight(u, v, a):
                if (u, v) not in weights:
                    weights[u, v] = a["l" if i < 8 else "t"] * rng.uniform(0.35, 3.0)
                return weights[u, v]

            p = _splice([nx.dijkstra_path(G, u, v, weight=weight) for u, v in pairs])
            if p not in pool:
                pool.append(p)
        return pool

    def _evolve(self, original: list[list[list[Any]]], chunks: list[list[Any]], seed: int, hybrid: bool):
        G = self.G
        rng = np.random.default_rng(seed)
        pools = [list(p) for p in original]
        n = len(pools)
        col = np.arange(n)
        costs = np.full((n, max(map(len, pools)) + 1), np.inf)
        for i, p in enumerate(pools):
            costs[i, : len(p)] = [self._cost(x, "t") for x in p]
        counts = np.array(list(map(len, pools)))

        def sample(rows: int):
            return (rng.random((rows, n)) * counts).astype(int)

        pop = sample(60)
        history: list[float] = []
        no_gain = 0
        last = math.inf
        for gen in range(151):
            f = costs[col, pop].sum(axis=1)
            elite = pop[np.argsort(f, kind="stable")[:2]].copy()
            best = float(f.min())
            history.append(best)
            no_gain = 0 if best < last - 1e-8 else no_gain + 1
            last = best
            if gen == 150 or (hybrid and no_gain >= 20):
                break

            def parent():
                ix = rng.integers(0, len(pop), (58, 3))
                return pop[ix[np.arange(58), np.argmin(f[ix], axis=1)]]

            a, b = parent(), parent()
            child = np.where((rng.random((58, 1)) < 0.9) & (rng.random((58, n)) < 0.5), b, a)
            child = np.where(rng.random((58, n)) < 0.15, sample(58), child)
            if hybrid and (gen + 1) % 5 == 0:
                order = np.argsort(-costs[col, elite[0]], kind="stable")
                j = int(order[((gen + 1) // 5 - 1) % n])
                ch = chunks[j]
                repaired = _splice([nx.dijkstra_path(G, u, v, weight="t") for u, v in _edges(ch)])
                t = self._cost(repaired, "t")
                if t < costs[j, elite[0, j]] - 1e-8:
                    if repaired not in pools[j]:
                        pools[j].append(repaired)
                        costs[j, counts[j]] = t
                        counts[j] += 1
                    elite[0, j] = pools[j].index(repaired)
            pop = np.vstack((elite, child))
        return [pools[i][g] for i, g in enumerate(elite[0])], history

    def _pack(self, p: list[Any]) -> list[int]:
        ix = self.edge_ix
        return [ix[e] for e in _edges(p)]

    def _speeds_tuple(self, attr: dict[str, Any]) -> tuple[float, float, float]:
        road = re.sub(r"^(?:jalan |jl\. )?(?:raya )?", "", attr["name"].lower()).strip()
        s0 = float(attr["v"])
        s1 = max(CLOSED_SPEED_KMH, s0 * 0.5) if attr["cls"] in ["trunk", "primary"] else s0
        s3 = min(float(attr["limit"]), DISHUB_SURVEY[road]) if road in DISHUB_SURVEY else s0
        return (s0, s1, s3)

    def compute_slot(
        self,
        slot_wib: str,
        route_code: str,
        *,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Ambil data kemacetan HERE on-demand untuk `(slot_wib, route_code)` lalu hitung ulang rute."""
        if route_code not in self.stops:
            raise ValueError(f"Koridor tidak dikenal: {route_code}")

        cache_key = (slot_wib, route_code)
        if not force_refresh and cache_key in self.mem_cache:
            cached = self.mem_cache[cache_key]
            return {
                "network": cached["network"],
                "stats": {**cached["stats"], "cached": True},
            }

        disk_tag = hourly_cache_key(slot_key=f"{route_code}_{slot_wib}")
        disk_path = self.web_cache_dir / f"slot_{disk_tag}.json"
        if not force_refresh and disk_path.is_file():
            try:
                loaded = json.loads(disk_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and "network" in loaded and "stats" in loaded:
                    self.mem_cache[cache_key] = loaded
                    return {
                        "network": loaded["network"],
                        "stats": {**loaded["stats"], "cached": True},
                    }
            except (OSError, json.JSONDecodeError):
                pass

        t0 = time.perf_counter()
        payload, here_source, fetch_info = fetch_here_traffic_for_slot(
            slot_wib,
            self.stops[route_code],
            route_code=route_code,
            bbox=SURABAYA_BBOX,
            cache_dir=self.cache_dir,
            force_refresh=force_refresh,
        )

        with self.lock:
            # Reset kecepatan ke default OSM sebelum menerapkan data HERE slot ini
            G = self.G
            for _, _, attr in G.edges(data=True):
                attr["v"] = float(attr["v_default"])

            stats = apply_here_traffic(
                G,
                self.pos,
                payload=payload,
                skip_fetch=True,
                precomputed_index=self.kdtree_index,
                source_label=here_source,
            )

            roads: list[list[Any]] = []
            for idx_e, (u, v) in enumerate(self.edgelist):
                a = G[u][v]
                s0, s1, s3 = self._speeds_tuple(a)
                roads.append([self.edge_paths_packed[idx_e], a["l"], s0, s1, s3, a["wid"]])

            st = self.stops[route_code]
            rmeta = self.route_meta[route_code]
            chunks = rmeta["chunks"]
            wid = rmeta["wid"]
            route_obj: dict[str, Any] = {
                "stops": st,
                "cases": [],
                "wid": wid,
                "incident": rmeta["incident"],
            }

            for k in range(len(SCENARIOS)):
                for idx_e, (u, v) in enumerate(self.edgelist):
                    _, l, s0, s1, s3, w = roads[idx_e]
                    spd = max(CLOSED_SPEED_KMH, [s0, s1, min(s0, 5.0) if w == wid else s0, s3][k])
                    G[u][v]["t"] = 3.6 * l / spd

                banks = [self._candidates(ch, 191 + i) for i, ch in enumerate(chunks)]
                results: list[list[list[Any]]] = []
                histories: list[list[float]] = []
                chosen: list[int] = []
                for m in range(2):
                    trials = []
                    for seed in range(1, 6):
                        paths, h = self._evolve(banks, chunks, seed, m == 1)
                        trials.append((h[-1], seed, paths, h))
                    _, bestseed, paths, h = min(trials, key=lambda x: (x[0], x[1]))
                    results.append(paths)
                    histories.append(h)
                    chosen.append(bestseed)

                greed = [_splice([self._greedy(u, v) for u, v in _edges(ch)]) for ch in chunks]
                hy = [self._vns(p, random.Random(2026 + i * 7)) for i, p in enumerate(greed)]
                results.extend([greed, hy])

                packed = [[self._pack(p) for p in paths] for paths in results]
                route_obj["cases"].append(
                    {
                        "paths": packed,
                        "banks": [[self._pack(p) for p in bank] for bank in banks],
                        "history": histories,
                        "seeds": chosen,
                    }
                )

            network = {
                "methods": METHODS,
                "scenarios": SCENARIOS,
                "base": self.osm_base,
                "nodes": self.nodes_payload,
                "roads": roads,
                "routes": {route_code: route_obj},
            }

        elapsed = round(time.perf_counter() - t0, 2)
        enriched_stats = {
            **stats,
            "slot_wib": slot_wib,
            "route": route_code,
            "mode": fetch_info.get("mode"),
            "departure_time": fetch_info.get("departure_time"),
            "elapsed_s": elapsed,
            "cached": False,
        }
        bundle = {"network": network, "stats": enriched_stats}
        self.mem_cache[cache_key] = bundle
        try:
            self.web_cache_dir.mkdir(parents=True, exist_ok=True)
            disk_path.write_text(json.dumps(bundle, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        except OSError:
            pass
        return bundle


def _build_ondemand_client_hook() -> str:
    """Skrip ringan yang disuntikkan server agar pemilihan jam mengambil data HERE on-demand."""
    return r"""
<script>
(function(){
  if (typeof principal === 'undefined' || !principal.archive || typeof load !== 'function') return;
  const origSnapshots = new Map(principal.archive.slots.map(s => [s.slot_wib, s.snapshot_id]));
  const liveCache = new Map();
  let reqSeq = 0;

  function syncSlotsForRoute(code) {
    for (const s of principal.archive.slots) {
      const hit = liveCache.get(code + '|' + s.slot_wib);
      s.snapshot_id = hit ? hit.netKey : origSnapshots.get(s.slot_wib);
    }
  }

  function formatNote(slotWib, stats) {
    const tgl = slotWib.slice(0, 10);
    const jam = slotWib.slice(11, 16);
    if (!stats || !stats.active) {
      return tgl + ' · fallback kecepatan default OSM (' + (stats && stats.source ? stats.source : 'offline') + ').';
    }
    const modeLabel = stats.mode === 'live_flow_v7' ? 'HERE Flow v7 real-time' : 'HERE Traffic jam ' + jam + ' WIB';
    const cacheTag = stats.cached ? ' · cache' : '';
    return tgl + ' · ' + modeLabel + ' · ' + stats.updated_edges + '/' + stats.total_edges +
      ' edge (' + stats.updated_pct + '%) · rata-rata ' + stats.avg_speed_kmh + ' km/jam' + cacheTag + '.';
  }

  function restoreNoteIfCached() {
    const hit = liveCache.get($('route').value + '|' + $('hourSlot').value);
    if (hit) $('hourNote').textContent = formatNote($('hourSlot').value, hit.stats);
  }

  async function fetchSelectedSlot() {
    const code = $('route').value;
    const slotWib = $('hourSlot').value;
    if (!code || !slotWib) return;

    const key = code + '|' + slotWib;
    const existing = liveCache.get(key);
    if (existing) {
      syncSlotsForRoute(code);
      load();
      $('hourNote').textContent = formatNote(slotWib, existing.stats);
      return;
    }

    const mySeq = ++reqSeq;
    const jam = slotWib.slice(11, 16);
    $('hourSlot').disabled = true;
    $('hourNote').textContent = 'Mengambil data kemacetan HERE untuk ' + jam + ' WIB (' + code + ')...';

    try {
      const url = '/api/slot?slot=' + encodeURIComponent(slotWib) + '&route=' + encodeURIComponent(code);
      const resp = await fetch(url);
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const data = await resp.json();
      if (mySeq !== reqSeq) return;

      const netKey = 'live_' + code + '_' + slotWib;
      principal.archive.networks[netKey] = data.network;
      liveCache.set(key, { netKey, stats: data.stats });
      syncSlotsForRoute(code);
      load();
      $('hourNote').textContent = formatNote(slotWib, data.stats);
    } catch (err) {
      if (mySeq !== reqSeq) return;
      syncSlotsForRoute(code);
      load();
      $('hourNote').textContent = slotWib.slice(0, 10) + ' · gagal mengambil HERE (' + err.message + '), memakai arsip OSM.';
    } finally {
      if (mySeq === reqSeq) $('hourSlot').disabled = false;
    }
  }

  const origRouteChange = $('route').onchange;
  $('route').onchange = function() {
    const code = $('route').value;
    syncSlotsForRoute(code);
    if (origRouteChange) origRouteChange.call(this);
    restoreNoteIfCached();
  };

  $('scen').addEventListener('click', () => setTimeout(restoreNoteIfCached, 0));
  $('hourSlot').onchange = fetchSelectedSlot;
})();
</script>
"""


def make_handler(engine: TrafficSimEngine):
    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, obj: dict[str, Any], status: int = HTTPStatus.OK) -> None:
            raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path in ("/", "/index.html", "/Peta_Rute_R1-R5.html"):
                html = engine.render_html().encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if parsed.path == "/api/health":
                load_env_file()
                self._send_json(
                    {
                        "ok": True,
                        "here_api_key_configured": bool(os.environ.get("HERE_API_KEY", "").strip()),
                        "routes": list(engine.stops.keys()),
                    }
                )
                return

            if parsed.path == "/api/slot":
                qs = parse_qs(parsed.query)
                slot = (qs.get("slot") or [""])[0].strip()
                route = (qs.get("route") or ["R1"])[0].strip()
                refresh = (qs.get("refresh") or ["0"])[0].strip() in ("1", "true", "yes")
                if not slot:
                    self._send_json({"error": "Parameter 'slot' wajib diisi"}, HTTPStatus.BAD_REQUEST)
                    return
                try:
                    result = engine.compute_slot(slot, route, force_refresh=refresh)
                    self._send_json(result, HTTPStatus.OK)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                except Exception as exc:
                    self._send_json({"error": f"Gagal memproses slot: {exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)
                return

            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"[HTTP] {self.address_string()} - {fmt % args}", flush=True)

    return Handler


def main() -> None:
    env_port = os.environ.get("PORT", "").strip()
    default_host = os.environ.get("HOST", "0.0.0.0" if env_port else "127.0.0.1")
    default_port = int(env_port) if env_port.isdigit() else 8000

    parser = argparse.ArgumentParser(description="Server lokal Peta Rute Adaptif Surabaya (on-demand HERE Traffic)")
    parser.add_argument("--host", default=default_host, help=f"Host bind (default: {default_host})")
    parser.add_argument("--port", type=int, default=default_port, help=f"Port HTTP (default: {default_port})")
    args = parser.parse_args()

    engine = TrafficSimEngine()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(engine))
    print(f"[Server] Berjalan di http://{args.host}:{args.port} — pilih 'Jam jaringan OSM (WIB)' di browser untuk GET data kemacetan HERE.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[Server] Dihentikan.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
