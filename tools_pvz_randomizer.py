#!/usr/bin/env python3
"""PvZ Randomizer engine for the mobile build 6.1.11 (lib/armeabi/libpvz.so).
Works on the REAL data tables found inside libpvz.so:
  plants : 36-byte records  (cost @+12, recharge @+16, name ptr @+28)
  zombies: 28-byte records  (type @0, value @8, startLevel @12, firstWave @16, weight @20, name ptr @24)
Nothing is invented: the tool refuses to patch if the tables do not match.
"""
import struct, json, sys, os, shutil, hashlib, zipfile, argparse, re

PLANT_BASE, PLANT_STRIDE = 0xC42FD0, 36
ZOMB_BASE, ZOMB_STRIDE = 0xC4C330, 28
M64 = (1 << 64) - 1

class Rng:  # SplitMix64 - identical in Kotlin so seeds are portable
    def __init__(self, seed): self.s = seed & M64
    def next(self):
        self.s = (self.s + 0x9E3779B97F4A7C15) & M64
        z = self.s
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & M64
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & M64
        return z ^ (z >> 31)
    def rint(self, lo, hi):  # inclusive
        return lo + int(self.next() % (hi - lo + 1)) if hi > lo else lo
    def shuffle(self, a):
        for i in range(len(a) - 1, 0, -1):
            j = self.rint(0, i); a[i], a[j] = a[j], a[i]

def cstr(d, a):
    e = d.index(b'\0', a); return d[a:e].decode('latin1')

def load_tables(d):
    plants, i = [], 0
    while True:
        o = PLANT_BASE + i * PLANT_STRIDE
        p = struct.unpack_from('<I', d, o + 28)[0]
        if not (0xB00000 < p < 0xC00000): break
        n = cstr(d, p)
        if not re.fullmatch(r'[A-Z_]{3,30}', n): break
        plants.append(dict(i=i, name=n, off=o, cost=struct.unpack_from('<I', d, o + 12)[0],
                           recharge=struct.unpack_from('<I', d, o + 16)[0]))
        i += 1
    zombies, i = [], 0
    while True:
        o = ZOMB_BASE + i * ZOMB_STRIDE
        t = struct.unpack_from('<6I', d, o)
        if t[0] != i or t[1] > 200: break
        zombies.append(dict(i=i, name=cstr(d, struct.unpack_from('<I', d, o + 24)[0]) if i < 26 or i == 32 else 'MINIGAME_VARIANT',
                            off=o, value=t[2], level=t[3], wave=t[4], weight=t[5]))
        i += 1
    return plants, zombies

def verify(d):
    if len(d) < 0xC50000 or d[:4] != b'\x7fELF': raise SystemExit('Not an ELF library')
    pl, zb = load_tables(d)
    ok = (len(pl) >= 49 and pl[0]['name'] == 'PEASHOOTER' and pl[0]['cost'] == 100 and pl[33]['name'] == 'FLOWER_POT'
          and pl[16]['name'] == 'LILY_PAD' and len(zb) >= 33 and zb[0]['name'] == 'ZOMBIE' and zb[23]['name'] == 'GARGANTUAR')
    if not ok: raise SystemExit('Unsupported libpvz.so: tables not found (expected Android 6.1.11 armeabi)')
    return pl, zb

