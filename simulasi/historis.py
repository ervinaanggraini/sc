"""Rekonstruksi keanggotaan dan geometri jalan OSM pada slot WIB yang sudah berlalu."""
import csv, gzip, hashlib, json, os, shutil, subprocess, sys, time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET
from per_jam import BOX, WIB, service_slots

ROOT = Path(__file__).resolve().parent
URL = 'https://maps.mail.ru/osm/tools/overpass/api/interpreter'
def query_at(stamp):
    selections = []
    for bb in BOX.values():
        west,south,east,north = bb.split(',')
        selections.append(f'way["highway"~"^(service|busway|unclassified|residential)$"]({south},{west},{north},{east});')
    return (f'[out:json][timeout:100][date:"{stamp}"];'
            'way["highway"~"^(motorway|trunk|primary|secondary|tertiary)(_link)?$"](-7.39,112.59,-7.175,112.855)->.main;'
            '('+''.join(selections)+')->.local;rel(bw.local)["route"="bus"]->.buses;'
            '(.main;.local;);out body geom;.buses out body;')

def fetch_at(slot):
    stamp=slot.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    for attempt in range(3):
        query=query_at(stamp).replace('[timeout:100]',f'[timeout:{int(os.environ.get("OSM_TIMEOUT","100"))+attempt*5}]')
        req=Request(URL+'?'+urlencode({'data':query}))
        try:
            with urlopen(req,timeout=100) as response:
                raw=response.read()
                if response.headers.get('Content-Encoding')=='gzip':raw=gzip.decompress(raw)
            data=json.loads(raw)
            if data.get('remark') or not data.get('elements') or data['osm3s']['timestamp_osm_base']<stamp:
                raise ValueError(str(data.get('remark','snapshot belum tersedia')))
            if len(data['elements'])<1000:raise ValueError('respons jaringan terlalu kecil')
            return data
        except Exception:
            if attempt==2:raise
            time.sleep(3+attempt*5)

def split_network(data):
    # Canonical way order and only road-relevant attributes make equality reproducible.
    main=[]; local=[]; buses=set()
    for e in sorted(data['elements'],key=lambda f:(f['type'],f['id'])):
        if e['type']=='relation':
            buses.update(m['ref'] for m in e['members'] if m['type']=='way')
        elif e['type']=='way':
            t=e['tags']; item={'id':e['id'],'tags':t,'nodes':e['nodes'],'geometry':e['geometry']}
            (local if t['highway'] in ('service','busway','unclassified','residential') else main).append(item)
    xml=ET.Element('osm',version='0.6'); nodes={}
    for way in local:
        for n,p in zip(way['nodes'],way['geometry']):nodes[n]=p
    for n,g in sorted(nodes.items()):ET.SubElement(xml,'node',id=str(n),lon=str(g['lon']),lat=str(g['lat']))
    for way in local:
        e=ET.SubElement(xml,'way',id=str(way['id']))
        for n in way['nodes']:ET.SubElement(e,'nd',ref=str(n))
        for k,v in sorted(way['tags'].items()):ET.SubElement(e,'tag',k=k,v=v)
    relation=ET.SubElement(xml,'relation');ET.SubElement(relation,'tag',k='route',v='bus')
    local_ids={w['id'] for w in local}
    for wid in sorted(buses & local_ids):ET.SubElement(relation,'member',type='way',ref=str(wid))
    return main,ET.tostring(xml,encoding='utf-8')
def run(day):
    dest=ROOT/'historis'/day.isoformat();dest.mkdir(parents=True,exist_ok=True)
    for slot,active in service_slots(day):
        only=os.environ.get('OSM_SLOTS')
        if only and slot.strftime('%H%M') not in only.split(','):continue
        if slot>datetime.now(WIB):continue
        ref=slot.strftime('%H%M');record=dest/(ref+'.json')
        if record.is_file():continue
        try:
            raw=fetch_at(slot); main,local=split_network(raw)
            key=hashlib.sha256(json.dumps(main,sort_keys=True).encode()+local).hexdigest()
            folder=dest/key
            if not (folder/'hasil_rute.csv').is_file():
                folder.mkdir(exist_ok=True)
                mainfile={'osm3s':raw['osm3s'],'elements':main}
                (folder/'osm2.json').write_text(json.dumps(mainfile,separators=(',',':')))
                (folder/'terminal.osm').write_bytes(local)
                for f in ('campus.osm','unesa.osm'):(folder/f).write_text('<osm version="0.6"/>')
                shutil.copyfile(ROOT/'stops.json',folder/'stops.json')
                subprocess.run([sys.executable,str(ROOT/'model.py')],env={**os.environ,'BUS_DATA':str(folder)},check=True)
            rec={'slot_wib':slot.isoformat(),'unduh_wib':datetime.now(WIB).isoformat(timespec='seconds'),'basis_osm_utc':raw['osm3s']['timestamp_osm_base'],'rute':active,'snapshot_id':key}
            record.write_text(json.dumps(rec,indent=2))
            print(ref,key[:10],len(main),flush=True)
        except Exception as exc:print('Gagal',ref,str(exc),flush=True)
if __name__=='__main__':run(date.fromisoformat(sys.argv[1]))
