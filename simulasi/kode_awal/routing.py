# -*- coding: utf-8 -*-
"""Algoritma pencarian jalur antarhalte: Existing, Dijkstra (acuan optimal), Greedy, Genetic Algorithm."""
import random, math, heapq
import numpy as np, networkx as nx

# ---------------------------------------------------------------- utilitas
def path_metrics(G, path, scen):
    """Total waktu (detik), jarak (m), jumlah ruas padat/macet dari sebuah jalur."""
    T = D = 0.0; nj = 0; nm = 0
    for u, v in zip(path[:-1], path[1:]):
        d = G[u][v]; T += d['t'][scen]; D += d['length']
        nj += d['level'] == 'padat'; nm += d['level'] == 'macet'
    return T, D, nj + nm, nm

def path_time(G, path, scen):
    return sum(G[u][v]['t'][scen] for u, v in zip(path[:-1], path[1:]))

def local_nodes(nodes, s, t, a=2.0, b=2000.0):
    """Ruang pencarian: node yang berada dalam elips di sekitar halte asal-tujuan (efisiensi)."""
    xs, ys = nodes.x.values, nodes.y.values
    ps, pt = nodes.loc[s], nodes.loc[t]
    d_st = math.hypot(ps.x - pt.x, ps.y - pt.y)
    d = np.hypot(xs - ps.x, ys - ps.y) + np.hypot(xs - pt.x, ys - pt.y)
    return set(nodes.index.values[d <= a * d_st + b])

def remove_loops(path):
    """Hapus siklus: bila sebuah node muncul dua kali, potong bagian di antaranya."""
    seen, out = {}, []
    for n in path:
        if n in seen:
            out = out[:seen[n] + 1]
            seen = {x: i for i, x in enumerate(out)}
        else:
            seen[n] = len(out); out.append(n)
    return out

# ---------------------------------------------------------------- baseline
def dijkstra_path(H, s, t, weight):
    return nx.shortest_path(H, s, t, weight=weight)

def existing_path(G, s, t, corridor=None):
    """Rute eksisting: jalur TERPENDEK (jarak) yang statis, tidak melihat kemacetan.
    Bila ada koridor (polygon rute), pencarian dibatasi pada koridor tersebut."""
    if corridor is not None:
        try:
            return nx.shortest_path(G.subgraph(corridor), s, t, weight='length')
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            pass
    return nx.shortest_path(G, s, t, weight='length')

def greedy_path(H, nodes, s, t, scen, vmax=15 / 3.6):
    """Greedy: di setiap node pilih tetangga yang BELUM dikunjungi dengan nilai
    (waktu ruas + estimasi waktu lurus ke tujuan) paling kecil. Bila buntu, mundur (backtrack)."""
    tx, ty = nodes.at[t, 'x'], nodes.at[t, 'y']
    h = lambda n: math.hypot(nodes.at[n, 'x'] - tx, nodes.at[n, 'y'] - ty) / vmax
    path, visited, stack = [s], {s}, []
    steps = 0
    while path[-1] != t and steps < 20000:
        steps += 1
        cur = path[-1]
        cand = sorted((H[cur][nb]['t'][scen] + h(nb), nb) for nb in H.successors(cur) if nb not in visited)
        if cand:
            nb = cand[0][1]; path.append(nb); visited.add(nb)
        else:
            if len(path) == 1: return None
            path.pop()
    return path if path[-1] == t else None

# ---------------------------------------------------------------- Genetic Algorithm
class GAParams:
    def __init__(self, pop=50, gens=50, pc=0.85, pm=0.30, tour=3, elite=2, noise=(0.6, 3.0), patience=15):
        self.pop, self.gens, self.pc, self.pm = pop, gens, pc, pm
        self.tour, self.elite, self.noise, self.patience = tour, elite, noise, patience

def random_path(H, s, t, noise, rng, scen=None):
    """Jalur acak yang valid: Dijkstra dengan bobot ruas diberi gangguan acak (menjamin jalur valid & beragam).
    scen=None  -> bobot dasar = panjang ruas (buta terhadap lalu lintas; dipakai pada inisialisasi populasi)
    scen=nama  -> bobot dasar = waktu tempuh skenario (dipakai pada mutasi 'sadar lalu lintas')"""
    lo, hi = noise
    cache = {}
    def w(u, v, d):
        k = (u, v)
        if k not in cache: cache[k] = (d['length'] if scen is None else d['t'][scen]) * rng.uniform(lo, hi)
        return cache[k]
    return nx.shortest_path(H, s, t, weight=w)

def crossover(p1, p2, rng):
    """Single-point crossover pada node persekutuan (common node) kedua orang tua."""
    common = list(set(p1[1:-1]) & set(p2[1:-1]))
    if not common: return p1[:]
    c = rng.choice(common)
    i, j = p1.index(c), p2.index(c)
    return remove_loops(p1[:i] + p2[j:])

def mutate(H, path, noise, rng, scen=None):
    """Mutasi: ganti sub-jalur acak (i..j) dengan jalur alternatif acak antara dua node tersebut."""
    if len(path) < 4: return path
    i = rng.randrange(0, len(path) - 2)
    j = rng.randrange(i + 2, min(len(path), i + 2 + 25))
    j = min(j, len(path) - 1)
    try:
        sub = random_path(H, path[i], path[j], noise, rng, scen)
    except (nx.NetworkXNoPath, nx.NodeNotFound):
        return path
    return remove_loops(path[:i] + sub + path[j + 1:])

