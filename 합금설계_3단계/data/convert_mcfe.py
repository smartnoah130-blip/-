"""Convert MatCalc mc_fe TDB (v2.062) into a pycalphad-parseable TDB.
usage: python convert_mcfe.py in.tdb out.tdb
Changes: drop REFERENCE_ELEMENT / ADD_COMPOSITION_SET / HMVA params / phase
description text / REF tags / reference list; ATTACH_CONTRIBUTION ORDER_DISORDER
-> TYPE_DEFINITION ... DIS_PART; CONST/PARAM abbreviations expanded; a few
typos fixed; any command still rejected by pycalphad's grammar is dropped and logged.
"""
import sys, re
from pycalphad.io.tdb import _tdb_grammar

src, dst = sys.argv[1], sys.argv[2]
txt = open(src, encoding='latin-1').read()
header = []
for l in txt.splitlines():
    if l.lstrip().startswith('$') or not l.strip():
        header.append(l)
    else:
        break
cut = txt.find('E) List of references')
body = txt[:cut] if cut > 0 else txt
lines = [l.split('$')[0] for l in body.splitlines()]          # strip ($-)comments
raw = ' '.join(lines).split('!')
# split commands where a terminating '!' was forgotten
cmds = []
for c in raw:
    parts = re.split(r'\s(?=PARAMETER\s)', ' '.join(c.split()))
    cmds.extend(p for p in parts if p.strip())

used = {c.split()[1] for c in cmds if c.upper().startswith('TYPE_DEF')}
free = [ch for ch in 'QWXYZ0123456789' if ch not in used]
out, attach = ['TYPE_DEFINITION % SEQ *'], {}
for c in cmds:
    k = c.split()[0].upper()
    if k in ('REFERENCE_ELEMENT', 'ADD_COMPOSITION_SET'):
        continue
    if k == 'ATTACH_CONTRIBUTION':
        _, ordp, disp, kind = c.split()[:4]
        if kind.upper() == 'ORDER_DISORDER':
            ch = free.pop(0)
            attach[ordp.upper()] = ch
            out.append(f'TYPE_DEFINITION {ch} GES AMEND_PHASE_DESCRIPTION {ordp} DIS_PART {disp}')
        continue
    if k == 'CONST':
        c = 'CONSTITUENT' + c[len('CONST'):]
        k = 'CONSTITUENT'
    if k == 'PARAM':
        c = 'PARAMETER' + c[len('PARAM'):]
        k = 'PARAMETER'
    c = re.sub(r'\s+REF:.*$', '', c, flags=re.I)
    if k == 'PARAMETER':
        if re.match(r'PARAMETER\s+HMVA\(', c, re.I):
            continue                       # vacancy formation enthalpy
        c = re.sub(r'^(PARAMETER\s+\w+\(\w+);', r'\1,', c)   # G(PHASE;..) typo
        c = c.replace('6000.00.00', '6000.00')               # typo
    if k in ('PHASE', 'CONSTITUENT'):
        c = c.split('>')[0].strip()
    if k == 'PHASE':
        t = c.split()
        if t[1].upper() in attach:
            t[2] = t[2] + attach[t[1].upper()]
        c = ' '.join(t)
    out.append(c)

g = _tdb_grammar()
final, dropped = [], []
for c in out:
    try:
        g.parse_string(c)
        final.append(c)
    except Exception:
        dropped.append(c)
with open(dst, 'w', encoding='ascii', errors='replace', newline='\n') as f:
    f.write('$ Converted for pycalphad from MatCalc mc_fe_v2062.tdb (convert_mcfe.py).\n'
            '$ Same license as the original (ODbL 1.0 / DbCL 1.0), original header follows.\n')
    f.write('\n'.join(header).encode('ascii', 'replace').decode() + '\n')
    for c in final:
        f.write(c + ' !\n')
    for c in dropped:
        f.write('$ DROPPED (unparseable): ' + c + '\n')
print('written', len(final), 'attach', attach)
print('dropped', len(dropped))
for c in dropped:
    print('  ', c[:150])
