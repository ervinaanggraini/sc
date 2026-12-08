"""Perbandingan jalur OSM. Jalankan dari direktori paket."""
from pathlib import Path
from access import extra_ways
from here_traffic import CLOSED_SPEED_KMH, apply_here_traffic
from collections import defaultdict
import os,csv,json,math,random,re,sys,time,itertools,heapq
import numpy as np
import networkx as nx
from scipy.spatial import cKDTree
W=Path(os.environ.get("BUS_DATA",str(Path(__file__).resolve().parent)))
stops=json.loads((W/'stops.json').read_text())
osm=json.loads((W/'osm2.json').read_text())
base={'motorway':60,'trunk':45,'primary':40,'secondary':35,'tertiary':30}
scenarios=['Dasar','Perlambatan arteri','Gangguan lokal','Survei Dishub parsial']
def dist(a,b):
 return math.hypot((a[0]-b[0])*110300,(a[1]-b[1])*111195)
def serial(obj):return json.dumps(obj,ensure_ascii=False,separators=(',',':'))
pos={};raw=nx.DiGraph();back=[];tol=[];tagged=0
aux=extra_ways(W)
base.update({'service':15,'unclassified':20,'residential':15,'busway':25})
for way in osm['elements']+aux:
 t=way['tags'];cls=t['highway'].split('_')[0]
 if cls not in base:continue
 access=next((t[k] for k in ['bus','psv','motor_vehicle','vehicle','access'] if k in t),'yes')
 if access in ['no','private','agricultural','forestry']:continue
 ids=way['nodes'];coords=[(p['lon'],p['lat']) for p in way['geometry']]
 one=t.get('oneway:bus',t.get('oneway','yes' if t.get('junction')=='roundabout' or t['highway']=='motorway' else 'no'))
 if one=='-1':coords.reverse();ids=list(reversed(ids));one='yes'
 speed=base[cls] if '_link' not in t['highway'] else 25
 limit=re.fullmatch(r'(\d+(?:\.\d+)?)\s*(?:km/h|kph)?',t.get('maxspeed',''))
 if limit and float(limit[1])>0:speed=min(speed,float(limit[1]));tagged+=1
 name=t.get('name',''); way_id=way['id']
 for u,v,a,b in zip(ids,ids[1:],coords,coords[1:]):
  if not all(112.585<=p[0]<=112.861 and -7.399<=p[1]<=-7.166 for p in (a,b)):continue
  length=dist(a,b)
  if length<0.01:continue
  pos[u]=a;pos[v]=b
  for src,dst in ([(u,v)] if one in ['1','true','yes'] else [(u,v),(v,u)]):
   if raw.has_edge(src,dst) and raw[src][dst]['l']<=length:continue
   raw.add_edge(src,dst,l=length,v=speed,cls=cls,name=name,wid=way_id,limit=float(limit[1]) if limit and float(limit[1])>0 else 200)
 back.append(coords)
raw=raw.subgraph(max(nx.strongly_connected_components(raw),key=len)).copy()
ids=list(raw);tree=cKDTree([(pos[i][0]*110300,pos[i][1]*111195) for i in ids])
anchors=set()
for st in stops.values():
 for s in st:
  d,idx=tree.query([s['lon']*110300,s['lat']*111195]);s['u']=ids[idx];s['snap']=round(d,1);anchors.add(s['u'])
# Pertahankan dua halte berurutan yang koordinat fisiknya berbeda.
for st in stops.values():
 for a,b in zip(st,st[1:]):
  if a['u']==b['u'] and dist((a['lon'],a['lat']),(b['lon'],b['lat']))>10:
   target=max((a,b),key=lambda s:s['snap']);old=target['u']
   ds,ix=tree.query([target['lon']*110300,target['lat']*111195],k=8)
   for dd,idx in zip(ds,ix):
    if ids[idx]!=old and dd<=100:
     target.update(u=ids[idx],snap=round(dd,1));anchors.add(ids[idx]);break
