"""Bangun peta dan tabel lintasan dari keluaran model.py."""
from pathlib import Path
import csv
import json

folder = Path(__file__).resolve().parent
data = json.loads((folder / 'data.json').read_text())
meta = json.loads((folder / 'metadata.json').read_text())
data['capture'] = meta['slot_wib']
records = json.loads((folder/'slot_historis.json').read_text())
data['archive'] = {'slots': records, 'primary': records[0]['snapshot_id'], 'networks': {}}
for key in sorted({r['snapshot_id'] for r in records} - {records[0]['snapshot_id']}):
    path = folder/'historis'/meta['tanggal_studi']/key/'data.json'
    data['archive']['networks'][key] = json.loads(path.read_text())
summary = {'capture': data['capture'], 'base': data['base'], 'methods': data['methods'], 'routes': {}}
with (folder / 'hasil_rute.csv').open() as source:
    for row in csv.DictReader(source):
        cases = summary['routes'].setdefault(row['rute'], {})
        methods = cases.setdefault(row['skenario'], [None] * len(data['methods']))
        methods[data['methods'].index(row['metode'])] = {'km':float(row['km']), 'min':float(row['menit'])}
(folder / 'ringkasan_jam.json').write_text(json.dumps(summary, ensure_ascii=False))
with (folder / 'jalur_segmen.csv').open('w', newline='', encoding='utf-8') as out:
    writer = csv.writer(out)
    writer.writerow(['rute','skenario','metode','segmen','dari','ke','id_ruas_berarah'])
    for code, route in data['routes'].items():
        for scenario, case in zip(data['scenarios'], route['cases']):
            for method, legs in zip(data['methods'], case['paths']):
                for i, leg in enumerate(legs):
                    writer.writerow([code,scenario,method,i+1,route['stops'][i]['name'],
                                     route['stops'][i+1]['name'],' '.join(map(str,leg))])
with (folder / 'halte.csv').open('w', newline='', encoding='utf-8') as out:
    writer = csv.writer(out)
    writer.writerow(['rute','urutan','halte','lintang','bujur','simpul_osm','jarak_ke_simpul_m'])
    for code, route in data['routes'].items():
        for i, stop in enumerate(route['stops'],1):
            writer.writerow([code,i,stop['name'],stop['lat'],stop['lon'],stop['u'],stop['snap']])
template = (folder / 'template.html').read_text()
encoded = json.dumps(data, ensure_ascii=False, separators=(',',':')).replace('</','<\\/')
(folder / 'Peta_Rute_R1-R5.html').write_text(template.replace('__DATA__',encoded), encoding='utf-8')
