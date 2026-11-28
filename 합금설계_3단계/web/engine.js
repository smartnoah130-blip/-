/* 브라우저용 계산 엔진: 2단계 강도 모델(랜덤 포레스트)과 3단계 상평형 판정 규칙을 파이썬과 같은 방식으로 계산한다.
 *  - 모델: window.MODEL_DATA (build_html.py가 HTML에 넣음)
 *  - Engine.ready  → 모델 압축 풀기 (1~2초)
 *  - Engine.predict({comp, proc}) → app.py /api/predict와 같은 모양의 결과
 *  - Engine.phaseFor({comp, proc}) → 예시 강종 조성이면 미리 계산한 상분율로 판정, 아니면 null
 */
(function () {
  "use strict";
  const D = window.MODEL_DATA;
  const EXTRA = ["Co", "W", "Nb", "Ti", "Al"];
  const ELEMENTS = D.elements;                       // 모델 원소 9종
  const ALL = ELEMENTS.concat(EXTRA);
  const CURVE_T = [0]; for (let t = 150; t <= 725; t += 25) CURVE_T.push(t);
  const COOLING = { 0: "노냉(풀림)", 1: "공냉", 2: "오일 담금질", 3: "수냉 담금질" };
  const COOLING_NAME = { 0: "노냉(풀림)", 1: "공냉(노멀라이징)", 2: "오일 담금질", 3: "수냉 담금질" };
  const LIMITS = { C: [0, 1.5], Si: [0, 3], Mn: [0, 3], Ni: [0, 6], Cr: [0, 6], Mo: [0, 2], V: [0, 1], Cu: [0, 2], B: [0, 0.01],
    Co: [0, 5], W: [0, 5], Nb: [0, 0.2], Ti: [0, 0.2], Al: [0, 1.5], aust_T: [700, 1100], temper_T: [0, 750], temper_h: [0.1, 100], size_mm: [5, 300] };
  const g = v => { if (v == null || !isFinite(v)) return String(v); const s = (+v.toPrecision(6)).toString(); return s; };
  const clamp = (v, [lo, hi]) => Math.min(Math.max(v, lo), hi);

  // ------------------------------------------------------------ 모델 풀기
  let F = null;
  async function decode() {
    const bin = Uint8Array.from(atob(D.forest), c => c.charCodeAt(0));
    let buf;
    if (typeof DecompressionStream !== "undefined") {
      buf = await new Response(new Blob([bin]).stream().pipeThrough(new DecompressionStream("gzip"))).arrayBuffer();
    } else throw new Error("이 브라우저는 압축 해제(DecompressionStream)를 지원하지 않습니다. 최신 Chrome·Edge·Firefox·Safari로 열어 주세요.");
    const M = D.forestMeta, sec = {};
    const T = { "<i4": Int32Array, "|i1": Int8Array, "<u2": Uint16Array, "<f4": Float32Array };
    for (const [name, dt, off, len] of M.sections) sec[name] = new T[dt](buf, off, len);
    const n = M.nodes, val = new Float64Array(n);
    let li = 0;
    for (let i = 0; i < n; i++) if (sec.feat[i] < 0) val[i] = sec.leaves[li++];
    // 노드마다 실제 임계값(float64)
    const thr = new Float64Array(n);
    for (let i = 0; i < n; i++) if (sec.feat[i] >= 0) thr[i] = M.thresholds[sec.feat[i]][sec.thr[i]];
    F = { start: sec.treeStart, feat: sec.feat, right: sec.right, thr, val, trees: M.trees };
  }
  const ready = decode();

  // ------------------------------------------------------------ 랜덤 포레스트
  const NF = D.features.length;
  const fi = k => D.features.indexOf(k);
  function designRow(x) { // 특성 + 탄소당량, sklearn처럼 float32로
    const e = k => x[fi(k)];
    const ce = e("C") + e("Mn") / 6 + (e("Cr") + e("Mo") + e("V")) / 5 + (e("Ni") + e("Cu")) / 15;
    const r = new Float32Array(NF + 1);
    for (let j = 0; j < NF; j++) r[j] = x[j];
    r[NF] = ce;
    return r;
  }
  function forestStats(target, r) {
    const [t0, nt] = F.trees[target];
    let s = 0, s2 = 0;
    for (let t = t0; t < t0 + nt; t++) {
      let i = F.start[t];
      while (F.feat[i] >= 0) i = r[F.feat[i]] <= F.thr[i] ? i + 1 : i + F.right[i];
      const v = F.val[i]; s += v; s2 += v * v;
    }
    const mean = s / nt;
    return [mean, Math.sqrt(Math.max(s2 / nt - mean * mean, 0))];
  }
  const OFFS = [-1.5, -0.75, 0, 0.75, 1.5];
  const W = (() => { const w = OFFS.map(o => Math.exp(-0.5 * o * o)); const s = w.reduce((a, b) => a + b, 0); return w.map(v => v / s); })();
  function rf(target, x) { // 뜨임·가열 온도를 가우시안 평균 (파이썬 Bundle._rf와 같음)
    let m = 0, sd = 0;
    OFFS.forEach((o, k) => {
      const xs = x.slice();
      for (const [key, sig] of Object.entries(D.smooth)) { const j = fi(key); if (xs[j] > 0) xs[j] += o * sig; }
      const [a, b] = forestStats(target, designRow(xs));
      m += W[k] * a; sd += W[k] * b;
    });
    return [m, sd];
  }

  // ------------------------------------------------------------ 적용 범위
  const CK = D.checker;
  function zOf(x) { return x.map((v, j) => (v - CK.mean[j]) / CK.std[j]); }
  function distance(x) {
    const z = zOf(x), best = [];
    for (const row of CK.Z) {
      let d = 0; for (let j = 0; j < z.length; j++) d += (z[j] - row[j]) ** 2;
      d = Math.sqrt(d);
      if (best.length < D.k) { best.push(d); best.sort((a, b) => a - b); }
      else if (d < best[D.k - 1]) { best[D.k - 1] = d; best.sort((a, b) => a - b); }
    }
    return best.reduce((a, b) => a + b, 0) / best.length;
  }
  function nearest(x) {
    const z = zOf(x); let bi = 0, bd = Infinity;
    CK.Z.forEach((row, i) => { let d = 0; for (let j = 0; j < z.length; j++) d += (z[j] - row[j]) ** 2; if (d < bd) { bd = d; bi = i; } });
    return bi;
  }
  const level = d => d <= CK.pIn ? "안쪽" : d <= CK.pEdge ? "경계" : "바깥";
  const percentile = d => { let n = 0; for (const r of CK.ref) if (r < d) n++; else break; return n / CK.ref.length * 100; };
  function outOfRange(x) {
    const msgs = [];
    x.forEach((v, i) => { const tol = Math.max(0.02, 0.05 * (CK.max[i] - CK.min[i]));
      if (v < CK.min[i] - tol || v > CK.max[i] + tol) msgs.push(`${D.featureNames[i]} ${g(v)} (학습 범위 ${g(CK.min[i])}~${g(CK.max[i])})`); });
    return msgs;
  }
  function predictRow(x) {
    const dist = distance(x), lv = level(dist), widen = D.widen[lv], out = { dist, level: lv };
    for (const t of D.forestMeta.targets) {
      const [m, sd] = rf(t, x), [k, floor] = D.calib[t];
      const sigma = k * Math.max(sd, floor) * widen / D.z90;
      out[t] = { mean: m, lo: Math.max(m - 1.645 * sigma, 0), hi: m + 1.645 * sigma };
    }
    return out;
  }

  // ------------------------------------------------------------ 야금 규칙
  const eqTemper = (T, h) => T > 0 ? (T + 273.15) * (D.hjC + Math.log10(Math.max(h, 1e-3))) / (D.hjC + Math.log10(D.refHours)) - 273.15 : 0;
  function andrews(c) {
    const e = k => c[k] || 0;
    return { Ac1: 723 - 10.7 * e("Mn") - 16.9 * e("Ni") + 29.1 * e("Si") + 16.9 * e("Cr") + 6.38 * e("W"),
      Ac3: 910 - 203 * Math.sqrt(Math.max(e("C"), 0)) - 15.2 * e("Ni") + 44.7 * e("Si") + 104 * e("V") + 31.5 * e("Mo") + 13.1 * e("W"),
      Ms: 539 - 423 * e("C") - 30.4 * e("Mn") - 17.7 * e("Ni") - 12.1 * e("Cr") - 7.5 * e("Mo") };
  }
  function corrosionIndex(c, P = 0.02) {
    const e = k => c[k] || 0, cu = e("Cu"), ni = e("Ni");
    return 26.01 * cu + 3.88 * ni + 1.20 * e("Cr") + 1.49 * e("Si") + 17.28 * P - 7.29 * cu * ni - 9.10 * ni * P - 33.39 * cu * cu;
  }
  function toughness(c, p) {
    if (p.cooling < 2) return [];
    const T = p.temper_T, w = [];
    if (T === 0) w.push("뜨임 없는 담금질 조직은 매우 취약합니다. 실제 부품에는 뜨임이 필요합니다.");
    else if (T >= 250 && T <= 400) w.push("뜨임 온도 250~400°C는 '뜨임 마르텐사이트 취성(TME)' 구간이라 충격 인성이 떨어집니다.");
    else if (T >= 375 && T <= 575 && (c.Ni || 0) + (c.Cr || 0) + (c.Mn || 0) > 1.5 && (c.Mo || 0) < 0.15)
      w.push("Ni·Cr·Mn강을 375~575°C에서 뜨임하거나 이 구간을 천천히 지나면 '뜨임 취성'이 생길 수 있습니다. 뜨임 뒤 빠르게 식히거나 Mo를 0.15~0.5% 넣으세요.");
    return w;
  }
  function confidence(lv, oor) { if (lv === "안쪽" && !oor.length) return "높음"; if (lv === "바깥" || oor.length >= 2) return "낮음"; return "중간"; }
  function describe(p) {
    const c = Math.round(p.cooling), parts = [];
    if (c >= 2) parts.push(`${Math.round(p.aust_T)}°C에서 ${COOLING[c]}`);
    else if (c === 1) parts.push(`${Math.round(p.aust_T)}°C 노멀라이징(공냉)`);
    else parts.push(`${Math.round(p.aust_T)}°C 풀림(노냉)`);
    if (p.temper_T > 0) parts.push(p.temper_h != null ? `${Math.round(p.temper_T)}°C ${g(p.temper_h)}시간 뜨임` : `${Math.round(p.temper_T)}°C 뜨임`);
    return parts.join(" → ") + `  (단면 지름 ${g(p.size_mm)} mm)`;
  }

  // ------------------------------------------------------------ 예측 (app.py predict와 같은 결과 모양)
  function clean(body) {
    const comp = {};
    for (const e of ALL) comp[e] = clamp(+(body.comp || {})[e] || 0, LIMITS[e]);
    if (Object.values(comp).reduce((a, b) => a + b, 0) > 40) throw new Error("합금 원소 합이 40%를 넘습니다. 이 도구는 철강(Fe 기지)용입니다.");
    const p = body.proc || {};
    const proc = { cooling: Math.round(clamp(+p.cooling, [0, 3])), aust_T: clamp(+p.aust_T || 845, LIMITS.aust_T),
      temper_T: clamp(+p.temper_T || 0, LIMITS.temper_T), temper_h: clamp(+p.temper_h || 1, LIMITS.temper_h),
      size_mm: clamp(+p.size_mm || 25, LIMITS.size_mm), carburize: 0, cold_drawn: 0 };
    return { comp, proc };
  }
  function modelX(comp, proc, temperT) {
    const q = { ...proc };
    if (temperT != null) q.temper_T = temperT;
    if (q.temper_T > 0) q.temper_T = eqTemper(q.temper_T, q.temper_h);
    return D.features.map(k => ELEMENTS.includes(k) ? comp[k] : q[k]);
  }
  const SENS_STEP = { C: 0.05, Si: 0.1, Mn: 0.1, Ni: 0.2, Cr: 0.2, Mo: 0.1, V: 0.05, Cu: 0.1, B: 0.001 };

  function predict(body) {
    const { comp, proc } = clean(body);
    const x = modelX(comp, proc);
    const p0 = predictRow(x);
    const r1 = v => Math.round(v * 10) / 10;
    const st = s => ({ mean: r1(s.mean), lo: r1(s.lo), hi: r1(s.hi) });
    const pred = {}; for (const t of D.forestMeta.targets) pred[t] = st(p0[t]);
    const curve = { T: CURVE_T, level: [] }; for (const t of D.forestMeta.targets) curve[t] = [];
    for (const T of CURVE_T) { const r = predictRow(modelX(comp, proc, T)); curve.level.push(r.level); for (const t of D.forestMeta.targets) curve[t].push(st(r[t])); }
    const oor = outOfRange(x), extra = EXTRA.filter(e => comp[e] > 0), warns = [];
    if (extra.length) warns.push(`${extra.join(", ")}은(는) 강도 모델에 없는 원소라 강도 예측에서는 무시합니다(상평형 계산에는 반영).`);
    if (oor.length) warns.push("학습 범위 밖: " + oor.join("; "));
    if (pred.YS.mean > pred.UTS.mean) warns.push("예측 항복강도가 인장강도보다 높습니다(물리적으로 불가능). 둘 다 불확실합니다.");
    if (p0.level === "바깥") warns.push("학습 데이터와 매우 다른 조건이라 예측을 믿기 어렵습니다.");
    if (proc.cooling <= 1 && proc.temper_T > 0) warns.push("풀림·노멀라이징 뒤의 뜨임은 보통 하지 않습니다. 데이터에 거의 없는 조합입니다.");
    for (const w of toughness(comp, proc)) warns.push("[인성] " + w);

    const row = D.rows[nearest(x)];
    const [grade, group, cool, aT, tT, size, carb, cold, YS, UTS, el] = row;
    const gap = Math.max(...ELEMENTS.map(e => Math.abs(groupComp(group)[e] - comp[e])));
    const nearestInfo = { grade, process: describe({ cooling: cool, aust_T: aT, temper_T: tT, size_mm: size }), YS, UTS, elong: el, same_comp: gap < 0.03 };
    const measured = gap < 0.03 ? D.rows.filter(r => r[1] === group && r[2] === proc.cooling && Math.abs(r[5] - proc.size_mm) <= 15 && !r[6] && !r[7])
      .map(r => ({ T: r[4], YS: r[8], UTS: r[9], elong: r[10], size: r[5] })) : [];

    const breakdown = [];
    for (const e of ALL) if (comp[e] > 0 && e in D.prices) breakdown.push({ el: e, usd: comp[e] / 100 * D.prices[e] });
    const fe = Math.max(0, 100 - Object.values(comp).reduce((a, b) => a + b, 0));
    breakdown.push({ el: "Fe", usd: fe / 100 * D.prices.Fe });
    breakdown.sort((a, b) => b.usd - a.usd);
    const cost = breakdown.reduce((a, b) => a + b.usd, 0);
    const emp = andrews(comp);
    const ce = comp.C + comp.Mn / 6 + (comp.Cr + comp.Mo + comp.V) / 5 + (comp.Ni + comp.Cu) / 15;

    // 원소 민감도: 지금 조성에서 원소 하나를 조금 늘렸을 때의 변화 (모델이 배운 경향)
    const sens = {};
    for (const e of ELEMENTS) {
      const d = SENS_STEP[e], up = { ...comp, [e]: comp[e] + d }, dn = { ...comp, [e]: Math.max(comp[e] - d, 0) };
      const pu = predictRow(modelX(up, proc)), pd = predictRow(modelX(dn, proc)), span = up[e] - dn[e];
      sens[e] = { step: d };
      for (const t of D.forestMeta.targets) sens[e][t] = (pu[t].mean - pd[t].mean) / span * d;
    }
    return { comp, proc, process_text: describe(proc), pred, curve, level: p0.level, percentile: Math.round(percentile(p0.dist)),
      confidence: confidence(p0.level, oor), warnings: warns, nearest: nearestInfo, measured,
      cost: Math.round(cost * 1000) / 1000, cost_breakdown: breakdown, corrosion_index: Math.round(corrosionIndex(comp) * 100) / 100,
      andrews: { Ac1: Math.round(emp.Ac1), Ac3: Math.round(emp.Ac3), Ms: Math.round(emp.Ms) }, CE: Math.round(ce * 1000) / 1000,
      temper_eq_T: Math.round(eqTemper(proc.temper_T, proc.temper_h)), cooling_name: COOLING_NAME[proc.cooling], sens };
  }
  // 그룹(같은 조성)의 조성: 학습 행에서 복원
  const groupCache = {};
  function groupComp(group) {
    if (groupCache[group]) return groupCache[group];
    const i = D.rows.findIndex(r => r[1] === group);
    const z = CK.Z[i], c = {};
    ELEMENTS.forEach((e, j) => c[e] = z[j] * CK.std[j] + CK.mean[j]);
    return groupCache[group] = c;
  }

  // ------------------------------------------------------------ 상평형 (미리 계산한 상분율 + 판정 규칙)
  const PH = D.phase, LAB = D.phaseLabels;
  const compKey = c => ELEMENTS.map(e => `${e}=${(c[e] || 0).toFixed(4)}`).join(",");
  function hasPhase(comp) { return EXTRA.every(e => !(comp[e] > 0)) && !!PH.byComp[compKey(comp)]; }
  function nearestPreset(comp) {
    let best = null, bd = Infinity;
    for (const p of D.presets) { let d = 0; for (const e of ELEMENTS) d += ((p.comp[e] || 0) - (comp[e] || 0)) ** 2 / (e === "C" ? 0.01 : 0.25); if (d < bd) { bd = d; best = p; } }
    return best;
  }
  const describePhases = (d, min = 0.002) => Object.entries(d).filter(([k, f]) => f >= min).sort((a, b) => b[1] - a[1])
    .map(([k, f]) => `${LAB[k] || k} ${(f * 100).toFixed(1)}%`).join(", ") || "-";
  function at(fr, T) {
    const ts = PH.temps; if (T < ts[0] || T > ts[ts.length - 1]) return null;
    let i = Math.min(ts.length - 2, Math.floor((T - ts[0]) / 10)); const f = (T - ts[i]) / (ts[i + 1] - ts[i]);
    const out = {}; for (const k of new Set([...Object.keys(fr[i]), ...Object.keys(fr[i + 1])])) { const v = (fr[i][k] || 0) * (1 - f) + (fr[i + 1][k] || 0) * f; if (v > 1e-5) out[k] = v; }
    return out;
  }
  function criticalTemps(fr) {
    const ts = PH.temps, aus = fr.map(d => d.FCC_A1 || 0), fer = fr.map(d => d.BCC_A2 || 0);
    let ae1 = null, ae3 = null;
    for (let i = 1; i < ts.length; i++) {
      if (ae1 == null && aus[i - 1] < 1e-3 && 1e-3 <= aus[i]) ae1 = ts[i - 1] + (ts[i] - ts[i - 1]) * (1e-3 - aus[i - 1]) / Math.max(aus[i] - aus[i - 1], 1e-9);
      if (ae3 == null && fer[i - 1] > 1e-3 && 1e-3 >= fer[i]) ae3 = ts[i - 1] + (ts[i] - ts[i - 1]) * (fer[i - 1] - 1e-3) / Math.max(fer[i - 1] - fer[i], 1e-9);
    }
    return [ae1, ae3];
  }
  const f0 = v => v == null ? "nan" : Math.round(v).toString();

  function phaseFromTable(comp, proc, fr) {
    const emp = andrews(comp), [ae1, ae3] = criticalTemps(fr);
    const aust = proc.aust_T, temper = proc.temper_T, cooling = proc.cooling, C = comp.C || 0;
    const atA = at(fr, aust) || {}, atT = temper > 0 ? (at(fr, temper) || {}) : {};
    const checks = [], add = (item, level, detail) => checks.push({ item, level, detail });
    // 1) 가열
    const a = atA.FCC_A1 || 0, f = atA.BCC_A2 || 0, target = Math.max(ae3 || 0, emp.Ac3);
    if (f > 0.02) add("가열 온도", "탈락", `${f0(aust)}°C에서 평형 페라이트가 ${f0(f * 100)}% 남습니다(Ae3≈${f0(ae3)}°C). 완전 오스테나이트화가 안 돼 담금질해도 무른 페라이트가 섞입니다. ${f0(target + 30)}°C 이상을 권장.`);
    else if (aust < target + 20) add("가열 온도", "주의", `${f0(aust)}°C는 Ae3(${f0(ae3)}°C)·Ac3(경험식 ${f0(emp.Ac3)}°C)에 가깝습니다. 가열 속도·유지 시간이 짧으면 오스테나이트화가 덜 될 수 있습니다. 보통 Ac3+30~50°C.`);
    else add("가열 온도", "통과", `${f0(aust)}°C: 오스테나이트 ${f0(a * 100)}% (Ae3≈${f0(ae3)}°C, Ac3≈${f0(emp.Ac3)}°C).`);
    if (aust > target + 120) add("가열 온도", "주의", `Ac3보다 ${f0(aust - target)}°C 높습니다. 결정립이 커져 인성이 떨어질 수 있습니다.`);
    const und = Object.fromEntries(Object.entries(atA).filter(([k, v]) => !["FCC_A1", "BCC_A2", "LIQUID"].includes(k) && v > 0.002));
    if (Object.keys(und).length) add("미고용 탄화물", "참고", `${f0(aust)}°C에서도 남는 상: ${describePhases(und)} (결정립 성장 억제에는 도움)`);
    if ((atA.LIQUID || 0) > 0) add("가열 온도", "탈락", "가열 온도에서 액상이 생깁니다(국부 용융).");
    // 2) 뜨임
    if (temper > 0) {
      const ae1v = ae1 != null ? ae1 : emp.Ac1, ac1 = Math.max(emp.Ac1, ae1v);
      if (temper >= ac1) add("뜨임 온도", "탈락", `${f0(temper)}°C가 Ac1(${f0(emp.Ac1)}°C)·Ae1(${f0(ae1v)}°C) 이상이라 다시 오스테나이트가 생기고, 식으면 새 마르텐사이트가 생겨 뜨임이 안 됩니다.`);
      else if (temper >= ae1v) add("뜨임 온도", "주의", `${f0(temper)}°C는 평형 Ae1(${f0(ae1v)}°C) 이상, 가열 변태점 Ac1(${f0(emp.Ac1)}°C) 아래입니다. 평형으로는 오스테나이트 ${f0((atT.FCC_A1 || 0) * 100)}%까지 생길 수 있어, 오래 유지하거나 노 온도가 오르면 일부가 오스테나이트로 바뀔 수 있습니다.`);
      else {
        add("뜨임 온도", "통과", `${f0(temper)}°C < Ae1 ${f0(ae1v)}°C. 평형 상: ${temper >= 400 ? describePhases(atT) : "400°C 미만은 미리 계산하지 않음"}`);
        if (temper >= ae1v - 20) add("뜨임 온도", "참고", `Ae1까지 ${f0(ae1v - temper)}°C 여유입니다. 노 온도 편차(보통 ±5~10°C)를 고려하세요.`);
      }
      if (temper < 400) add("뜨임 상", "참고", `${f0(temper)}°C는 DB 보정 범위(400°C 이상) 밖이고, 저온 뜨임에서는 평형 탄화물 대신 ε 탄화물·미세 시멘타이트가 생깁니다. 위 평형 상은 경향만 보세요.`);
      if ((atT.M2C || 0) > 0.002 || (atT.MC || 0) > 0.002) add("2차 경화", "참고", "뜨임 온도에서 M2C/MC 탄화물이 안정합니다. 500~600°C 뜨임에서 2차 경화(강도 회복)가 나타날 수 있습니다.");
    }
    // 3) 담금질
    if (cooling >= 2) {
      if (emp.Ms < 200) add("Ms 온도", "주의", `Ms≈${f0(emp.Ms)}°C로 낮습니다. 잔류 오스테나이트가 많이 남거나 담금질 균열 위험이 있습니다.`);
      else add("Ms 온도", "통과", `Ms≈${f0(emp.Ms)}°C (Andrews 경험식).`);
      if (cooling === 3 && C >= 0.35) add("담금질 균열", "주의", `C ${C.toFixed(2)}%강을 물에 담금질하면 균열 위험이 큽니다. 오일 담금질이나 폴리머 담금질을 고려하세요.`);
    }
    const lv = new Set(checks.map(c => c.level));
    const series = {};
    const names = [...new Set(fr.flatMap(d => Object.keys(d)))].sort();
    for (const n of names) series[n] = { label: LAB[n] || n, matrix: ["FCC_A1", "BCC_A2", "LIQUID"].includes(n), y: fr.map(d => Math.round((d[n] || 0) * 1e5) / 1e3) };
    const pct = o => Object.fromEntries(Object.entries(o).map(([k, v]) => [k, Math.round(v * 1e4) / 100]));
    return { verdict: lv.has("탈락") ? "탈락" : lv.has("주의") ? "주의" : "통과", checks, ae1, ae3, emp, temps: PH.temps, series,
      at_aust: pct(atA), at_temper: pct(atT), labels: LAB, source: "table" };
  }
  /* presetComp를 주면 그 (예시 강종) 조성의 상분율로 대신 판정한다(새 조성의 근사 보기). */
  function phaseFor(body, presetComp) {
    const { comp, proc } = clean(body);
    const use = presetComp ? { ...Object.fromEntries(ALL.map(e => [e, 0])), ...presetComp } : comp;
    if (!presetComp && !hasPhase(comp)) return null;
    const fr = PH.byComp[compKey(use)];
    return fr ? phaseFromTable(use, proc, fr) : null;
  }

  /* 역탐색용 빠른 평가: 예측값·구간·적용 범위만 (곡선·민감도 없이 약 1 ms) */
  function quick(comp, proc) {
    const c = {}; for (const e of ALL) c[e] = comp[e] || 0;
    proc = { carburize: 0, cold_drawn: 0, ...proc };
    const r = predictRow(modelX(c, proc));
    const cost = ALL.reduce((a, e) => a + c[e] / 100 * (D.prices[e] || 0), 0) + Math.max(0, 100 - ALL.reduce((a, e) => a + c[e], 0)) / 100 * D.prices.Fe;
    return { ...r, cost, ci: corrosionIndex(c), ce: c.C + c.Mn / 6 + (c.Cr + c.Mo + c.V) / 5 + (c.Ni + c.Cu) / 15, tough: toughness(c, proc) };
  }
  const bounds = Object.fromEntries(ELEMENTS.map(e => [e, [CK.min[fi(e)], CK.max[fi(e)]]]));
  const trainComps = (() => { const seen = new Set(), out = []; for (const r of D.rows) if (!seen.has(r[1])) { seen.add(r[1]); out.push(groupComp(r[1])); } return out; })();
  window.Engine = { ready, predict, phaseFor, hasPhase, nearestPreset, describe, data: D, quick, bounds, trainComps, andrews, ELEMENTS };
})();
