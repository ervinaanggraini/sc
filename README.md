# Simulasi Rute Bus Surabaya (OSM + HERE Traffic API v7)

Sistem simulasi perbandingan rute 5 koridor bus Surabaya (R1–R5) berbasis graf OpenStreetMap yang terintegrasi dengan kecepatan lalu lintas real-time dari **HERE Traffic API v7**.

## Struktur Folder

```text
.
├── .dockerignore
├── .env                       # Konfigurasi lokal HERE_API_KEY (di-ignore git)
├── .env.example               # Template konfigurasi environment
├── .gitignore
├── Dockerfile                 # Deploy Docker (Hugging Face Spaces / Railway / Fly)
├── render.yaml                # Deploy 1-klik Render Free Web Service
├── requirements.txt           # Dependensi Python
├── simulasi/                  # Pipeline simulasi, graf OSM, & template peta
│   ├── server.py              # Server web lokal on-demand (GET data HERE saat jam dipilih)
│   ├── here_traffic.py        # Fetch HERE Traffic v7 & Routing v8, cache, cKDTree + directional mapping
│   ├── model.py               # Simulasi graf & optimasi rute (GA, GA Hybrid, Greedy, Greedy Hybrid)
│   ├── per_jam.py             # Pengambilan snapshot OSM + HERE Traffic per jam
│   ├── access.py              # Ekstraksi jalan lokal pendukung OSM
│   ├── ekspor.py              # Ekspor tabel & peta HTML luring
│   ├── historis.py            # Rekonstruksi snapshot historis Overpass
│   ├── siapkan_harian.py      # Agregasi hasil harian
│   ├── ulang_harian.py        # Hitung ulang seluruh snapshot harian
│   ├── template.html          # Antarmuka peta interaktif (kontrak data tetap utuh)
│   ├── atlas.js
│   ├── osm2.json / stops.json / *.osm
│   └── historis/
├── tests/
│   └── test_here_traffic.py   # Pengujian unit & kontrak integrasi end-to-end
├── Peta_Rute_R1-R5.html       # Peta hasil utama
├── Hasil_Rute_R1-R5.csv
├── Hasil_Per_Jam_R1-R5.csv
├── Laporan_Rute_R1-R5.docx
└── Kode_dan_Data_R1-R5.zip    # Arsip paket awal
```

## Konfigurasi `.env`

Isi `HERE_API_KEY` di file `.env` (otomatis dibaca oleh `simulasi/here_traffic.py` saat menjalankan `model.py` atau `per_jam.py`):

```dotenv
HERE_API_KEY=isi_api_key_here_anda
```

Jika `HERE_API_KEY` kosong atau API gagal diakses (timeout / rate limit / offline), simulasi otomatis *fallback* ke kecepatan default OSM.

## Cara Menjalankan

```bash
python3 -m pip install -r requirements.txt

# 1. Jalankan web interaktif on-demand (pilih jam di dropdown -> langsung GET data kemacetan HERE)
python3 simulasi/server.py
# Lalu buka http://localhost:8000

# 2. Jalankan simulasi graf batch dengan data HERE Traffic real-time
python3 simulasi/model.py

# 3. Ambil snapshot jaringan + traffic real-time jam berjalan
python3 simulasi/per_jam.py --sekarang

# 4. Jalankan pengujian otomatis
python3 -m unittest -v tests/test_here_traffic.py
```

## Hosting Gratis (Tanpa Kartu Kredit)

> Pastikan file `.env` **tidak** di-push ke git (sudah otomatis di-ignore di `.gitignore` dan `.dockerignore`). Masukkan `HERE_API_KEY` melalui menu **Secrets / Environment Variables** di platform hosting.

### Opsi 1: Hugging Face Spaces (Docker — 2 vCPU, 16 GB RAM, Gratis)
1. Buat Space baru di [huggingface.co/new-space](https://huggingface.co/new-space), pilih **Space SDK: Docker (Blank)** dan hardware **CPU basic (free)**.
2. Push isi repo ini (cukup `Dockerfile`, `.dockerignore`, `requirements.txt`, dan folder `simulasi/`) ke repo Space tersebut.
3. Buka tab **Settings → Variables and secrets → New secret**, tambahkan:
   - Name: `HERE_API_KEY`
   - Value: API key HERE Anda.
4. Space otomatis build dan live di `https://<username>-<nama-space>.hf.space` (port `7860`).

### Opsi 2: Render (Free Web Service dari GitHub)
1. Push perubahan repo ini ke GitHub.
2. Login ke [dashboard.render.com](https://dashboard.render.com) → **New + → Blueprint** (atau **Web Service**), pilih repo GitHub ini.
3. Render otomatis membaca `render.yaml` (`pip install -r requirements.txt` & `python3 simulasi/server.py`).
4. Isi environment variable `HERE_API_KEY` lalu klik **Deploy**.
