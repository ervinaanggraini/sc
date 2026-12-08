'use strict';
const $=id=>document.getElementById(id);
const principal=JSON.parse($('data').textContent);let D=principal;const names=D.methods,keys=['ga','ex','gr','ok'],short=['GA','GA+','GR','GR+'];
const labels={R1:'Suroboyo Bus R1',R2:'Trans Semanggi R2',R4:'Suroboyo Bus R4',R5:'Suroboyo Bus R5',R3:'Trans Semanggi R3'};
const definitions=['Optimasi populasi jalur dengan seleksi, crossover, dan mutasi.','GA dengan perbaikan gen elite menggunakan Dijkstra berbobot waktu.','Pilihan ruas lokal berdasarkan waktu dan jarak ke tujuan, dengan backtracking.','Jalur awal Greedy diperbaiki dengan variable neighborhood search (VNS) dan Dijkstra.'];
const hints=['Asumsi kelas jalan','Simulasi 50%','Simulasi satu ruas','Data historis'];
const nf=(v,d=1)=>v.toLocaleString('id-ID',{minimumFractionDigits:d,maximumFractionDigits:d});
const fmtT=s=>{s=Math.max(0,Math.round(s));return Math.floor(s/3600)+':'+String(Math.floor(s/60)%60).padStart(2,'0')+':'+String(s%60).padStart(2,'0')};
const cv=$('map'),ctx=cv.getContext('2d'),base=document.createElement('canvas'),bc=base.getContext('2d');
const selected=new Set([0,1,2,3]);const active=()=>names.map((_,i)=>i).filter(i=>selected.has(i));
const cos=Math.cos(-7.27*Math.PI/180);let px=D.nodes.map(p=>p[0]*cos),py=D.nodes.map(p=>-p[1]);
let W=0,H=0,dpr=1,zoom=1000,cx=0,cy=0,route,scenario=0,run,paths,stats,focus=null;
let T=0,playing=false,last=0,af=0,live=null,manual=null,drawRoads=true,drawStops=true,drawTraffic=true,colors={};
function palette(){const cs=getComputedStyle(document.documentElement);for(const k of [...keys,'ink','panel','muted','road','map','padat','macet','line'])colors[k]=cs.getPropertyValue('--'+k).trim()}
const X=n=>(px[n]-cx)*zoom+W/2,Y=n=>(py[n]-cy)*zoom+H/2;
const secs=id=>{const e=D.roads[id];return 3.6*e[1]/(scenario===0?e[2]:scenario===1?e[3]:scenario===2?(e[5]===route.wid?Math.min(5,e[2]):e[2]):e[4])};
const pathTime=p=>p.reduce((a,id)=>a+secs(id),0);
function trip(legs){const cum=[0],nodes=[],segments=[];let time=0,meters=0;
 for(const leg of legs){const start=time,dist=meters,begin=nodes.length?nodes.length-1:0;
  for(const id of leg){const e=D.roads[id],geo=e[0],duration=secs(id),lens=[];let sum=0;
   for(let j=1;j<geo.length;j++){const a=geo[j-1],b=geo[j],l=Math.hypot(px[a]-px[b],py[a]-py[b]);lens.push(l);sum+=l}
   if(!nodes.length)nodes.push(geo[0]);let partial=0;for(let j=1;j<geo.length;j++){partial+=lens[j-1];nodes.push(geo[j]);cum.push(time+duration*(j===geo.length-1?1:partial/sum))}
   time+=duration;meters+=e[1];
  }segments.push({begin,end:nodes.length-1,seconds:time-start,meters:meters-dist,finish:time})}
 return {nodes,cum,time,meters,segments};
}
const longest=()=>Math.max(...active().map(i=>stats[i].time));
function position(m){const q=stats[m],a=q.nodes,c=q.cum;let left=0,right=c.length-1;
 while(left+1<right){const mid=(left+right)>>1;if(c[mid]<=T)left=mid;else right=mid}
 const t=Math.max(0,Math.min(1,(T-c[left])/(c[right]-c[left]||1)));
 return [X(a[left])+(X(a[right])-X(a[left]))*t,Y(a[left])+(Y(a[right])-Y(a[left]))*t,left]}
