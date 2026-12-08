import xml.etree.ElementTree as E,json
from pathlib import Path
def extra_ways(folder):
 result={}
 for n in ('terminal','campus','unesa'):
  root=E.parse(folder/(n+'.osm'))
  nodes={int(p.get('id')):{'lat':float(p.get('lat')),'lon':float(p.get('lon'))} for p in root.findall('node')}
  busset=set()
  for r in root.findall('relation'):
   if any(t.get('k')=='route' and t.get('v')=='bus' for t in r.findall('tag')):busset.update(int(m.get('ref')) for m in r.findall('member') if m.get('type')=='way')
  for way in root.findall('way'):
   t={p.get('k'):p.get('v') for p in way.findall('tag')}
   wid=int(way.get('id'));cls=t.get('highway');name=t.get('name','')
   if cls not in ['service','busway','unclassified','residential']:continue
   if cls=='residential' and wid not in busset and name not in ['Jalan Sutorejo Barat','Jalan Pondok Dharmahusada Regency','Jalan Sutorejo Selatan']:continue
   if t.get('service') in ['driveway','parking_aisle','drive-through','alley'] and wid not in busset:continue
   ids=[int(x.get('ref')) for x in way.findall('nd')]
   if all(i in nodes for i in ids):result[wid]={'id':wid,'tags':t,'nodes':ids,'geometry':[nodes[i] for i in ids]}
 return list(result.values())
