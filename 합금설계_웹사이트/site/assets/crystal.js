/* 결정 구조 3D 뷰어 (외부 라이브러리 없이 Canvas 2D. 인터넷 없이 동작)
 *
 *  Crystal.build(kind, opts)  → 원자 모델
 *     kind: "fcc"  오스테나이트 (면심입방)
 *           "bain" 담금질 중 Bain 변형: progress 0 = FCC(체심정방 셀로 본 모습) → 1 = 마르텐사이트 BCT
 *           "bcc"  페라이트 (체심입방, 뜨임 후 기지)
 *           "cem"  시멘타이트 Fe3C (사방정계 Pnma)
 *     opts: { C (wt%), wt: {원소: wt%}, n (셀 반복 수), emph (용질 원자 과장 배수), progress, seed }
 *  Crystal.create(host) → 뷰어 { show(model), reset(), setAuto(bool) }
 *
 *  격자상수(Å): FCC a = 3.572 + 0.033·C, BCT a = 2.8664 − 0.0013·C, c = 2.8664 + 0.116·C, BCC a = 2.8665,
 *  Fe3C a = 5.0896, b = 6.7443, c = 4.5248. 합금 원자는 Fe 자리에 무작위로(치환형), 탄소는 팔면체 틈에(침입형) 넣는다.
 */