print('snap >150',[(k,s['name'],s['snap']) for k,ss in stops.items() for s in ss if s['snap']>150],flush=True)
# Pecah rantai simpul geometri di simpang, halte, perubahan atribut, dan ujung jalan.
neighbors={u:set(raw.successors(u))|set(raw.predecessors(u)) for u in raw}
for u,nei in neighbors.items():
 if len(nei)!=2 or len({a['wid'] for _,_,a in itertools.chain(raw.in_edges(u,data=True),raw.out_edges(u,data=True))})!=1:anchors.add(u)
G=nx.DiGraph()
for u in anchors:
 for v in raw.successors(u):
  path=[u,v];p=u
  while v not in anchors:
   nxt=[n for n in raw.successors(v) if n!=p]
   if len(nxt)!=1:break
   p,v=v,nxt[0];path.append(v)
  if v not in anchors or v==u:continue
  a=raw[path[0]][path[1]];length=sum(raw[x][y]['l'] for x,y in zip(path,path[1:]))
  if not G.has_edge(u,v) or length<G[u][v]['l']:
   G.add_edge(u,v,l=length,path=path,v=a['v'],cls=a['cls'],name=a['name'],wid=a['wid'],limit=a['limit'])
print('graph',len(raw),raw.number_of_edges(),len(G),G.number_of_edges(),flush=True)
here_stats=apply_here_traffic(
    G,
    pos,
    cache_dir=Path(os.environ.get('HERE_CACHE_DIR',str(W/'cache_here'))),
    slot_key=os.environ.get('HERE_SLOT_KEY') or None,
    traffic_file=os.environ.get('HERE_TRAFFIC_FILE') or None,
)
if os.environ.get('HERE_STATS_FILE'):
    Path(os.environ['HERE_STATS_FILE']).write_text(json.dumps(here_stats,ensure_ascii=False,indent=2),encoding='utf-8')
def edges(p):return zip(p,p[1:])
def cost(p,k):return sum(G[u][v][k] for u,v in edges(p))
def opt(u,v,k):return nx.shortest_path(G,u,v,weight=k)
def greedy(u,v):
 stack=[(u,None)];visited={u}
 while stack:
  n,ne=stack[-1]
  if n==v:return [s for s,_ in stack]
  if ne is None:
   ne=iter(sorted(G[n],key=lambda j:G[n][j]['t']+dist(pos[j],pos[v])/ (15/3.6)));stack[-1]=(n,ne)
  j=next(ne,None)
  if j is None:stack.pop()
  elif j not in visited:visited.add(j);stack.append((j,None))
 raise ValueError('Jalur tidak tersedia')
OUT=W
methods=['GA','GA Hybrid','Greedy','Greedy Hybrid']
def splice(parts):
    return list(itertools.chain.from_iterable(p[:-1] for p in parts))+parts[-1][-1:]
def erase_loops(path):
    out=[]; seen={}
    for u in path:
        if u in seen:
            while out[-1]!=u:del seen[out.pop()]
        else:
            seen[u]=len(out);out.append(u)
    return out
def window(path,frac,rng):
    span=max(1,min(len(path)-1,math.ceil((len(path)-1)*frac)))
    i=rng.randrange(len(path)-span)
    return i,i+span
def vns(initial,rng):
    """Tiga ukuran lingkungan; ganggu subjalur, perbaiki dengan Dijkstra."""
    best=initial;best_t=cost(best,'t');k=0
    for _ in range(24):
        if len(best)<3:break
        width=(.25,.5,.8)[k]
        i,j=window(best,width,rng)
        avoid=set(edges(best[i:j+1]))
        def shake_weight(u,v,a):return a['t']*(3 if (u,v) in avoid else 1)
        shook=erase_loops(best[:i]+nx.dijkstra_path(G,best[i],best[j],weight=shake_weight)+best[j+1:])
        i,j=window(shook,width,rng)
        candidate=erase_loops(shook[:i]+nx.dijkstra_path(G,shook[i],shook[j],weight='t')+shook[j+1:])
        value=cost(candidate,'t')
        if value<best_t-1e-8:best,best_t,k=candidate,value,0
        else:k=(k+1)%3
    return best