function stroke(g,nodes,color,width,dash=[]){if(nodes.length<2)return;g.beginPath();g.moveTo(X(nodes[0]),Y(nodes[0]));for(let i=1;i<nodes.length;i++)g.lineTo(X(nodes[i]),Y(nodes[i]));g.strokeStyle=color;g.lineWidth=width;g.setLineDash(dash);g.stroke();g.setLineDash([])}
function background(){base.width=W*dpr;base.height=H*dpr;bc.setTransform(dpr,0,0,dpr,0,0);bc.fillStyle=colors.map;bc.fillRect(0,0,W,H);bc.lineJoin='round';bc.lineCap='round';
 if(drawRoads||drawTraffic)for(const e of D.roads){const slow=scenario===1&&e[3]<e[2],incident=scenario===2&&e[5]===route.wid;
 if(drawTraffic&&(slow||incident))stroke(bc,e[0],incident?colors.macet:colors.padat,1.7);else if(drawRoads)stroke(bc,e[0],colors.road,1)}
 const ms=active();ms.forEach((m,j)=>stroke(bc,stats[m].nodes,colors[keys[m]],2+2.3*(ms.length-1-j)));
 if(drawStops){for(const s of route.stops){const x=(s.lon*cos-cx)*zoom+W/2,y=(-s.lat-cy)*zoom+H/2;bc.beginPath();bc.arc(x,y,3,0,2*Math.PI);bc.fillStyle=colors.panel;bc.fill();bc.strokeStyle=colors.ink;bc.lineWidth=1;bc.stroke()}}
}
function frame(){ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,W,H);ctx.drawImage(base,0,0,W,H);
 const ms=active(),locs=ms.map(position),placed=[];
 // Pisahkan label yang bertumpuk dan hubungkan ke koordinat kendaraan sebenarnya.
 for(let j=0;j<ms.length;j++){const m=ms[j],[x,y]=locs[j];let xx=x,yy=y;
  if(locs.some((p,k)=>k!==j&&Math.hypot(x-p[0],y-p[1])<29)){const angle=-Math.PI*.75+j*2*Math.PI/ms.length;xx+=22*Math.cos(angle);yy+=22*Math.sin(angle)}
  ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(xx,yy);ctx.strokeStyle=colors[keys[m]];ctx.lineWidth=1.5;ctx.stroke();placed.push([m,xx,yy])}
 for(const [m,x,y] of placed){ctx.beginPath();ctx.arc(x,y,10,0,7);ctx.fillStyle=colors[keys[m]];ctx.fill();ctx.strokeStyle=colors.panel;ctx.lineWidth=2;ctx.stroke();ctx.fillStyle='#fff';ctx.font='bold 9px sans-serif';ctx.textAlign='center';ctx.textBaseline='middle';ctx.fillText(short[m],x,y)}
 $('clock').textContent=fmtT(T);$('scrub').value=Math.round(T/longest()*1000);
 for(const m of ms){const q=stats[m],finished=T>=q.time-1e-6;$('bar'+m).style.width=Math.min(100,T/q.time*100)+'%';$('t'+m).textContent=finished?'Tiba '+fmtT(q.time):fmtT(T)}
 const arrived=ms.filter(m=>T>=stats[m].time-1e-6).length;
 $('status').textContent=T===0?'Siap berangkat dari '+route.stops[0].name+'.':arrived===ms.length?'Semua kendaraan telah tiba di '+route.stops.at(-1).name+'.':arrived+' dari '+ms.length+' kendaraan tiba.';
}
function fit(i=null){focus=i;if(!W||!H)return;let l=Infinity,r=-Infinity,t=Infinity,b=-Infinity;
 for(const m of active()){const q=stats[m],s=i===null?null:q.segments[i],a=s?q.nodes.slice(s.begin,s.end+1):q.nodes;
 for(const n of a){l=Math.min(l,px[n]);r=Math.max(r,px[n]);t=Math.min(t,py[n]);b=Math.max(b,py[n])}}
 cx=(l+r)/2;cy=(t+b)/2;zoom=Math.max(100,Math.min((W-90)/Math.max(.001,r-l),(H-115)/Math.max(.001,b-t)));background();frame()}