def genetic_algorithm(H, s, t, scen, prm=GAParams(), seed=0):
    rng = random.Random(seed)
    fit = lambda p: path_time(H, p, scen)               # fitness = waktu tempuh (minimasi)
    # 1. inisialisasi populasi
    pop = []
    for _ in range(prm.pop):
        pop.append(random_path(H, s, t, prm.noise, rng))
    scores = [fit(p) for p in pop]
    best_hist, mean_hist = [], []
    best_p, best_f = min(zip(pop, scores), key=lambda x: x[1])
    stall = 0
    for g in range(prm.gens):
        order = sorted(range(len(pop)), key=lambda i: scores[i])
        new = [pop[i][:] for i in order[:prm.elite]]                         # elitisme
        while len(new) < prm.pop:
            # 2. seleksi turnamen
            pa = pop[min(rng.sample(range(len(pop)), prm.tour), key=lambda i: scores[i])]
            pb = pop[min(rng.sample(range(len(pop)), prm.tour), key=lambda i: scores[i])]
            # 3. crossover
            child = crossover(pa, pb, rng) if rng.random() < prm.pc else pa[:]
            # 4. mutasi
            if rng.random() < prm.pm: child = mutate(H, child, prm.noise, rng)
            new.append(child)
        pop = new; scores = [fit(p) for p in pop]
        gb_p, gb_f = min(zip(pop, scores), key=lambda x: x[1])
        if gb_f < best_f - 1e-9: best_p, best_f, stall = gb_p[:], gb_f, 0
        else: stall += 1
        best_hist.append(best_f); mean_hist.append(float(np.mean(scores)))
        if stall >= prm.patience: break                                       # berhenti bila tidak membaik
    return best_p, best_f, best_hist, mean_hist


# ================================================================ GA tingkat RUTE (kromosom = kumpulan jalur antarhalte)
class RouteGAParams:
    def __init__(self, pop=40, gens=80, pc=0.90, pm_gene=0.08, tour=3, elite=2, noise=(0.5, 4.0), p_path_xo=0.3, p_new=0.3, mut_noise=(0.8, 2.5)):
        self.pop, self.gens, self.pc, self.pm_gene, self.tour = pop, gens, pc, pm_gene, tour
        self.elite, self.noise, self.p_path_xo, self.p_new, self.mut_noise = elite, noise, p_path_xo, p_new, mut_noise

def route_ga(subs, scen, prm=RouteGAParams(), seed=0):
    """subs: list graf-lokal tiap segmen, dengan atribut 's','t' (halte asal & tujuan).
    Kromosom  : [jalur_1, jalur_2, ..., jalur_n]; jalur_i = daftar node dari halte i ke halte i+1 (urutan halte TETAP).
    Fitness   : total waktu tempuh seluruh rute pada skenario lalu lintas `scen` (diminimalkan)."""
    rng = random.Random(seed)
    n = len(subs)
    seg_time = lambda i, p: path_time(subs[i], p, scen)
    def fitness(chrom): return sum(seg_time(i, p) for i, p in enumerate(chrom))
    def new_gene(i): return random_path(subs[i], subs[i].graph['s'], subs[i].graph['t'], prm.noise, rng)
    # 1. inisialisasi
    pop = [[new_gene(i) for i in range(n)] for _ in range(prm.pop)]
    fits = [fitness(c) for c in pop]
    best_hist, mean_hist, worst_hist = [min(fits)], [float(np.mean(fits))], [max(fits)]   # generasi 0
    for g in range(prm.gens):
        order = sorted(range(prm.pop), key=lambda k: fits[k])
        new = [[p[:] for p in pop[k]] for k in order[:prm.elite]]               # elitisme
        while len(new) < prm.pop:
            # 2. seleksi turnamen
            pa = pop[min(rng.sample(range(prm.pop), prm.tour), key=lambda k: fits[k])]
            pb = pop[min(rng.sample(range(prm.pop), prm.tour), key=lambda k: fits[k])]
            child = [p[:] for p in pa]
            # 3. crossover
            if rng.random() < prm.pc:
                for i in range(n):
                    if rng.random() < 0.5:                                      # (a) uniform crossover antar-segmen
                        child[i] = pb[i][:]
                    elif pa[i] != pb[i] and rng.random() < prm.p_path_xo:       # (b) crossover pada node persekutuan
                        child[i] = crossover(pa[i], pb[i], rng)
            # 4. mutasi: ganti sub-jalur pada segmen terpilih
            for i in range(n):
                if rng.random() < prm.pm_gene:
                    if rng.random() < prm.p_new:                                 # mutasi jenis 2: bangkitkan ulang jalur segmen
                        child[i] = new_gene(i)
                    else:                                                        # mutasi jenis 1: ganti sub-jalur
                        child[i] = mutate(subs[i], child[i], prm.mut_noise, rng, scen)
            new.append(child)
        pop = new; fits = [fitness(c) for c in pop]
        best_hist.append(min(fits)); mean_hist.append(float(np.mean(fits))); worst_hist.append(max(fits))
    k = min(range(prm.pop), key=lambda k: fits[k])
    return pop[k], fits[k], best_hist, mean_hist, worst_hist
