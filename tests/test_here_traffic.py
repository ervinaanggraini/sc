"""Pengujian otomatis untuk integrasi HERE Traffic API v7 pada simulasi OSM Surabaya."""

from __future__ import annotations

import csv
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import networkx as nx

REPO_ROOT = Path(__file__).resolve().parent.parent
ROOT = REPO_ROOT / "simulasi"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import here_traffic as ht
import per_jam
import server as sim_server


class TestHereTrafficModule(unittest.TestCase):
    def test_parse_speed_normal_and_edge_cases(self) -> None:
        # 10 m/s -> 36 km/h
        self.assertAlmostEqual(ht.parse_here_speed_kmh({"speed": 10.0, "jamFactor": 2.0}), 36.0)
        # speed == 0 -> safe minimum floor (no division by zero)
        self.assertEqual(ht.parse_here_speed_kmh({"speed": 0.0, "jamFactor": 8.0}), ht.MIN_SPEED_KMH)
        # closed road -> closed floor (> 0)
        self.assertEqual(
            ht.parse_here_speed_kmh({"speed": 0.0, "traversability": "closed"}),
            ht.CLOSED_SPEED_KMH,
        )
        # extreme jamFactor == 10.0 -> closed floor
        self.assertEqual(
            ht.parse_here_speed_kmh({"speed": 5.0, "jamFactor": 10.0}),
            ht.CLOSED_SPEED_KMH,
        )
        # extreme jamFactor >= 9.5 -> capped low and >= MIN_SPEED_KMH
        v_extreme = ht.parse_here_speed_kmh({"speed": 8.0, "jamFactor": 9.7})
        self.assertIsNotNone(v_extreme)
        self.assertGreaterEqual(v_extreme, ht.MIN_SPEED_KMH)
        self.assertLessEqual(v_extreme, 5.0)
        # missing speed falls back to speedUncapped
        self.assertAlmostEqual(ht.parse_here_speed_kmh({"speedUncapped": 5.0}), 18.0)
        # invalid / missing speed returns None
        self.assertIsNone(ht.parse_here_speed_kmh({}))
        self.assertIsNone(ht.parse_here_speed_kmh({"speed": -2.0}))
        self.assertIsNone(ht.parse_here_speed_kmh({"speed": float("nan")}))

    def test_fetch_fallback_and_hourly_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "cache_here"

            # 1. Missing API key -> fallback cleanly
            with mock.patch.object(ht, "load_env_file", return_value=None), mock.patch.dict(
                os.environ, {}, clear=False
            ):
                os.environ.pop("HERE_API_KEY", None)
                os.environ.pop("HERE_TRAFFIC_FILE", None)
                payload, source = ht.fetch_here_traffic(cache_dir=cache_dir, slot_key="2026-12-08_07")
                self.assertIsNone(payload)
                self.assertEqual(source, "fallback:missing_api_key")

            # 2. Timeout / rate limit error -> fallback cleanly without leaking API key
            secret_key = "SUPER_SECRET_TEST_KEY_999"
            with mock.patch.object(ht, "_http_get_json", side_effect=TimeoutError(f"timed out {secret_key}")):
                payload, source = ht.fetch_here_traffic(
                    api_key=secret_key, cache_dir=cache_dir, slot_key="2026-12-08_08"
                )
                self.assertIsNone(payload)
                self.assertEqual(source, "fallback:timeout")

            with mock.patch.object(ht, "_http_get_json", side_effect=RuntimeError("HTTP 429 rate limit")):
                payload, source = ht.fetch_here_traffic(
                    api_key=secret_key, cache_dir=cache_dir, slot_key="2026-12-08_08"
                )
                self.assertIsNone(payload)
                self.assertEqual(source, "fallback:rate_limit")

            # 3. Successful API call -> writes hourly cache, second call hits cache without HTTP call
            sample_resp = {"sourceUpdated": "2026-12-08T08:00:00Z", "results": []}
            with mock.patch.object(ht, "_http_get_json", return_value=(200, sample_resp)) as mocked_get:
                payload1, source1 = ht.fetch_here_traffic(
                    api_key=secret_key, cache_dir=cache_dir, slot_key="2026-12-08_09"
                )
                self.assertEqual(source1, "api")
                self.assertEqual(payload1, sample_resp)
                self.assertEqual(mocked_get.call_count, 1)

                # Verify request params include locationReferencing=shape & Surabaya bbox
                called_url, called_params = mocked_get.call_args.args
                self.assertEqual(called_url, ht.HERE_FLOW_URL)
                self.assertEqual(called_params["locationReferencing"], "shape")
                self.assertTrue(called_params["in"].startswith("bbox:"))
                self.assertEqual(called_params["apiKey"], secret_key)

                # Second call for same hour must use local JSON cache
                payload2, source2 = ht.fetch_here_traffic(
                    api_key=secret_key, cache_dir=cache_dir, slot_key="2026-12-08_09"
                )
                self.assertEqual(source2, "cache")
                self.assertEqual(payload2, sample_resp)
                self.assertEqual(mocked_get.call_count, 1)

    def test_load_env_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text('# comment\nHERE_API_KEY="demo_key_from_dotenv"\nHERE_TIMEOUT=15\n', encoding="utf-8")
            with mock.patch.dict(os.environ, {"HERE_TIMEOUT": "30"}, clear=False):
                os.environ.pop("HERE_API_KEY", None)
                loaded = ht.load_env_file(env_file)
                self.assertEqual(loaded, env_file.resolve())
                self.assertEqual(os.environ.get("HERE_API_KEY"), "demo_key_from_dotenv")
                # Env var yang sudah ada di shell tidak boleh tertimpa .env
                self.assertEqual(os.environ.get("HERE_TIMEOUT"), "30")

    def test_resolve_departure_time(self) -> None:
        now_wib = datetime(2026, 12, 8, 14, 0, tzinfo=ht.WIB)
        dep_live, is_live = ht.resolve_departure_time("2026-12-08T14:30:00+07:00", now=now_wib)
        self.assertTrue(is_live)
        self.assertEqual(dep_live, "2026-12-08T14:30:00+07:00")

        # Jam 07:30 sudah lewat terhadap 14:00 -> digeser ke hari berikutnya jam 07:30 WIB
        dep_past, is_live_past = ht.resolve_departure_time("2026-12-08T07:30:00+07:00", now=now_wib)
        self.assertFalse(is_live_past)
        self.assertEqual(dep_past, "2026-12-09T07:30:00+07:00")

    def test_server_ondemand_slot_engine(self) -> None:
        here_payload = TestEndToEndPipelineContract()._build_realistic_here_payload_from_osm(
            ROOT / "osm2.json", max_ways=60
        )
        with tempfile.TemporaryDirectory() as tmp:
            engine = sim_server.TrafficSimEngine(sim_dir=ROOT, cache_dir=Path(tmp) / "cache_here")
            html = engine.render_html()
            self.assertIn("/api/slot", html)
            self.assertIn("typeof principal === 'undefined'", html)

            with mock.patch.object(
                sim_server,
                "fetch_here_traffic_for_slot",
                return_value=(here_payload, "routing_v8", {"mode": "hourly_routing_v8", "departure_time": "2026-12-09T07:30:00+07:00"}),
            ) as mocked_fetch:
                res1 = engine.compute_slot("2026-12-08T07:30:00+07:00", "R1")
                self.assertTrue(res1["stats"]["active"])
                self.assertFalse(res1["stats"]["cached"])
                self.assertGreater(res1["stats"]["updated_edges"], 0)
                self.assertEqual(res1["network"]["methods"], ["GA", "GA Hybrid", "Greedy", "Greedy Hybrid"])
                self.assertIn("R1", res1["network"]["routes"])
                self.assertEqual(len(res1["network"]["routes"]["R1"]["cases"]), 4)
                self.assertEqual(mocked_fetch.call_count, 1)

                # Pemanggilan kedua untuk slot & rute yang sama harus hit cache (tanpa call HERE lagi)
                res2 = engine.compute_slot("2026-12-08T07:30:00+07:00", "R1")
                self.assertTrue(res2["stats"]["cached"])
                self.assertEqual(mocked_fetch.call_count, 1)

    def test_directional_matching_two_way_and_cross_street(self) -> None:
        G = nx.DiGraph()
        # Jalan dua arah Utara-Selatan (0 -> 1 ke Utara, 1 -> 0 ke Selatan)
        # Jalan tegak lurus Timur-Barat (2 -> 3 ke Timur) melintas dekat titik tengah
        # Jalan jauh (4 -> 5) di luar radius threshold (> 200 m)
        pos = {
            0: (112.7300, -7.3000),
            1: (112.7300, -7.2990),  # ~111 m ke Utara
            2: (112.7295, -7.2995),
            3: (112.7305, -7.2995),  # ~110 m ke Timur (90 deg dari 0->1)
            4: (112.7330, -7.3000),  # ~330 m ke Timur
            5: (112.7330, -7.2990),
        }
        G.add_edge(0, 1, l=111.195, path=[0, 1], v=40.0, cls="primary", name="Jl. Uji", wid=1, limit=60)
        G.add_edge(1, 0, l=111.195, path=[1, 0], v=40.0, cls="primary", name="Jl. Uji", wid=1, limit=60)
        G.add_edge(2, 3, l=110.300, path=[2, 3], v=35.0, cls="secondary", name="Jl. Silang", wid=2, limit=60)
        G.add_edge(4, 5, l=111.195, path=[4, 5], v=30.0, cls="tertiary", name="Jl. Jauh", wid=3, limit=60)

        here_payload = {
            "sourceUpdated": "2026-12-08T08:15:00Z",
            "results": [
                {
                    "location": {
                        "shape": {
                            "links": [
                                {
                                    "points": [
                                        {"lat": -7.3000, "lng": 112.73005},  # ~5.5m dari 0->1, arah Utara
                                        {"lat": -7.2990, "lng": 112.73005},
                                    ]
                                }
                            ]
                        }
                    },
                    "currentFlow": {"speed": 5.0, "jamFactor": 6.5, "traversability": "open"},  # 18 km/h
                }
            ],
        }

        stats = ht.apply_here_traffic(G, pos, payload=here_payload, distance_threshold_m=40.0, max_angle_deg=45.0)
        self.assertTrue(stats["active"])
        self.assertEqual(stats["updated_edges"], 1)
        # Searah Utara (0 -> 1) harus terupdate ke 18.0 km/jam
        self.assertAlmostEqual(G[0][1]["v"], 18.0, places=4)
        self.assertAlmostEqual(G[0][1]["t"], 3.6 * 111.195 / 18.0, places=4)
        self.assertTrue(G[0][1]["here_mapped"])
        # Jalur berlawanan (1 -> 0) TIDAK boleh tertukar
        self.assertAlmostEqual(G[1][0]["v"], 40.0, places=4)
        self.assertFalse(G[1][0]["here_mapped"])
        # Jalan tegak lurus (2 -> 3) TIDAK boleh terupdate
        self.assertAlmostEqual(G[2][3]["v"], 35.0, places=4)
        self.assertFalse(G[2][3]["here_mapped"])
        # Jalan di luar threshold (4 -> 5) tetap default
        self.assertAlmostEqual(G[4][5]["v"], 30.0, places=4)
        self.assertFalse(G[4][5]["here_mapped"])