function resize(){const rect=cv.getBoundingClientRect();W=Math.max(1,rect.width);H=Math.max(1,rect.height);dpr=Math.min(devicePixelRatio||1,2);cv.width=W*dpr;cv.height=H*dpr;fit(focus);convergence()}
function pause(){playing=false;cancelAnimationFrame(af);$('play').textContent='Putar'}
function tick(now){if(!playing)return;T=Math.min(longest(),T+(now-last)*Number($('speed').value)/1000);last=now;frame();if(T>=longest()){pause();return}af=requestAnimationFrame(tick)}
function start(){if(playing){pause();return}if(T>=longest())T=0;playing=true;last=performance.now();$('play').textContent='Jeda';af=requestAnimationFrame(tick)}
function convergence(){const canvas=$('conv'),g=canvas.getContext('2d'),w=canvas.clientWidth,h=56;canvas.width=w*dpr;canvas.height=h*dpr;g.scale(dpr,dpr);
 const traces=[manual?.history||run.history[0],run.history[1]],shown=[0,1].filter(m=>selected.has(m));if(!shown.length){$('convnote').textContent='Pilih GA atau GA Hybrid untuk melihat konvergensinya.';return}
 const flat=shown.flatMap(m=>traces[m]),lo=Math.min(...flat),hi=Math.max(...flat),n=Math.max(1,...shown.map(m=>traces[m].length-1));
 for(const m of shown){g.beginPath();traces[m].forEach((v,i)=>{const x=3+(w-6)*i/n,y=h-5-(h-12)*(v-lo)/(hi-lo||1);i?g.lineTo(x,y):g.moveTo(x,y)});g.strokeStyle=colors[keys[m]];g.lineWidth=2;g.stroke()}
 $('convnote').textContent=shown.map(m=>names[m]+' · '+(traces[m].length-1)+' generasi · seed '+(m===0&&manual?manual.seed:run.seeds[m])).join(' / ')}
function segments(){const ms=active(),head=$('seghead'),tb=$('segs');head.replaceChildren();for(const str of ['Segmen',...ms.map(m=>short[m])])head.append(Object.assign(document.createElement('th'),{textContent:str}));tb.replaceChildren();
 route.stops.slice(1).forEach((s,i)=>{const sig=ms.map(m=>paths[m][i].join(',')),different=new Set(sig).size>1;if($('onlych').checked&&!different)return;
 const tr=tb.insertRow();tr.tabIndex=0;tr.className='seg-row'+(different?' ch':'')+(i===focus?' on':'');tr.insertCell().textContent=route.stops[i].name+' → '+s.name;
 ms.forEach(m=>tr.insertCell().textContent=nf(stats[m].segments[i].seconds,0));tr.onclick=()=>{fit(i);segments()};tr.onkeydown=e=>{if(e.key==='Enter')tr.click()};});
 if(!tb.rows.length){const cell=tb.insertRow().insertCell();cell.colSpan=ms.length+1;cell.textContent='Lintasan metode terpilih sama pada seluruh segmen.'}}
function panel(){const ms=active();$('race').innerHTML=ms.map(m=>'<div class="lane"><span>'+names[m]+'</span><div class="bar"><i id="bar'+m+'" style="background:var(--'+keys[m]+')"></i></div><span class="t" id="t'+m+'"></span></div>').join('');
 $('cmp').innerHTML=ms.map(m=>'<article class="card"><h3><i class="sw" style="background:var(--'+keys[m]+')"></i>'+names[m]+'</h3><div class="num">'+nf(stats[m].time/60)+' <small>mnt</small></div><div class="kv">'+nf(stats[m].meters/1000,2)+' km</div></article>').join('');
 $('legend').innerHTML=ms.map(m=>'<span><i class="sw" style="background:var(--'+keys[m]+')"></i>'+short[m]+' · '+names[m]+'</span>').join('');
 const fastest=Math.min(...ms.map(m=>stats[m].time));$('gain').textContent='Waktu terendah pilihan ini: '+ms.filter(m=>stats[m].time-fastest<.05).map(m=>names[m]).join(', ')+'.';
 $('methodCount').textContent=ms.length+' metode dipilih';for(const cb of $('methods').querySelectorAll('input')){cb.checked=selected.has(+cb.value);cb.disabled=cb.checked&&ms.length===2}
 segments();convergence();renderHours()}