(function () {
  "use strict";
  const MASS = { Fe: 55.845, C: 12.011, Si: 28.085, Mn: 54.938, Ni: 58.693, Cr: 51.996, Mo: 95.95, V: 50.942,
    Cu: 63.546, B: 10.81, Co: 58.933, W: 183.84, Nb: 92.906, Ti: 47.867, Al: 26.982 };
  const NAME = { Fe: "철", C: "탄소", Si: "규소", Mn: "망간", Ni: "니켈", Cr: "크롬", Mo: "몰리브덴", V: "바나듐",
    Cu: "구리", B: "붕소", Co: "코발트", W: "텅스텐", Nb: "나이오븀", Ti: "타이타늄", Al: "알루미늄" };
  // 원소 정체성 색 (밝은 배경·어두운 배경 모두에서 구분되는 중간 명도)
  const COLOR = { Fe: "#9aa3ad", C: "#2e2e33", Si: "#d4a24c", Mn: "#9a6bd8", Ni: "#38a865", Cr: "#3a86d6",
    Mo: "#16a2a2", V: "#e0584a", Cu: "#d97a33", B: "#e27fb0", Co: "#5466de", W: "#2c5687", Nb: "#97be3c",
    Ti: "#b07a52", Al: "#c9a7e6" };
  const COLOR_DARK = { C: "#e9e6dc", W: "#6f9fd8" };
  const RADIUS = { Fe: 0.56, C: 0.3, B: 0.32 };
  const INTERSTITIAL = new Set(["C", "B"]);

  function atomicFractions(wt) {
    const n = {};
    let fe = 100;
    for (const [e, w] of Object.entries(wt)) { if (w > 0 && MASS[e]) { n[e] = w / MASS[e]; fe -= w; } }
    n.Fe = Math.max(fe, 0) / MASS.Fe;
    const tot = Object.values(n).reduce((s, v) => s + v, 0);
    const x = {};
    for (const e in n) x[e] = n[e] / tot;
    return x;
  }

  function rng(seed) { // mulberry32
    let a = seed >>> 0;
    return () => { a = (a + 0x6D2B79F5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  }
  function shuffled(n, r) { const a = [...Array(n).keys()]; for (let i = n - 1; i > 0; i--) { const j = Math.floor(r() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; } return a; }

  // Pnma 대칭 조작 (시멘타이트)
  const PNMA = [(x, y, z) => [x, y, z], (x, y, z) => [-x + .5, -y, z + .5], (x, y, z) => [-x, y + .5, -z],
    (x, y, z) => [x + .5, -y + .5, -z + .5], (x, y, z) => [-x, -y, -z], (x, y, z) => [x + .5, y, -z + .5],
    (x, y, z) => [x, -y + .5, z], (x, y, z) => [-x + .5, y + .5, z + .5]];
  function orbit(p) {
    const seen = new Map();
    for (const op of PNMA) {
      const q = op(...p).map(v => ((v % 1) + 1) % 1).map(v => Math.round(v * 1e4) / 1e4 % 1);
      seen.set(q.join(","), q);
    }
    return [...seen.values()];
  }
  const CEM_FE = [...orbit([0.0367, 0.25, 0.8402]), ...orbit([0.1816, 0.0666, 0.3374])];
  const CEM_C = orbit([0.8766, 0.25, 0.4398]);

  /* 반쪽 격자 정수 좌표(i,j,k: 0..2n)로 사이트를 만든다. 경계(0과 2n)의 원자도 모두 그려 셀이 닫혀 보이게 한다. */
  function halfGrid(n, metalTest, octaTest) {
    const metal = [], octa = [];
    for (let i = 0; i <= 2 * n; i++) for (let j = 0; j <= 2 * n; j++) for (let k = 0; k <= 2 * n; k++) {
      if (metalTest(i, j, k)) metal.push([i, j, k]);
      else if (octaTest && octaTest(i, j, k)) octa.push([i, j, k]);
    }
    return { metal, octa };
  }

  function build(kind, opts) {
    const C = opts.C || 0, n = Math.max(1, Math.min(4, opts.n || 2)), emph = opts.emph || 1;
    const prog = Math.max(0, Math.min(1, opts.progress == null ? 1 : opts.progress));
    const x = atomicFractions(opts.wt || {});
    const r = rng(opts.seed || 7);
    let a, b, c, sites, info, cellOf;
    const aF = 3.572 + 0.033 * C, aM = 2.8664 - 0.0013 * C, cM = 2.8664 + 0.116 * C;
    if (kind === "fcc") {
      a = b = c = aF;
      sites = halfGrid(n, (i, j, k) => (i + j + k) % 2 === 0, (i, j, k) => (i + j + k) % 2 === 1);
      info = { title: "오스테나이트 γ (면심입방 FCC)", params: `a = ${aF.toFixed(3)} Å`,
        note: "가열 중 상태. 탄소가 팔면체 틈(모서리 가운데·셀 중심)에 잘 녹습니다 (최대 약 2 wt%)." };
    } else if (kind === "bain" || kind === "bcc") {
      if (kind === "bain") {
        a = b = aF / Math.SQRT2 + (aM - aF / Math.SQRT2) * prog;
        c = aF + (cM - aF) * prog;
      } else { a = b = c = 2.8665; }
      const allEven = (i, j, k) => i % 2 === 0 && j % 2 === 0 && k % 2 === 0;
      const allOdd = (i, j, k) => i % 2 === 1 && j % 2 === 1 && k % 2 === 1;
      // z형 팔면체 틈: (½,½,0)과 (0,0,½) — 탄소가 여기만 차지해 c축이 늘어난다(정방성)
      const zOcta = (i, j, k) => (i % 2 === 1 && j % 2 === 1 && k % 2 === 0) || (i % 2 === 0 && j % 2 === 0 && k % 2 === 1);
      sites = halfGrid(n, (i, j, k) => allEven(i, j, k) || allOdd(i, j, k), kind === "bain" ? zOcta : null);
      if (kind === "bain") {
        const pct = Math.round(prog * 100);
        info = { title: prog >= 0.999 ? "마르텐사이트 α′ (체심정방 BCT)" : prog <= 0.001 ? "오스테나이트를 체심정방 셀로 본 모습" : `Bain 변형 진행 중 ${pct}%`,
          params: `a = ${a.toFixed(3)} Å · c = ${c.toFixed(3)} Å · c/a = ${(c / a).toFixed(3)}`,
          note: prog >= 0.999
            ? "급냉으로 빠져나가지 못한 탄소가 z형 팔면체 틈에 갇혀 c축을 늘립니다. 이 뒤틀림이 강도의 원천입니다."
            : "FCC 안에는 c/a = 1.414인 체심정방 셀이 숨어 있습니다. c축이 약 20% 줄고 a축이 약 13% 늘면 마르텐사이트가 됩니다(Bain 변형)." };
      } else {
        info = { title: "페라이트 α (체심입방 BCC)", params: "a = 2.8665 Å",
          note: "뜨임·서냉 후의 기지. 탄소는 거의 녹지 못해(0.02% 이하) 시멘타이트 등 탄화물로 빠져나갑니다." };
      }
    } else if (kind === "cem") {
      a = 5.0896; b = 6.7443; c = 4.5248;
      const metal = [], octa = [];
      for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) for (let k = 0; k < n; k++) {
        for (const p of CEM_FE) metal.push([(p[0] + i), (p[1] + j), (p[2] + k)]);
        for (const p of CEM_C) octa.push([(p[0] + i), (p[1] + j), (p[2] + k)]);
      }
      sites = { metal, octa, frac: true };
      info = { title: "시멘타이트 Fe₃C (사방정계)", params: "a = 5.090 · b = 6.744 · c = 4.525 Å",
        note: "단위 셀 Fe₁₂C₄. 탄소 하나를 Fe 6개가 삼각기둥으로 둘러쌉니다(Fe–C ≈ 2.0 Å). Cr·Mn은 시멘타이트로 모이는 경향이 있습니다." };
    } else throw new Error("unknown kind " + kind);

    const pos = s => sites.frac ? [s[0] * a, s[1] * b, s[2] * c] : [s[0] * a / 2, s[1] * b / 2, s[2] * c / 2];
    const atoms = sites.metal.map(s => ({ el: "Fe", p: pos(s), site: kind === "cem" ? "Fe 자리" : "격자점" }));

    // 치환형 용질 (Fe 자리 대체)
    const counts = {};
    const subs = Object.keys(x).filter(e => e !== "Fe" && !INTERSTITIAL.has(e)).sort((p, q) => x[q] - x[p]);
    if (kind !== "cem") {
      const order = shuffled(atoms.length, r);
      let at = 0;
      for (const e of subs) {
        const expected = x[e] * atoms.length;
        const shown = Math.min(Math.round(expected * emph), atoms.length - at);
        for (let q = 0; q < shown; q++) { const t = atoms[order[at++]]; t.el = e; t.site = "Fe 자리를 대신함(치환형)"; }
        counts[e] = { expected, shown };
      }
    }
    // 침입형 탄소
    if (kind === "cem") {
      for (const s of sites.octa) atoms.push({ el: "C", p: pos(s), site: "삼각기둥 틈" });
      counts.C = { expected: sites.octa.length, shown: sites.octa.length, fixed: true };
    } else if (sites.octa.length) {
      const xc = x.C || 0, metalN = sites.metal.length;
      const expected = xc / Math.max(1 - xc, 1e-9) * metalN;
      const shown = Math.min(Math.round(expected * emph), sites.octa.length);
      const order = shuffled(sites.octa.length, rng((opts.seed || 7) + 101));
      for (let q = 0; q < shown; q++) atoms.push({ el: "C", p: pos(sites.octa[order[q]]), site: "팔면체 틈(침입형)" });
      counts.C = { expected, shown };
    } else if ((x.C || 0) > 0) {
      counts.C = { expected: 0, shown: 0, gone: true };
    }

    // 결합선: 금속–금속 최근접, 탄소–금속 최근접
    const bonds = [];
    const d2 = (p, q) => (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 + (p[2] - q[2]) ** 2;
    let mm, cm;
    if (kind === "fcc") { mm = aF / Math.SQRT2; cm = aF / 2; }
    else if (kind === "cem") { mm = 0; cm = 2.1; }
    else { mm = Math.min(Math.sqrt(2 * a * a + c * c) / 2, a, c); cm = Math.min(c / 2, a / Math.SQRT2); }
    for (let i = 0; i < atoms.length; i++) for (let j = i + 1; j < atoms.length; j++) {
      const ci = atoms[i].el === "C", cj = atoms[j].el === "C";
      if (ci && cj) continue;
      const dd = d2(atoms[i].p, atoms[j].p);
      if (ci || cj) { if (dd < (cm * 1.12) ** 2) bonds.push([i, j, 1]); }
      else if (mm > 0 && dd < (mm * 1.06) ** 2) bonds.push([i, j, 0]);
    }
    return { kind, atoms, bonds, cell: [a, b, c], box: [a * n, b * n, c * n], n, info, counts, emph };
  }

  // ---------------------------------------------------------------- 그리기
  function hexToRgb(h) { const v = parseInt(h.slice(1), 16); return [(v >> 16) & 255, (v >> 8) & 255, v & 255]; }
  function mix(c1, c2, t) { return c1.map((v, i) => Math.round(v + (c2[i] - v) * t)); }
  const rgb = c => `rgb(${c[0]},${c[1]},${c[2]})`;

  function create(host) {
    host.classList.add("xtal");
    const canvas = document.createElement("canvas");
    const tip = document.createElement("div"); tip.className = "xtal-tip";
    host.append(canvas, tip);
    const ctx = canvas.getContext("2d");
    const v = { rotX: -0.42, rotY: 0.72, zoom: 1, auto: true, model: null, hover: -1, proj: [] };
    let drag = null, pinch = null;
    const pointers = new Map();
    host.addEventListener("pointerdown", e => {
      pointers.set(e.pointerId, [e.clientX, e.clientY]);
      host.setPointerCapture(e.pointerId);
      if (pointers.size === 2) { const [p, q] = [...pointers.values()]; pinch = { d: Math.hypot(p[0] - q[0], p[1] - q[1]), z: v.zoom }; drag = null; }
      else { drag = { x: e.clientX, y: e.clientY }; v.auto = false; host.dispatchEvent(new CustomEvent("xtal-auto", { detail: false })); }
      host.classList.add("grabbing");
    });
    host.addEventListener("pointermove", e => {
      if (pointers.has(e.pointerId)) pointers.set(e.pointerId, [e.clientX, e.clientY]);
      if (pinch && pointers.size === 2) { const [p, q] = [...pointers.values()]; v.zoom = Math.max(0.5, Math.min(3, pinch.z * Math.hypot(p[0] - q[0], p[1] - q[1]) / pinch.d)); return; }
      if (drag) { v.rotY += (e.clientX - drag.x) * 0.01; v.rotX += (e.clientY - drag.y) * 0.01; v.rotX = Math.max(-1.5, Math.min(1.5, v.rotX)); drag = { x: e.clientX, y: e.clientY }; tip.style.display = "none"; return; }
      hoverAt(e);
    });
    const end = e => { pointers.delete(e.pointerId); if (pointers.size < 2) pinch = null; if (!pointers.size) { drag = null; host.classList.remove("grabbing"); } };
    host.addEventListener("pointerup", end); host.addEventListener("pointercancel", end);
    host.addEventListener("pointerleave", () => { v.hover = -1; tip.style.display = "none"; });
    host.addEventListener("wheel", e => { e.preventDefault(); v.zoom = Math.max(0.5, Math.min(3, v.zoom * Math.exp(-e.deltaY * 0.0015))); }, { passive: false });
    host.addEventListener("dblclick", () => reset());

    function hoverAt(e) {
      const rect = canvas.getBoundingClientRect(), dpr = canvas.width / Math.max(rect.width, 1);
      const mx = (e.clientX - rect.left) * dpr, my = (e.clientY - rect.top) * dpr;
      let hit = -1;
      for (let q = v.proj.length - 1; q >= 0; q--) { const p = v.proj[q]; if ((p.x - mx) ** 2 + (p.y - my) ** 2 < p.r * p.r) { hit = p.i; break; } }
      v.hover = hit;
      if (hit < 0 || !v.model) { tip.style.display = "none"; return; }
      const at = v.model.atoms[hit];
      tip.innerHTML = `<b>${at.el} · ${NAME[at.el] || at.el}</b><span>${at.site}</span>`;
      tip.style.display = "block";
      const lx = e.clientX - rect.left, ly = e.clientY - rect.top;
      tip.style.left = Math.min(lx + 14, rect.width - tip.offsetWidth - 6) + "px";
      tip.style.top = Math.max(ly - tip.offsetHeight - 10, 6) + "px";
    }

    const size = () => { const dpr = Math.min(window.devicePixelRatio || 1, 2); canvas.width = Math.max(1, host.clientWidth * dpr); canvas.height = Math.max(1, host.clientHeight * dpr); };
    new ResizeObserver(size).observe(host); size();

    function reset() { v.rotX = -0.42; v.rotY = 0.72; v.zoom = 1; }

    function draw() {
      const m = v.model, W = canvas.width, H = canvas.height;
      ctx.clearRect(0, 0, W, H);
      if (!m) return;
      const cs = getComputedStyle(host);
      const dark = (cs.getPropertyValue("--xtal-dark") || "").trim() === "1";
      const bg = hexToRgb((cs.getPropertyValue("--xtal-bg") || "#eeeeea").trim());
      const line = (cs.getPropertyValue("--xtal-line") || "#888").trim();
      const accent = (cs.getPropertyValue("--xtal-accent") || "#2a78d6").trim();
      const [A, B, Cz] = m.box;
      const cx = Math.cos(v.rotX), sx = Math.sin(v.rotX), cy = Math.cos(v.rotY), sy = Math.sin(v.rotY);
      const rot = (x, y, z) => { // 결정 c축을 화면 위쪽으로
        const X = x - A / 2, Y = z - Cz / 2, Z = y - B / 2;
        const x1 = X * cy + Z * sy, z1 = -X * sy + Z * cy;
        return [x1, Y * cx - z1 * sx, Y * sx + z1 * cx];
      };
      const R = Math.hypot(A, B, Cz) / 2;
      const scale = Math.min(W, H) / (R * 2.55) * v.zoom, dist = R * 4.2;
      const proj = p => { const f = dist / (dist - p[2]); return [W / 2 + p[0] * scale * f, H / 2 - p[1] * scale * f, f]; };
      const depthT = z => Math.max(0, Math.min(1, (R - z) / (2 * R))); // 0 = 앞, 1 = 뒤

      // 초격자 상자와 단위 셀
      const box = (a, b, c, o = [0, 0, 0]) => {
        const P = [[0,0,0],[a,0,0],[a,b,0],[0,b,0],[0,0,c],[a,0,c],[a,b,c],[0,b,c]].map(p => proj(rot(p[0] + o[0], p[1] + o[1], p[2] + o[2])));
        ctx.beginPath();
        for (const [i, j] of [[0,1],[1,2],[2,3],[3,0],[4,5],[5,6],[6,7],[7,4],[0,4],[1,5],[2,6],[3,7]]) { ctx.moveTo(P[i][0], P[i][1]); ctx.lineTo(P[j][0], P[j][1]); }
        ctx.stroke();
      };
      const px = W / Math.max(host.clientWidth, 1);
      ctx.lineWidth = 1 * px; ctx.strokeStyle = line; ctx.globalAlpha = 0.45; box(A, B, Cz); ctx.globalAlpha = 1;
      ctx.lineWidth = 1.6 * px; ctx.strokeStyle = accent; ctx.setLineDash([5 * px, 4 * px]); box(...m.cell); ctx.setLineDash([]);

      const rp = m.atoms.map(at => rot(...at.p));
      const pp = rp.map(proj);
      // 결합
      ctx.lineCap = "round";
      for (const [i, j, kind] of m.bonds) {
        const t = depthT((rp[i][2] + rp[j][2]) / 2);
        ctx.strokeStyle = kind ? (dark ? "#d8d4c8" : "#4a4a50") : line;
        ctx.globalAlpha = (kind ? 0.75 : 0.32) * (1 - 0.6 * t);
        ctx.lineWidth = (kind ? 2 : 1.4) * px * pp[i][2];
        ctx.beginPath(); ctx.moveTo(pp[i][0], pp[i][1]); ctx.lineTo(pp[j][0], pp[j][1]); ctx.stroke();
      }
      ctx.globalAlpha = 1;
      // 원자 (먼 것부터)
      const order = rp.map((p, i) => i).sort((p, q) => rp[p][2] - rp[q][2]);
      v.proj = [];
      const highlight = dark ? [255, 255, 255] : [255, 255, 255];
      for (const i of order) {
        const at = m.atoms[i], [x, y, f] = pp[i];
        const rad = (RADIUS[at.el] || 0.6) * scale * f * (at.el !== "Fe" && !INTERSTITIAL.has(at.el) ? 1.08 : 1);
        const t = depthT(rp[i][2]);
        const base0 = hexToRgb((dark && COLOR_DARK[at.el]) || COLOR[at.el] || "#999999");
        const base = mix(base0, bg, 0.55 * t);               // 깊이 안개
        const g = ctx.createRadialGradient(x - rad * 0.38, y - rad * 0.42, rad * 0.05, x, y, rad);
        g.addColorStop(0, rgb(mix(base, highlight, 0.75)));
        g.addColorStop(0.28, rgb(mix(base, highlight, 0.18)));
        g.addColorStop(0.8, rgb(base));
        g.addColorStop(1, rgb(mix(base, [0, 0, 0], 0.35)));
        ctx.fillStyle = g;
        ctx.beginPath(); ctx.arc(x, y, rad, 0, Math.PI * 2); ctx.fill();
        if (i === v.hover) { ctx.lineWidth = 2.5 * px; ctx.strokeStyle = accent; ctx.stroke(); }
        v.proj.push({ i, x, y, r: rad });
      }
      // 축 표시
      const ax = [[1, 0, 0, "a", "#e0584a"], [0, 1, 0, "b", "#38a865"], [0, 0, 1, "c", "#3a86d6"]];
      const o = [44 * px, H - 40 * px];
      ctx.font = `${12 * px}px system-ui, sans-serif`;
      for (const [x, y, z, lab, col] of ax) {
        const q = [x * cy + y * sy, z * cx - (-x * sy + y * cy) * sx];
        ctx.strokeStyle = col; ctx.fillStyle = col; ctx.lineWidth = 2 * px;
        ctx.beginPath(); ctx.moveTo(o[0], o[1]); ctx.lineTo(o[0] + q[0] * 24 * px, o[1] - q[1] * 24 * px); ctx.stroke();
        ctx.fillText(lab, o[0] + q[0] * 32 * px - 3 * px, o[1] - q[1] * 32 * px + 4 * px);
      }
    }

    let last = performance.now();
    function tick(now) {
      const dt = Math.min(64, now - last); last = now;
      if (v.auto) v.rotY += 0.00035 * dt;
      if (host.isConnected && host.offsetParent !== null) draw();
      requestAnimationFrame(tick);
    }
    requestAnimationFrame(tick);

    return {
      show(model) { v.model = model; },
      reset, get auto() { return v.auto; },
      setAuto(on) { v.auto = on; },
    };
  }

  window.Crystal = { build, create, atomicFractions, COLOR, NAME };
})();
