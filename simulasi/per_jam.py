"""Ambil snapshot OSM pada slot WIB dan bangun kembali perbandingan untuk snapshot itu."""
import argparse,csv,json,os,shutil,subprocess,sys,tempfile,time
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
import xml.etree.ElementTree as ET
from here_traffic import SURABAYA_BBOX, fetch_here_traffic
W=Path(__file__).resolve().parent
WIB=timezone(timedelta(hours=7))
QUERY='[out:json][timeout:40];way["highway"~"^(motorway|trunk|primary|secondary|tertiary)(_link)?$"](-7.39,112.59,-7.175,112.855);out body geom;'
BOX={'terminal':'112.721,-7.355,112.733,-7.343','campus':'112.783,-7.274,112.795,-7.263','unesa':'112.670,-7.303,112.681,-7.293'}
END={'R1':1260,'R2':1320,'R3':1260,'R4':1260,'R5':1260}
def service_slots(day):
 start=datetime.combine(day,datetime.min.time(),WIB)
 clocks={k:set(range(330,end,60))|{end} for k,end in END.items()}
 return [(start+timedelta(minutes=m),[k for k in END if m in clocks[k]]) for m in sorted(set.union(*clocks.values()))]
def fetch(args,target):
 subprocess.run(['curl','--fail','--silent','--show-error','--location','--retry','1','--max-time','90',*args,'-o',str(target)],check=True)
def run(root,slot,active):
 key=slot.strftime('%Y-%m-%d_%H%M');final=root/key
 if (final/'peta.html').is_file():return
 now=datetime.now(WIB);root.mkdir(exist_ok=True,parents=True)
 with tempfile.TemporaryDirectory(dir=root,prefix='.ambil-') as tmp:
  directory=Path(tmp);error=None
  for url in ['https://maps.mail.ru/osm/tools/overpass/api/interpreter','https://overpass.private.coffee/api/interpreter']:
   try:
    fetch(['-G',url,'--data-urlencode','data='+QUERY],directory/'osm2.json')
    payload=json.loads((directory/'osm2.json').read_text());assert payload.get('elements') and not payload.get('remark')
    stamp=datetime.fromisoformat(payload['osm3s']['timestamp_osm_base'].replace('Z','+00:00'))
    if (now-stamp).total_seconds()>86400:raise ValueError('Basis server lebih lama dari satu hari')
    break
   except (ValueError,AssertionError,subprocess.SubprocessError) as exc:error=exc
  else:raise RuntimeError('Jaringan utama gagal diambil') from error
  for n,bb in BOX.items():
   dest=directory/(n+'.osm');fetch(['https://api.openstreetmap.org/api/0.6/map?bbox='+bb],dest)
   if ET.parse(dest).find('way') is None:raise ValueError('Respons OSM tidak memuat jalan untuk '+n)
  catalog=json.loads((W/'stops.json').read_text())
  (directory/'stops.json').write_text(json.dumps(catalog,ensure_ascii=False))
  here_cache_dir=root/'cache_here'
  here_slot_key=slot.strftime('%Y-%m-%d_%H')
  here_payload,here_source=fetch_here_traffic(bbox=SURABAYA_BBOX,cache_dir=here_cache_dir,slot_key=here_slot_key,timestamp=slot)
  model_env={**os.environ,'BUS_DATA':str(directory),'BUS_ROUTES':','.join(active),'HERE_CACHE_DIR':str(here_cache_dir),'HERE_SLOT_KEY':here_slot_key,'HERE_STATS_FILE':str(directory/'here_stats.json')}
  if here_payload is not None:
   here_file=directory/'here_traffic.json'
   here_file.write_text(json.dumps(here_payload,ensure_ascii=False,separators=(',',':')),encoding='utf8')
   model_env['HERE_TRAFFIC_FILE']=str(here_file)
  else:
   model_env['HERE_SKIP_FETCH']='1'
  subprocess.run([sys.executable,str(W/'model.py')],env=model_env,check=True)
  d=json.loads((directory/'data.json').read_text());d['capture']=now.isoformat(timespec='seconds')
  page=(W/'template.html').read_text().replace('__DATA__',json.dumps(d,ensure_ascii=False,separators=(',',':')).replace('</','<\\/'))
  (directory/'peta.html').write_text(page,encoding='utf8')
  here_meta=None
  here_stats_path=directory/'here_stats.json'
  if here_stats_path.is_file():
   hs=json.loads(here_stats_path.read_text(encoding='utf8'))
   if hs.get('active'):
    here_meta={'sumber':'HERE Traffic API v7','mode':here_source,'source_updated':hs.get('source_updated'),'segmen_here':hs.get('here_results'),'edge_diperbarui':hs.get('updated_edges'),'total_edge':hs.get('total_edges'),'persen_diperbarui':hs.get('updated_pct'),'rata_rata_km_jam':hs.get('avg_speed_kmh')}
  meta={'slot_wib':slot.isoformat(),'ambil_wib':d['capture'],'basis_osm_utc':d['base'],'rute_studi':active,'kecepatan_aktual_per_jam':here_meta}
  summary={'capture':d['capture'],'base':d['base'],'methods':d['methods'],'routes':{}}
  with (directory/'hasil_rute.csv').open() as f:
   for row in csv.DictReader(f):
    if row['rute'] not in active:continue
    scenario=summary['routes'].setdefault(row['rute'],{}).setdefault(row['skenario'],[None]*len(d['methods']))
    scenario[d['methods'].index(row['metode'])]={'min':float(row['menit']),'km':float(row['km'])}
  (directory/'ringkasan_jam.json').write_text(json.dumps(summary,ensure_ascii=False))
  (directory/'metadata.json').write_text(json.dumps(meta,indent=2))
  try:directory.rename(final)
  except OSError:
   if not (final/'peta.html').is_file():raise
 print('Tersimpan',final,flush=True)
def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--tanggal',type=date.fromisoformat);p.add_argument('--sekarang',action='store_true');p.add_argument('--daftar',action='store_true');p.add_argument('--output',type=Path,default=W/'arsip')
 a=p.parse_args();now=datetime.now(WIB);day=a.tanggal or now.date();slots=service_slots(day)
 if a.daftar:
  for t,active in slots:print(t.isoformat(),','.join(active))
  return
 if a.sekarang:
  # Snapshot manual memakai waktu sebenarnya, terpisah dari seri terjadwal.
  active=[k for k,end in END.items() if 330<=now.hour*60+now.minute<=end]
  if active:run(a.output/'manual',now,active)
  else:print('Di luar jendela studi.')
  return
 for slot,active in slots:
  delay=(slot-datetime.now(WIB)).total_seconds()
  if delay<-180:continue
  if delay>0:time.sleep(delay)
  try:run(a.output,slot,active)
  except Exception as exc:print('Gagal',slot.isoformat(),str(exc),file=sys.stderr,flush=True)
if __name__=='__main__':main()