function setNetwork(){
 const selector=$('hourSlot'),archive=principal.archive,code=$('route').value;
 if(!archive){selector.hidden=true;$('hourNote').textContent='Snapshot jaringan OSM.';return}
 const available=archive.slots.filter(s=>s.rute.includes(code)),previous=selector.value;
 selector.replaceChildren(...available.map(s=>new Option(s.slot_wib.slice(11,16),s.slot_wib)));
 selector.value=available.some(s=>s.slot_wib===previous)?previous:available[0].slot_wib;
 const slot=available.find(s=>s.slot_wib===selector.value);
 const next=slot.snapshot_id===archive.primary?principal:archive.networks[slot.snapshot_id];
 if(D!==next){D=next;px=D.nodes.map(p=>p[0]*cos);py=D.nodes.map(p=>-p[1])}
 $('hourNote').textContent=slot.slot_wib.slice(0,10)+' · kondisi jalan dari arsip OSM. Kecepatan mengikuti skenario.';
}
$('hourSlot').onchange=load;
function load(){setNetwork();pause();stopGA();manual=null;T=0;focus=null;route=D.routes[$('route').value];run=route.cases[scenario];paths=run.paths.slice();stats=paths.map(trip);
 $('live').textContent='Hasil tersimpan dari lima seed tersedia. Eksperimen di browser dapat diulang dengan parameter di bawah.';
 $('scdesc').textContent=['Kecepatan dasar mengikuti kelas jalan dan batas kecepatan numerik.','Simulasi: kecepatan primary dan trunk beserta penghubungnya diturunkan 50%.','Simulasi: kecepatan di '+route.incident+' dibatasi 5 km/jam.','Kecepatan survei historis untuk lima nama jalan; ruas lain memakai kondisi dasar.'][scenario];
 for(const b of $('scen').children)b.setAttribute('aria-pressed',+b.dataset.s===scenario);
 $('service').textContent=($('route').value==='R3'?'Jendela studi historis WIB 05.30–':'Jendela studi WIB 05.30–')+($('route').value==='R2'?'22.00':'21.00')+'. Basis OSM '+D.base.slice(0,10)+'. Waktu perjalanan merupakan estimasi model.';panel();fit()}
function randomSource(seed){let a=seed|0;return ()=>{a=(a+0x6D2B79F5)|0;let t=Math.imul(a^a>>>15,1|a);t=t+Math.imul(t^t>>>7,61|t)^t;return ((t^t>>>14)>>>0)/4294967296}}
function initGA(){const seed=+$('p_seed').value,rnd=randomSource(seed),pool=run.banks,P=+$('p_pop').value;
 const costs=pool.map(bank=>bank.map(pathTime)),gene=i=>Math.floor(rnd()*pool[i].length),fit=c=>c.reduce((s,id,i)=>s+costs[i][id],0);
 return {seed,rnd,pool,P,fit,gene,pop:Array.from({length:P},()=>pool.map((_,i)=>gene(i))),gen:0,history:[],best:Infinity,pm:+$('p_pm').value,max:+$('p_gen').value}}
function stepGA(g){const f=g.pop.map(g.fit),order=f.map((_,i)=>i).sort((a,b)=>f[a]-f[b]);const best=f[order[0]];
 if(best<g.best){g.best=best;g.chrom=g.pop[order[0]].slice()}g.history.push(g.best);
 if(g.gen>=g.max)return false;
 function select(){let winner=Math.floor(g.rnd()*g.P);for(let k=1;k<3;k++){const z=Math.floor(g.rnd()*g.P);if(f[z]<f[winner])winner=z}return g.pop[winner]}
 const next=order.slice(0,2).map(i=>g.pop[i].slice());
 while(next.length<g.P){const a=select(),b=select(),cross=g.rnd()<.90;
  next.push(a.map((v,i)=>g.rnd()<g.pm?g.gene(i):cross&&g.rnd()<.5?b[i]:v))}
 g.pop=next;g.gen++;return true}
