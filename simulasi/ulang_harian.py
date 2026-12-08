"""Hitung ulang semua jaringan dari arsip lokal, lalu bangun tabel dan peta."""
import json,os,subprocess,sys
from pathlib import Path
root=Path(__file__).resolve().parent
date=json.loads((root/'metadata.json').read_text())['tanggal_studi']
records=json.loads((root/'slot_historis.json').read_text())
for key in sorted({r['snapshot_id'] for r in records}):
    folder=root/'historis'/date/key
    subprocess.run([sys.executable,str(root/'model.py')],env={**os.environ,'BUS_DATA':str(folder)},check=True)
subprocess.run([sys.executable,str(root/'siapkan_harian.py'),date],check=True)
subprocess.run([sys.executable,str(root/'ekspor.py')],check=True)