class TestEndToEndPipelineContract(unittest.TestCase):
    def _build_realistic_here_payload_from_osm(self, osm_path: Path, max_ways: int = 80) -> dict:
        osm = json.loads(osm_path.read_text(encoding="utf-8"))
        results = []
        for idx, way in enumerate(osm["elements"]):
            tags = way.get("tags", {})
            hw = tags.get("highway", "")
            if not hw.startswith(("primary", "trunk", "secondary")):
                continue
            geom = way.get("geometry", [])
            if len(geom) < 2:
                continue
            pts = [{"lat": p["lat"], "lng": p["lon"]} for p in geom]
            # Variasikan kecepatan termasuk edge-case speed==0 dan closed
            if idx % 17 == 0:
                flow = {"speed": 0.0, "jamFactor": 9.8, "traversability": "open"}
            elif idx % 29 == 0:
                flow = {"speed": 0.0, "jamFactor": 10.0, "traversability": "closed"}
            else:
                flow = {"speed": 5.5, "jamFactor": 5.0, "traversability": "open"}  # 19.8 km/h
            results.append(
                {
                    "location": {"description": tags.get("name", ""), "shape": {"links": [{"points": pts}]}},
                    "currentFlow": flow,
                }
            )
            if len(results) >= max_ways:
                break
        return {"sourceUpdated": "2026-12-08T08:30:00Z", "results": results}

    def _prepare_data_dir(self, dest: Path) -> None:
        for fname in ("osm2.json", "terminal.osm", "campus.osm", "unesa.osm", "stops.json"):
            shutil.copyfile(ROOT / fname, dest / fname)

    def test_model_fallback_and_here_contract(self) -> None:
        ref_data = json.loads((ROOT / "data.json").read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dir_fallback = tmp_path / "fallback_run"
            dir_here = tmp_path / "here_run"
            dir_fallback.mkdir()
            dir_here.mkdir()
            self._prepare_data_dir(dir_fallback)
            self._prepare_data_dir(dir_here)

            # --- Run A: Fallback mode (tanpa HERE_API_KEY) ---
            env_fb = {k: v for k, v in os.environ.items() if not k.startswith("HERE_")}
            env_fb.update({"BUS_DATA": str(dir_fallback), "BUS_ROUTES": "R1"})
            proc_fb = subprocess.run(
                [sys.executable, str(ROOT / "model.py")],
                env=env_fb,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("[HERE Traffic]", proc_fb.stdout)

            data_fb = json.loads((dir_fallback / "data.json").read_text(encoding="utf-8"))
            self.assertEqual(list(data_fb.keys()), list(ref_data.keys()))
            self.assertEqual(data_fb["methods"], ref_data["methods"])
            self.assertEqual(data_fb["scenarios"], ref_data["scenarios"])
            self.assertEqual(len(data_fb["roads"]), len(ref_data["roads"]))
            self.assertEqual(len(data_fb["roads"][0]), 6)

            # --- Run B: Real-time HERE payload mode ---
            here_payload = self._build_realistic_here_payload_from_osm(dir_here / "osm2.json", max_ways=150)
            here_file = dir_here / "here_traffic.json"
            here_file.write_text(json.dumps(here_payload), encoding="utf-8")
            stats_file = dir_here / "here_stats.json"

            env_here = {k: v for k, v in os.environ.items() if not k.startswith("HERE_")}
            env_here.update(
                {
                    "BUS_DATA": str(dir_here),
                    "BUS_ROUTES": "R1",
                    "HERE_TRAFFIC_FILE": str(here_file),
                    "HERE_STATS_FILE": str(stats_file),
                }
            )
            proc_here = subprocess.run(
                [sys.executable, str(ROOT / "model.py")],
                env=env_here,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("edge_osm_updated=", proc_here.stdout)
            self.assertIn("rata_rata_kecepatan=", proc_here.stdout)

            stats = json.loads(stats_file.read_text(encoding="utf-8"))
            self.assertTrue(stats["active"])
            self.assertGreater(stats["updated_edges"], 0)
            self.assertGreater(stats["avg_speed_kmh"], 0)

            data_here = json.loads((dir_here / "data.json").read_text(encoding="utf-8"))
            # Kontrak frontend harus 100% identik
            self.assertEqual(list(data_here.keys()), list(ref_data.keys()))
            self.assertEqual(data_here["methods"], ref_data["methods"])
            self.assertEqual(data_here["scenarios"], ref_data["scenarios"])
            self.assertEqual(len(data_here["roads"]), len(ref_data["roads"]))
            for e in data_here["roads"]:
                self.assertEqual(len(e), 6)
                # Semua kecepatan s0, s1, s3 wajib positif dan finite
                self.assertTrue(all(math.isfinite(x) and x > 0 for x in (e[1], e[2], e[3], e[4])))

            # Verifikasi konsistensi waktu tempuh antara hasil_rute.csv dan rumus frontend template.html
            r1 = data_here["routes"]["R1"]
            self.assertEqual(len(r1["cases"]), 4)
            with (dir_here / "hasil_rute.csv").open(encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 16)  # 4 skenario x 4 metode
            for row in rows:
                sc_i = data_here["scenarios"].index(row["skenario"])
                m_i = data_here["methods"].index(row["metode"])
                legs = r1["cases"][sc_i]["paths"][m_i]
                frontend_sec = 0.0
                for leg in legs:
                    for road_id in leg:
                        e = data_here["roads"][road_id]
                        spd = [e[2], e[3], min(5.0, e[2]) if e[5] == r1["wid"] else e[2], e[4]][sc_i]
                        frontend_sec += 3.6 * e[1] / spd
                self.assertAlmostEqual(frontend_sec / 60.0, float(row["menit"]), places=6)

            # Pastikan bobot kecepatan benar-benar berubah pada edge yang terpetakan
            changed_s0 = sum(
                1 for a, b in zip(data_fb["roads"], data_here["roads"]) if abs(a[2] - b[2]) > 1e-6
            )
            self.assertGreater(changed_s0, 0)

    def test_per_jam_run_integration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root_out = Path(tmp) / "arsip"
            here_payload = self._build_realistic_here_payload_from_osm(ROOT / "osm2.json", max_ways=40)

            def fake_fetch(args, target: Path) -> None:
                # Di arsip historis, campus.osm & unesa.osm hanya berisi elemen akar,
                # sedangkan live OSM mengembalikan berkas XML berisi <way>.
                src_name = "terminal.osm" if target.name in ("campus.osm", "unesa.osm") else target.name
                shutil.copyfile(ROOT / src_name, target)

            slot = datetime(2026, 12, 8, 7, 30, tzinfo=per_jam.WIB)
            with mock.patch.object(per_jam, "fetch", side_effect=fake_fetch), mock.patch.object(
                per_jam, "fetch_here_traffic", return_value=(here_payload, "api")
            ):
                per_jam.run(root_out, slot, ["R1"])

            final_dir = root_out / "2026-12-08_0730"
            self.assertTrue((final_dir / "peta.html").is_file())
            self.assertTrue((final_dir / "ringkasan_jam.json").is_file())
            self.assertTrue((final_dir / "metadata.json").is_file())
            self.assertTrue((final_dir / "here_traffic.json").is_file())

            # Validasi kontrak ringkasan_jam.json sesuai template.html baris 332
            ringkasan = json.loads((final_dir / "ringkasan_jam.json").read_text(encoding="utf-8"))
            self.assertEqual(ringkasan["methods"], ["GA", "GA Hybrid", "Greedy", "Greedy Hybrid"])
            self.assertIn("R1", ringkasan["routes"])
            for sc in ["Dasar", "Perlambatan arteri", "Gangguan lokal", "Survei Dishub parsial"]:
                vals = ringkasan["routes"]["R1"][sc]
                self.assertEqual(len(vals), 4)
                self.assertTrue(all(math.isfinite(o["min"]) and o["min"] >= 0 for o in vals))

            meta = json.loads((final_dir / "metadata.json").read_text(encoding="utf-8"))
            self.assertIsNotNone(meta["kecepatan_aktual_per_jam"])
            self.assertEqual(meta["kecepatan_aktual_per_jam"]["sumber"], "HERE Traffic API v7")
            self.assertGreater(meta["kecepatan_aktual_per_jam"]["edge_diperbarui"], 0)

            # Uji fallback di per_jam.py bila HERE Traffic gagal diambil
            slot_fb = datetime(2026, 12, 8, 8, 30, tzinfo=per_jam.WIB)
            with mock.patch.object(per_jam, "fetch", side_effect=fake_fetch), mock.patch.object(
                per_jam, "fetch_here_traffic", return_value=(None, "fallback:timeout")
            ):
                per_jam.run(root_out, slot_fb, ["R1"])

            fb_dir = root_out / "2026-12-08_0830"
            self.assertTrue((fb_dir / "peta.html").is_file())
            self.assertTrue((fb_dir / "ringkasan_jam.json").is_file())
            meta_fb = json.loads((fb_dir / "metadata.json").read_text(encoding="utf-8"))
            self.assertIsNone(meta_fb["kecepatan_aktual_per_jam"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
