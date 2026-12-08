"""Gabungkan hasil tiap jam ke CSV harian dan siapkan input peta luring."""
from pathlib import Path
from datetime import date
import csv,json,shutil,sys
from per_jam import service_slots

root=Path(__file__).resolve().parent
day=date.fromisoformat(sys.argv[1])
folder=root/'historis'/day.isoformat()
records=[json.loads(p.read_text()) for p in sorted(folder.glob('[0-9][0-9][0-9][0-9].json'))]
if not records:raise RuntimeError('Tidak ada snapshot yang valid')
base=records[0]; main=folder/base['snapshot_id']
for name in ('osm2.json','terminal.osm','campus.osm','unesa.osm','hasil_rute.csv','hasil_segmen.csv','hasil_seed.csv','komputasi.csv','verifikasi.csv','data.json'):
    shutil.copy(main/name,root/name)
m={'slot_wib':base['slot_wib'],'ambil_wib':base['unduh_wib'],'basis_osm_utc':base['basis_osm_utc'],
   'rute_studi':base['rute'],'tanggal_studi':day.isoformat(),'metode_pengambilan':'rekonstruksi historis Overpass menurut waktu slot WIB','kecepatan_aktual_per_jam':None}
(root/'metadata.json').write_text(json.dumps(m,ensure_ascii=False,indent=2))
table={r['slot_wib']:r for r in records}
with (root/'jadwal_dan_status.csv').open('w',newline='') as f:
    out=csv.writer(f);out.writerow(['slot_wib','rute','status','snapshot_id','waktu_unduh_wib','basis_server_utc'])
    for time,routes in service_slots(day):
        rec=table.get(time.isoformat(),{})
        for code in routes:out.writerow([time.isoformat(),code,'tersedia' if rec else 'tidak tersedia',rec.get('snapshot_id',''),rec.get('unduh_wib',''),rec.get('basis_osm_utc','')])
with (root/'hasil_per_jam.csv').open('w',newline='') as f:
    out=csv.writer(f);out.writerow(['slot_wib','rute','skenario','metode','km','menit_model','snapshot_id'])
    for rec in records:
        with (folder/rec['snapshot_id']/'hasil_rute.csv').open() as src:
            for v in csv.DictReader(src):
                if v['rute'] in rec['rute']:out.writerow([rec['slot_wib'],v['rute'],v['skenario'],v['metode'],v['km'],v['menit'],rec['snapshot_id']])
(root/'slot_historis.json').write_text(json.dumps(records,ensure_ascii=False,indent=2))