function stopGA(){if(live)clearTimeout(live.timer);live=null;$('garun').textContent='Jalankan GA'}
function runGA(){if(live){stopGA();$('live').textContent='Eksperimen GA dijeda. Hasil generasi terakhir ditampilkan.';return}
 pause();T=0;const g=initGA();live=g;$('garun').textContent='Hentikan GA';
 function advance(){if(live!==g)return;const more=stepGA(g);manual=g;paths[0]=g.chrom.map((id,i)=>g.pool[i][id]);stats[0]=trip(paths[0]);panel();background();frame();
 $('live').textContent='GA di browser · generasi '+(g.history.length-1)+' · '+nf(g.best/60,2)+' menit. '+(more?'':'Selesai.');if(more)g.timer=setTimeout(advance,+$('p_delay').value);else stopGA()}
 advance()}
$('garun').onclick=runGA;$('gareset').onclick=load;$('gacode').textContent=[initGA,stepGA].map(f=>f.toString()).join('\n\n');
for(const k of ['pop','gen','pm','delay']){const a=$('p_'+k);a.oninput=()=>$('o_'+k).textContent=a.value+(k==='delay'?' ms':'');a.oninput()}
for(const code of Object.keys(D.routes))$('route').add(new Option(labels[code],code));$('route').onchange=load;
D.scenarios.forEach((s,i)=>{const b=document.createElement('button');b.type='button';b.dataset.s=i;b.textContent=s;const small=document.createElement('small');small.textContent=hints[i];b.append(small);b.onclick=()=>{scenario=i;load()};$('scen').append(b)});
for(const [i,n] of names.entries()){
 const label=document.createElement('label');label.title=definitions[i];label.innerHTML='<input type="checkbox" checked value="'+i+'"><i class="sw" style="background:var(--'+keys[i]+')"></i>'+n;
 const cb=label.firstChild;cb.onchange=()=>{if(cb.checked)selected.add(i);else if(selected.size>2)selected.delete(i);pause();T=0;focus=null;panel();fit()};$('methods').append(label)}
for(const [v,n] of [[30,'×30'],[60,'×60'],[120,'×120'],[240,'×240'],[600,'×600']])$('speed').add(new Option(n,v));$('speed').value='120';
$('play').onclick=()=>{if(live){stopGA();$('live').textContent='Pemutaran memakai generasi terakhir GA di browser.'}start()};$('reset').onclick=()=>{pause();T=0;frame()};
$('scrub').oninput=()=>{pause();T=longest()*Number($('scrub').value)/1000;frame()};
$('onlych').onchange=segments;
function zoomAt(f,x,y){const wx=cx+(x-W/2)/zoom,wy=cy+(y-H/2)/zoom;zoom=Math.max(100,Math.min(8e6,zoom*f));cx=wx-(x-W/2)/zoom;cy=wy-(y-H/2)/zoom;background();frame()}
$('zin').onclick=()=>zoomAt(1.5,W/2,H/2);$('zout').onclick=()=>zoomAt(1/1.5,W/2,H/2);$('fit').onclick=()=>{fit();segments()};
const state=new Map();const dist2=(a,b)=>Math.hypot(a[0]-b[0],a[1]-b[1]);
cv.onpointerdown=e=>{state.set(e.pointerId,[e.offsetX,e.offsetY]);cv.setPointerCapture(e.pointerId);cv.classList.add('drag');$('tip').hidden=true};
cv.onpointermove=e=>{const p=[e.offsetX,e.offsetY],last=state.get(e.pointerId);if(last){
 if(state.size===2){const other=[...state].find(x=>x[0]!==e.pointerId)[1];const a=dist2(last,other);if(a>0)zoomAt(dist2(p,other)/a,(p[0]+other[0])/2,(p[1]+other[1])/2)}
 else{cx-=(p[0]-last[0])/zoom;cy-=(p[1]-last[1])/zoom;background();frame()}state.set(e.pointerId,p);return}
 const hit=drawStops&&route.stops.find(s=>Math.hypot((s.lon*cos-cx)*zoom+W/2-p[0],(-s.lat-cy)*zoom+H/2-p[1])<9);
 $('tip').hidden=!hit;if(hit){$('tip').textContent=hit.name;$('tip').style.left=Math.max(0,Math.min(W-170,p[0]))+'px';$('tip').style.top=Math.max(0,Math.min(H-50,p[1]))+'px'}};