def candidates(ch,seed):
    pairs=list(edges(ch));rng=random.Random(seed)
    pool=[splice([opt(u,v,'l') for u,v in pairs])]
    for i in range(12):
        weights={}
        def weight(u,v,a):
            if (u,v) not in weights:weights[u,v]=a['l' if i<8 else 't']*rng.uniform(.35,3)
            return weights[u,v]
        p=splice([nx.dijkstra_path(G,u,v,weight=weight) for u,v in pairs])
        if p not in pool:pool.append(p)
    return pool
def evolve(original,chunks,seed,hybrid):
    rng=np.random.default_rng(seed);pools=[list(p) for p in original];n=len(pools);col=np.arange(n)
    costs=np.full((n,max(map(len,pools))+1),np.inf)
    for i,p in enumerate(pools):costs[i,:len(p)]=[cost(x,'t') for x in p]
    counts=np.array(list(map(len,pools)))
    def sample(rows):return (rng.random((rows,n))*counts).astype(int)
    pop=sample(60);history=[];no_gain=0;last=math.inf;improved=0
    for gen in range(151):
        f=costs[col,pop].sum(axis=1)
        elite=pop[np.argsort(f,kind='stable')[:2]].copy()
        best=float(f.min());history.append(best)
        no_gain=0 if best<last-1e-8 else no_gain+1;last=best
        if gen==150 or (hybrid and no_gain>=20):break
        def parent():
            ix=rng.integers(0,len(pop),(58,3));return pop[ix[np.arange(58),np.argmin(f[ix],axis=1)]]
        a,b=parent(),parent()
        child=np.where((rng.random((58,1))<.9)&(rng.random((58,n))<.5),b,a)
        child=np.where(rng.random((58,n))<.15,sample(58),child)
        if hybrid and (gen+1)%5==0:
            # Pilih satu gen elite bergilir, dimulai dari segmen berwaktu terpanjang.
            order=np.argsort(-costs[col,elite[0]],kind='stable')
            j=int(order[((gen+1)//5-1)%n]);ch=chunks[j]
            repaired=splice([nx.dijkstra_path(G,u,v,weight='t') for u,v in edges(ch)])
            t=cost(repaired,'t')
            if t<costs[j,elite[0,j]]-1e-8:
                if repaired not in pools[j]:
                    pools[j].append(repaired);costs[j,counts[j]]=t;counts[j]+=1
                elite[0,j]=pools[j].index(repaired);improved+=1
        pop=np.vstack((elite,child))
    return [pools[i][g] for i,g in enumerate(elite[0])],history,improved
edgelist=list(G.edges());ix={e:i for i,e in enumerate(edgelist)}
geometry_nodes=sorted({u for _,_,a in G.edges(data=True) for u in a['path']});node_ix={u:i for i,u in enumerate(geometry_nodes)}
def pack(p):return [ix[e] for e in edges(p)]
survey={'manyar':43.37,'nginden':43.19,'banyu urip':43.2725,'jemursari':43.795,'panjang jiwo':43.4825}
def speeds(a):
    road=re.sub(r'^(?:jalan |jl\. )?(?:raya )?','',a['name'].lower()).strip()
    s0=a['v']
    s1=max(CLOSED_SPEED_KMH,s0*.5) if a['cls'] in ['trunk','primary'] else s0
    s3=min(a['limit'],survey[road]) if road in survey else s0
    return [s0,s1,s3]
data={'methods':methods,'scenarios':scenarios,'base':osm['osm3s']['timestamp_osm_base'],'nodes':[[round(pos[u][0],7),round(pos[u][1],7)] for u in geometry_nodes], 'roads':[], 'routes':{}}
for u,v in edgelist:
    a=G[u][v];data['roads'].append([[node_ix[x] for x in a['path']],a['l'],*speeds(a),a['wid']])
summary=[];seedrows=[];perseg=[];timings=[];checks=[]
selected_routes = os.environ.get('BUS_ROUTES', ','.join(stops)).split(',')
for code,st in stops.items():
    if code not in selected_routes:continue
    route={'stops':st,'cases':[]};data['routes'][code]=route
    chunks=[[a['u'],b['u']] for a,b in zip(st,st[1:])]
    totals=defaultdict(float)
    for ch in chunks:
        for u,v in edges(ch):
            for a,b in edges(opt(u,v,'l')):
                e=G[a][b];totals[e['wid']]+=e['l']
    wid=max(totals,key=totals.get);route['wid']=wid;route['incident']=next((a['name'] for _,_,a in G.edges(data=True) if a['wid']==wid and a['name']),str(wid))
    for k,sc in enumerate(scenarios):
        for idx,(u,v) in enumerate(edgelist):
            geom,l,s0,s1,s3,w=data['roads'][idx]
            speed=max(CLOSED_SPEED_KMH,[s0,s1,min(s0,5) if w==wid else s0,s3][k])
            G[u][v]['t']=3.6*l/speed
        start_bank=time.perf_counter()
        banks=[candidates(ch,191+i) for i,ch in enumerate(chunks)]
        bank_seconds=time.perf_counter()-start_bank
        results=[];histories=[];chosen=[]
        for m in range(2):
            trials=[]
            for seed in range(1,6):
                start_solver=time.perf_counter()
                paths,h,im=evolve(banks,chunks,seed,m==1)
                timings.append([code,sc,methods[m],seed,bank_seconds+time.perf_counter()-start_solver,60*len(h),len(h)-1])
                seedrows.append([code,sc,methods[m],seed,h[-1]/60,len(h)-1,im]);trials.append((h[-1],seed,paths,h))
            _,bestseed,paths,h=min(trials,key=lambda x:(x[0],x[1]));results.append(paths);histories.append(h);chosen.append(bestseed)
        start_greedy=time.perf_counter()
        greed=[splice([greedy(u,v) for u,v in edges(ch)]) for ch in chunks]
        greedy_seconds=time.perf_counter()-start_greedy
        start_vns=time.perf_counter()
        hy=[vns(p,random.Random(2026+i*7)) for i,p in enumerate(greed)]
        timings.append([code,sc,methods[3],2026,greedy_seconds+time.perf_counter()-start_vns,None,None])
        timings.append([code,sc,methods[2],None,greedy_seconds,None,None])
        exact=[sum(nx.dijkstra_path_length(G,u,v,weight='t') for u,v in edges(ch)) for ch in chunks]
        results.extend([greed,hy]);packed=[]
        for m,paths in enumerate(results):
            for i,p in enumerate(paths):
                assert p[0]==chunks[i][0] and p[-1]==chunks[i][-1] and all(G.has_edge(*e) for e in edges(p))
                gap=cost(p,'t')-exact[i]
                assert gap>=-1e-6
                checks.append([code,sc,methods[m],i+1,exact[i],gap])
                perseg.append([code,sc,methods[m],i+1,st[i]['name'],st[i+1]['name'],cost(p,'l')/1000,cost(p,'t')/60])
            km=sum(cost(p,'l') for p in paths)/1000;t=sum(cost(p,'t') for p in paths)/60
            summary.append([code,sc,methods[m],km,t]);packed.append([pack(p) for p in paths])
        route['cases'].append({'paths':packed,'banks':[[pack(p) for p in bank] for bank in banks],'history':histories,'seeds':chosen})
    print('Selesai',code,flush=True)
for filename,header,rows in [('verifikasi','rute skenario metode segmen optimum_detik selisih_detik',checks),('komputasi','rute skenario metode seed detik evaluasi_populasi generasi',timings),('hasil_rute','rute skenario metode km menit',summary),('hasil_segmen','rute skenario metode segmen dari ke km menit',perseg),('hasil_seed','rute skenario metode seed menit generasi perbaikan_dijkstra_diterima',seedrows)]:
    with (OUT/(filename+'.csv')).open('w',newline='') as f:
        wr=csv.writer(f);wr.writerow(header.split());wr.writerows(rows)
(OUT/'data.json').write_text(serial(data))