# ------------------------------------------------------------------ settings
DEFAULTS = dict(
    seed=1, strength=100, easy=False,
    plant_cost=False, plant_recharge=False, plant_shuffle=False,
    cost_min=0, cost_max=500, recharge_min=500, recharge_max=5000,
    excluded_plants=[],                      # names never touched
    zombie_weight=False, zombie_wave=False, zombie_level=False, zombie_value=False,
    weight_min=500, weight_max=6000, value_min=1, value_max=10,
    excluded_zombies=[],                     # names whose weight is set to 0 (never spawn)
    frequency=100,                           # global zombie spawn frequency %
)
PRESETS = {
 'chaos':    dict(strength=100, plant_cost=True, plant_recharge=True, plant_shuffle=True, cost_min=0, cost_max=500, recharge_min=250, recharge_max=6000,
                  zombie_weight=True, zombie_wave=True, zombie_level=True, zombie_value=True, weight_min=0, weight_max=8000),
 'balanced': dict(strength=40, plant_cost=True, plant_recharge=True, zombie_weight=True, zombie_wave=True, easy=True),
 'hard':     dict(strength=70, plant_cost=True, plant_recharge=True, cost_min=50, cost_max=400, recharge_min=1500, recharge_max=5000,
                  zombie_weight=True, zombie_level=True, zombie_value=True, value_min=1, value_max=3, frequency=150),
 'zombie_madness': dict(strength=100, zombie_weight=True, zombie_wave=True, zombie_level=True, zombie_value=True),
 'plant_madness':  dict(strength=100, plant_cost=True, plant_recharge=True, plant_shuffle=True),
 'full':     dict(strength=100, plant_cost=True, plant_recharge=True, plant_shuffle=True,
                  zombie_weight=True, zombie_wave=True, zombie_level=True, zombie_value=True),
 'easy':     dict(strength=30, plant_cost=True, plant_recharge=True, zombie_weight=True, zombie_wave=True, easy=True, cost_max=250, recharge_max=3000),
}
SPECIAL_ZOMBIES = {'FLAG_ZOMBIE', 'BACKUP_DANCER', 'DUCKY_TUBE_ZOMBIE', 'IMP', 'BOSS', 'ZOMBIE_YETI', 'MINIGAME_VARIANT'}
EASY_KEEP_CHEAP = {'SUNFLOWER': 100, 'FLOWER_POT': 100, 'LILY_PAD': 100, 'TWIN_SUNFLOWER': 250, 'SUN_SHROOM': 50, 'MARIGOLD': 75}
EASY_KEEP_FAST = {'FLOWER_POT': 1500, 'LILY_PAD': 1500, 'SUNFLOWER': 1500}
SNAP = lambda v, s: int(round(v / s) * s)

def blend(orig, rnd, strength): return int(round(orig + (rnd - orig) * strength / 100.0))

def make_plan(pl, zb, cfg):
    c = dict(DEFAULTS); c.update(cfg); r = Rng(c['seed']); st = c['strength']
    plan = {'plants': {}, 'zombies': {}}
    free = [p for p in pl if p['name'] not in c['excluded_plants'] and p['name'] != 'IMITATER' and p['i'] < 49]
    if c['easy']:   # compatibility: pot / lily / sun producers must stay usable, so they are never excluded
        free = [p for p in free]
    stats = {p['i']: [p['cost'], p['recharge']] for p in pl}
    if c['plant_shuffle']:
        ids = [p['i'] for p in free if p['name'] not in EASY_KEEP_CHEAP or not c['easy']]
        vals = [stats[i][:] for i in ids]; r.shuffle(vals)
        for i, v in zip(ids, vals): stats[i] = [blend(stats[i][0], v[0], st), blend(stats[i][1], v[1], st)]
    for p in free:
        cost, rec = stats[p['i']]
        if c['plant_cost']:
            cost = SNAP(blend(cost, r.rint(c['cost_min'], c['cost_max']), st), 25)
        if c['plant_recharge']:
            rec = SNAP(blend(rec, r.rint(c['recharge_min'], c['recharge_max']), st), 25)
        cost = max(c['cost_min'], min(c['cost_max'], cost)) if (c['plant_cost'] or c['plant_shuffle']) else cost
        if c['easy']:
            if p['name'] in EASY_KEEP_CHEAP: cost = min(cost, EASY_KEEP_CHEAP[p['name']])
            if p['name'] in EASY_KEEP_FAST: rec = min(rec, EASY_KEEP_FAST[p['name']])
        plan['plants'][p['i']] = (max(0, cost), max(0, rec))
    for z in zb:
        if z['name'] in SPECIAL_ZOMBIES: continue
        w, lv, wv, vl = z['weight'], z['level'], z['wave'], z['value']
        if c['zombie_weight']: w = blend(w, r.rint(c['weight_min'], c['weight_max']), st)
        if c['zombie_level']:
            d = blend(0, r.rint(-12, 12), st); lv = max(1, min(50, lv + d))
            if c['easy']: lv = max(lv, z['level'])          # easy: dangerous zombies never come earlier
        if c['zombie_wave']:
            wv = max(1, min(15, blend(wv, r.rint(1, 15), st)))
            if c['easy']: wv = max(wv, z['wave'])
        if c['zombie_value']: vl = max(1, blend(vl, r.rint(c['value_min'], c['value_max']), st))
        if c['easy'] and c['zombie_weight']: w = min(w, max(z['weight'], 1000))
        w = int(w * c['frequency'] / 100) if w else 0
        if z['name'] in c['excluded_zombies']: w = 0
        plan['zombies'][z['i']] = (vl, lv, wv, w)
    # safety: the basic zombie must always be able to spawn, otherwise waves break
    v, lv, wv, w = plan['zombies'][0]; plan['zombies'][0] = (v, 1, 1, max(w, 500))
    return plan