cv.onpointerup=cv.onpointercancel=e=>{state.delete(e.pointerId);if(!state.size)cv.classList.remove('drag')};cv.onpointerleave=()=>$('tip').hidden=true;
cv.addEventListener('wheel',e=>{e.preventDefault();zoomAt(e.deltaY<0?1.14:1/1.14,e.offsetX,e.offsetY)},{passive:false});
for(const [n,fn] of [['Jaringan jalan',v=>drawRoads=v],['Halte',v=>drawStops=v],['Ruas diperlambat dalam simulasi',v=>drawTraffic=v]]){
 const l=document.createElement('label'),c=document.createElement('input');c.type='checkbox';c.checked=true;c.onchange=()=>{fn(c.checked);background();frame()};l.append(c,n);$('layers').append(l)}

const archivedHours=new Map();
function renderHours(){
 const code=$('route').value,ms=active(),head=$('hourHead'),body=$('hourRows');
 $('hoursInfo').textContent=(code==='R3'?'Slot studi koridor historis ':'Slot ')+labels[code]+': tiap jam mulai 05.30 sampai '+(code==='R2'?'21.30, lalu 22.00':'20.30, lalu 21.00')+' WIB. OSM memperbarui jaringan jalan. Kecepatan aktual per jam belum tersedia.';
 head.replaceChildren();body.replaceChildren();for(const s of ['Waktu WIB',...ms.map(i=>short[i]+' (mnt)')])head.append(Object.assign(document.createElement('th'),{textContent:s}));
 const rows=new Map();
 if(principal.archive){
  for(const slot of principal.archive.slots){
   if(!slot.rute.includes(code))continue;
   const network=slot.snapshot_id===principal.archive.primary?principal:principal.archive.networks[slot.snapshot_id];
   const rr=network.routes[code],legs=rr.cases[scenario].paths;
   const v=legs.map(trip=>({min:trip.flat().reduce((sum,id)=>{const e=network.roads[id],speed=[e[2],e[3],e[5]===rr.wid?Math.min(5,e[2]):e[2],e[4]][scenario];return sum+3.6*e[1]/speed},0)/60}));
   rows.set(slot.slot_wib,{routes:{[code]:{[D.scenarios[scenario]]:v}}})
  }
 }else if(D.capture)rows.set(D.capture,null);
 for(const [key,value] of archivedHours)rows.set(key,value);
 for(const key of [...rows.keys()].sort((a,b)=>Date.parse(a)-Date.parse(b))){const rec=rows.get(key),v=rec?rec.routes[code]?.[D.scenarios[scenario]]:run.paths.map(legs=>({min:legs.reduce((s,p)=>s+pathTime(p),0)/60}));if(!v)continue;
 const tr=body.insertRow();tr.insertCell().textContent=new Date(key).toLocaleString('id-ID',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit',timeZone:'Asia/Jakarta'});for(const m of ms)tr.insertCell().textContent=nf(v[m].min,2)}
}
$('hourInput').onchange=async e=>{let ok=0,bad=0;for(const f of e.target.files){try{const v=JSON.parse(await f.text());if(JSON.stringify(v.methods)!==JSON.stringify(names)||!Number.isFinite(Date.parse(v.capture))||!v.routes||!Object.keys(v.routes).length)throw Error();for(const sc of Object.values(v.routes))for(const key of D.scenarios){if(sc[key]?.length!==4||!sc[key].every(o=>Number.isFinite(o.min)&&o.min>=0))throw Error()}archivedHours.set(v.capture,v);ok++}catch{bad++}}$('hourMessage').textContent=ok+' berkas dibaca'+(bad?', '+bad+' berkas tidak cocok.':'.');renderHours()};
/*FR_DATA*/
for(const [code,old] of Object.entries(FR)){const row=$('frt').insertRow();for(const s of [code,old.ok?nf(old.t):'Gagal',old.ok?nf(old.d):'—'])row.insertCell().textContent=s}

palette();load();resize();new ResizeObserver(resize).observe(cv);
matchMedia('(prefers-color-scheme: dark)').addEventListener('change',()=>{palette();background();frame();convergence()});
