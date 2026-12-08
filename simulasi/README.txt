PERBANDINGAN LIMA KORIDOR BUS SURABAYA • 8 DESEMBER 2026 • WIB

Peta HTML berdiri sendiri. Pilih koridor, waktu jaringan dan skenario. Centang
dua sampai empat metode, lalu tekan Putar. Panel Pengambilan per jam menampilkan
perkiraan durasi pada tiap slot. Jendela studi berakhir pukul 21.00 untuk R1,
R3, R4, R5 dan 22.00 untuk R2. R3 ialah koridor historis Purabaya–Kenjeran Park.

Keluaran utama
  hasil_rute.csv              Kilometer dan menit pada slot utama (metadata.json).
  hasil_per_jam.csv           Hasil untuk koridor aktif di setiap slot terverifikasi.
  hasil_segmen.csv            Jarak dan durasi tiap segmen pada slot utama.
  jalur_segmen.csv            Urutan ID sisi pada data.json. roads[id][0] berisi
                              indeks geometri dalam nodes (bujur, lintang).
  verifikasi.csv              Selisih detik terhadap minimum Dijkstra per segmen.
  hasil_seed.csv              Hasil lima seed masing-masing metode genetik.
  komputasi.csv               Pengukuran durasi eksekusi pada slot utama.
  halte.csv                   Urutan halte, koordinat fisik, ID titik OSM, jarak snap.
  jadwal_dan_status.csv       Satu baris per pasangan slot dan koridor terjadwal.
  slot_historis.json          Jam efektif, jam unduh, tanggal basis server, ID data.
  historis/2026-12-08/        Metadata per jam dan masukan/hasil per snapshot unik.
  ringkasan_jam.json          Ringkasan slot utama dalam format impor HTML.

Reproduksi luring dalam direktori ekstraksi (diuji dengan Python 3.12)
  python -m pip install -r requirements.txt
  python model.py
  python ekspor.py
ekspor.py menghasilkan Peta_Rute_R1-R5.html. Untuk membangkitkan ulang keseluruhan
seri tersimpan dari masukan tiap snapshot:
  python ulang_harian.py
Rekonstruksi OSM menggunakan geometri pada tanggal/jam yang diminta. Dua arsip
identik dapat berbagi satu hasil model, sehingga tak ada pengulangan komputasi
yang memberi hasil sama. Perubahan kecil pada sistem, pustaka dan beban komputer
dapat mengubah angka waktu komputasi. Seed, jendela dan bobot ada di model.py.

Pengambilan historis baru di lingkungan terpisah
  python historis.py YYYY-MM-DD
  python siapkan_harian.py YYYY-MM-DD
  python ekspor.py
Tanggal harus sudah berlalu untuk mendapatkan semua slot. Koneksi ke Overpass
yang mendukung data historis diperlukan. Slot gagal tidak diisi; perintah yang
sama dapat mengisi slot yang belum tersimpan. Untuk rekonstruksi 8 Desember,
semua jalan lokal pendukung diperoleh dalam satu kueri. terminal.osm memuat
gabungan ketiga area; campus.osm dan unesa.osm hanya berisi elemen akar.
Ekstrak relasi dipakai untuk memutuskan izin akses lokal oleh bus, bukan untuk
mengklaim bahwa trayek masih dioperasikan pada hari pengambilan.

Pengambilan saat jam berjalan (membutuhkan internet dan curl)
  python per_jam.py --daftar
  python per_jam.py --sekarang
  python per_jam.py --tanggal YYYY-MM-DD
Jalankan sebelum pukul 05.30 WIB dan biarkan komputer aktif sampai slot penutup.
Arsip slot per jam berisi hasil observasi jaringan pada saat permintaan, peta HTML,
dan ringkasan_jam.json yang dapat dimasukkan ke HTML utama. Jam di slot historis
menyatakan kondisi OSM yang direkonstruksi, terpisah dari waktu unduh sebenarnya.
Program tidak memantau otomatis sesudah ditutup.

Satuan dan cakupan
Kilometer dan menit adalah per perjalanan satu arah. Kecepatan pada empat skenario
merupakan asumsi model atau parameter survei historis. Riwayat OSM tidak menyediakan
volume kendaraan, waktu tunggu/berhenti, kecepatan aktual atau kemacetan per jam.
Sumber halte dan atribusi selengkapnya di laporan. Jaringan © OpenStreetMap
contributors (ODbL). https://www.openstreetmap.org/copyright