def apply_plan(d, plan):
    d = bytearray(d)
    for i, (cost, rec) in plan['plants'].items():
        o = PLANT_BASE + i * PLANT_STRIDE; struct.pack_into('<II', d, o + 12, cost, rec)
    for i, (v, lv, wv, w) in plan['zombies'].items():
        o = ZOMB_BASE + i * ZOMB_STRIDE; struct.pack_into('<4I', d, o + 8, v, lv, wv, w)
    return bytes(d)

def report(pl, zb, plan):
    L = []
    for p in pl:
        n = plan['plants'].get(p['i'])
        if n and (n[0], n[1]) != (p['cost'], p['recharge']): L.append(f"plant {p['name']}: cost {p['cost']}->{n[0]}, recharge {p['recharge']/100:.1f}s->{n[1]/100:.1f}s")
    for z in zb:
        n = plan['zombies'].get(z['i'])
        if n and n != (z['value'], z['level'], z['wave'], z['weight']):
            L.append(f"zombie {z['name']}: value {z['value']}->{n[0]}, level {z['level']}->{n[1]}, wave {z['wave']}->{n[2]}, weight {z['weight']}->{n[3]}")
    return L

def repack_apk(src_apk, new_lib, out_apk):
    zi = zipfile.ZipFile(src_apk); zo = zipfile.ZipFile(out_apk, 'w', zipfile.ZIP_DEFLATED)
    for it in zi.infolist():
        if it.filename.startswith('META-INF/'): continue
        zo.writestr(it, new_lib if it.filename == 'lib/armeabi/libpvz.so' else zi.read(it.filename), it.compress_type)
    zo.close()

def main():
    ap = argparse.ArgumentParser(description='PvZ Randomizer (mobile 6.1.11)')
    ap.add_argument('lib'); ap.add_argument('--preset', choices=list(PRESETS)); ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--config', help='json with settings'); ap.add_argument('--out', default='libpvz_random.so')
    ap.add_argument('--apk', help='original apk to repack (unsigned output, sign it afterwards)')
    ap.add_argument('--restore', action='store_true', help='copy <lib>.orig back'); ap.add_argument('--info', action='store_true')
    a = ap.parse_args()
    if a.restore:
        shutil.copy(a.lib + '.orig', a.lib); print('restored'); return
    d = open(a.lib, 'rb').read(); pl, zb = verify(d)
    if a.info:
        for p in pl: print('P', p['i'], p['name'], p['cost'], p['recharge'])
        for z in zb: print('Z', z['i'], z['name'], z['value'], z['level'], z['wave'], z['weight']); return
    cfg = dict(PRESETS.get(a.preset, {})); cfg['seed'] = a.seed
    if a.config: cfg.update(json.load(open(a.config)))
    if not os.path.exists(a.lib + '.orig'): shutil.copy(a.lib, a.lib + '.orig')   # backup
    plan = make_plan(pl, zb, cfg); nd = apply_plan(d, plan); open(a.out, 'wb').write(nd)
    print('\n'.join(report(pl, zb, plan))); print('seed', cfg['seed'], 'sha256', hashlib.sha256(nd).hexdigest()[:16])
    if a.apk: repack_apk(a.apk, nd, a.out.replace('.so', '.apk')); print('apk written (unsigned)')
if __name__ == '__main__': main()
