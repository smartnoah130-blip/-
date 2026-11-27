"""3단계 HTML 보고서: 판정표 + 온도별 상분율 그래프 + 열처리 단계별 3D 결정 구조."""
from __future__ import annotations

import html
import json
from pathlib import Path

from phase_check import PHASE_LABEL, PhaseResult

CRYSTAL_JS = Path(__file__).resolve().parent / "web" / "crystal.js"   # 웹앱과 같은 3D 뷰어

# 상 → 고정 색 슬롯 (상 정체성은 항상 같은 색)
MATRIX = ["FCC_A1", "BCC_A2", "LIQUID"]
SLOT = {"FCC_A1": 1, "BCC_A2": 2, "CEMENTITE": 3, "M7C3": 4, "M23C6": 5, "MC": 6, "M2C": 7, "LIQUID": 8}


def _series(res: PhaseResult) -> dict:
    names = sorted({k for d in res.fractions for k in d})
    out = {}
    for n in names:
        out[n] = {"label": PHASE_LABEL.get(n, n), "slot": SLOT.get(n, 8),
                  "matrix": n in MATRIX, "y": [round(d.get(n, 0.0) * 100, 3) for d in res.fractions]}
    return out


def _payload(i: int, item: dict, res: PhaseResult) -> dict:
    proc = res.process
    marks = []
    if res.ae1:
        marks.append({"t": round(res.ae1, 1), "label": "Ae1", "kind": "ref"})
    if res.ae3:
        marks.append({"t": round(res.ae3, 1), "label": "Ae3", "kind": "ref"})
    if proc.get("aust_T"):
        marks.append({"t": proc["aust_T"], "label": "가열", "kind": "proc"})
    t = proc.get("temper_T") or proc.get("pwht_T")
    if t:
        marks.append({"t": t, "label": "뜨임", "kind": "proc"})
    return {"id": i, "temps": res.temps.tolist(), "series": _series(res), "marks": marks,
            "comp": res.composition, "proc": {k: proc.get(k) for k in ("cooling", "aust_T", "temper_T")}}


LEVEL_CLASS = {"통과": "ok", "주의": "warn", "탈락": "bad", "참고": "info"}
LEVEL_ICON = {"통과": "✓", "주의": "!", "탈락": "✕", "참고": "i"}


def build(items: list[tuple[dict, PhaseResult]], title: str = "합금 후보 상평형 검사") -> str:
    payload = [_payload(i, it, r) for i, (it, r) in enumerate(items)]
    cards = []
    for i, (it, r) in enumerate(items):
        comp = html.escape(it.get("composition_text", ""))
        proc = html.escape(it.get("process_text", ""))
        pred = it.get("prediction") or {}
        pred_txt = ""
        if pred:
            lab = {"YS": "항복", "UTS": "인장", "elong": "연신"}
            unit = {"YS": " MPa", "UTS": " MPa", "elong": "%"}
            pred_txt = " · ".join(f"{lab.get(k, k)} {v['mean']:.0f}±{v['half90']:.0f}{unit.get(k, '')}"
                                  for k, v in pred.items())
        rows = "".join(
            f'<tr><td><span class="lv {LEVEL_CLASS[c.level]}">{LEVEL_ICON[c.level]} {c.level}</span></td>'
            f"<td>{html.escape(c.item)}</td><td>{html.escape(c.detail)}</td></tr>" for c in r.checks)
        e = r.emp
        crit = (f"Ae1 {r.ae1:.0f}°C · Ae3 {r.ae3:.0f}°C (CALPHAD 평형)" if r.ae1 and r.ae3 else "Ae1/Ae3 계산 범위 밖") + \
               f" · Ac1 {e['Ac1']:.0f}°C · Ac3 {e['Ac3']:.0f}°C · Ms {e['Ms']:.0f}°C (Andrews 경험식)"
        table_head = "".join(f"<th>{html.escape(s['label'])}</th>" for s in payload[i]["series"].values())
        table_rows = "".join(
            f"<tr><td>{t:.0f}</td>" + "".join(f"<td>{s['y'][j]:.2f}</td>" for s in payload[i]["series"].values()) + "</tr>"
            for j, t in enumerate(payload[i]["temps"]))
        cards.append(f"""
<section class="card" id="c{i}">
  <header class="card-h">
    <div>
      <h2>{html.escape(it.get('label', f'후보 {i + 1}'))}</h2>
      <p class="comp">{comp}</p>
      <p class="proc">{proc}</p>
      {f'<p class="pred">모델 예측: {html.escape(pred_txt)}</p>' if pred_txt else ''}
    </div>
    <span class="verdict {LEVEL_CLASS[r.verdict]}">{LEVEL_ICON[r.verdict]} {r.verdict}</span>
  </header>
  <table class="checks"><thead><tr><th>판정</th><th>항목</th><th>내용</th></tr></thead><tbody>{rows}</tbody></table>
  <p class="crit">{crit}</p>
  <div class="grid">
    <div class="panel">
      <h3>온도별 평형 상분율</h3>
      <div class="legend" id="lg{i}"></div>
      <div class="chart" id="m{i}"><p class="ctitle">기지상 (%)</p></div>
      <div class="chart" id="k{i}"><p class="ctitle">탄화물 등 (%)</p></div>
      <details><summary>표로 보기</summary><div class="tw"><table class="data"><thead><tr><th>°C</th>{table_head}</tr></thead><tbody>{table_rows}</tbody></table></div></details>
    </div>
    <div class="panel">
      <h3>열처리 단계별 결정 구조</h3>
      <div class="tabs" id="tb{i}"></div>
      <div class="viewer" id="v{i}"><div class="vt" id="vt{i}"></div><div class="vhint">드래그: 회전 · 휠: 확대 · 원자에 올리면 이름</div></div>
      <p class="snote" id="sn{i}"></p>
      <p class="skey" id="sk{i}"></p>
    </div>
  </div>
</section>""")

    return TEMPLATE.replace("__TITLE__", html.escape(title)) \
        .replace("__CARDS__", "\n".join(cards)) \
        .replace("__DATA__", json.dumps(payload, ensure_ascii=False))         .replace("__CRYSTAL__", CRYSTAL_JS.read_text(encoding="utf-8"))


def write(path: str | Path, items, title: str = "합금 후보 상평형 검사") -> Path:
    p = Path(path)
    p.write_text(build(items, title), encoding="utf-8")
    return p


TEMPLATE = r"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root {
  color-scheme: light;
  --surface-0: #f4f3ef; --surface-1: #fcfcfb; --border: #dedcd5;
  --text-primary: #0b0b0b; --text-secondary: #52514e; --text-muted: #77756f;
  --grid: #e7e5df;
  --s1: #2a78d6; --s2: #eb6834; --s3: #1baf7a; --s4: #eda100; --s5: #e87ba4; --s6: #008300; --s7: #6250d6; --s8: #e34948;
  --ok: #1b7f3b; --ok-bg: #e5f4e9; --warn: #9a6200; --warn-bg: #fdf1d8; --bad: #b42318; --bad-bg: #fde8e6;
  --info: #3b5b8c; --info-bg: #e8eef8;
  --fe: #8a8f99; --c: #2b2b2b; --cellline: #9b998f; --viewer-bg: #f0efea;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --surface-0: #121211; --surface-1: #1a1a19; --border: #33332f;
    --text-primary: #f0efec; --text-secondary: #c3c2b7; --text-muted: #96958c; --grid: #2a2a27;
    --s1: #3987e5; --s2: #d95926; --s3: #199e70; --s4: #c98500; --s5: #d55181; --s6: #0ca30c; --s7: #9085e9; --s8: #e66767;
    --ok: #5cc27c; --ok-bg: #16301e; --warn: #e6b04a; --warn-bg: #33270f; --bad: #f07a6f; --bad-bg: #3a1714;
    --info: #8fb0e3; --info-bg: #18233a;
    --fe: #a9aeb8; --c: #e8e6df; --cellline: #6c6a63; --viewer-bg: #20201e; --xdark: 1;
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --surface-0: #121211; --surface-1: #1a1a19; --border: #33332f;
  --text-primary: #f0efec; --text-secondary: #c3c2b7; --text-muted: #96958c; --grid: #2a2a27;
  --s1: #3987e5; --s2: #d95926; --s3: #199e70; --s4: #c98500; --s5: #d55181; --s6: #0ca30c; --s7: #9085e9; --s8: #e66767;
  --ok: #5cc27c; --ok-bg: #16301e; --warn: #e6b04a; --warn-bg: #33270f; --bad: #f07a6f; --bad-bg: #3a1714;
  --info: #8fb0e3; --info-bg: #18233a;
  --fe: #a9aeb8; --c: #e8e6df; --cellline: #6c6a63; --viewer-bg: #20201e; --xdark: 1;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--surface-0); color: var(--text-primary);
  font: 15px/1.55 system-ui, -apple-system, "Segoe UI", "Malgun Gothic", sans-serif; }
main { max-width: 1180px; margin: 0 auto; padding: 28px 16px 60px; }
h1 { font-size: 24px; margin: 0 0 6px; letter-spacing: -0.01em; }
.lead { color: var(--text-secondary); margin: 0 0 20px; max-width: 70ch; }
.card { background: var(--surface-1); border: 1px solid var(--border); border-radius: 12px; padding: 20px; margin: 0 0 20px; }
.card-h { display: flex; justify-content: space-between; gap: 16px; align-items: flex-start; }
h2 { font-size: 18px; margin: 0 0 4px; }
h3 { font-size: 14px; margin: 0 0 8px; color: var(--text-secondary); font-weight: 600; }
.comp { font-family: ui-monospace, Consolas, monospace; margin: 0; overflow-wrap: anywhere; }
.proc, .pred { margin: 2px 0 0; color: var(--text-secondary); font-size: 14px; }
.verdict { white-space: nowrap; font-weight: 700; padding: 6px 12px; border-radius: 999px; font-size: 14px; }
.lv { white-space: nowrap; font-weight: 600; padding: 2px 8px; border-radius: 999px; font-size: 12.5px; }
.ok { color: var(--ok); background: var(--ok-bg); } .warn { color: var(--warn); background: var(--warn-bg); }
.bad { color: var(--bad); background: var(--bad-bg); } .info { color: var(--info); background: var(--info-bg); }
table { border-collapse: collapse; width: 100%; }
.checks { margin: 14px 0 6px; font-size: 14px; }
.checks th { text-align: left; color: var(--text-muted); font-weight: 600; font-size: 12.5px; padding: 6px 8px; border-bottom: 1px solid var(--border); }
.checks td { padding: 8px; border-bottom: 1px solid var(--grid); vertical-align: top; }
.checks td:nth-child(2) { white-space: nowrap; color: var(--text-secondary); }
.crit { color: var(--text-muted); font-size: 13px; margin: 6px 0 14px; }
.grid { display: grid; grid-template-columns: 1.25fr 1fr; gap: 16px; }
@media (max-width: 820px) { .grid { grid-template-columns: 1fr; } .card-h { flex-direction: column; } }
.panel { border: 1px solid var(--grid); border-radius: 10px; padding: 14px; min-width: 0; }
.legend { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 13px; color: var(--text-secondary); margin-bottom: 6px; }
.legend i { display: inline-block; width: 14px; height: 3px; border-radius: 2px; vertical-align: middle; margin-right: 6px; }
.chart { position: relative; }
.ctitle { margin: 6px 0 0; font-size: 12px; color: var(--text-muted); }
.chart svg { display: block; width: 100%; height: auto; overflow: visible; }
.tip { position: absolute; pointer-events: none; background: var(--surface-1); border: 1px solid var(--border);
  border-radius: 8px; padding: 6px 9px; font-size: 12.5px; box-shadow: 0 4px 14px rgba(0,0,0,.12); white-space: nowrap; display: none; z-index: 2; }
.tip b { display: block; margin-bottom: 2px; }
.tip span { display: flex; align-items: center; gap: 6px; color: var(--text-secondary); }
.tip i { width: 10px; height: 3px; border-radius: 2px; display: inline-block; }
details { margin-top: 8px; font-size: 13px; } summary { cursor: pointer; color: var(--text-secondary); }
.tw { overflow-x: auto; max-height: 260px; }
.data th, .data td { padding: 3px 8px; text-align: right; border-bottom: 1px solid var(--grid); white-space: nowrap; }
.tabs { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
.tabs button { font: inherit; font-size: 13px; border: 1px solid var(--border); background: var(--surface-1); color: var(--text-secondary);
  padding: 5px 10px; border-radius: 999px; cursor: pointer; }
.tabs button[aria-pressed="true"] { background: var(--text-primary); color: var(--surface-1); border-color: var(--text-primary); }
.viewer { position: relative; height: 330px; border-radius: 10px; background: var(--viewer-bg); overflow: hidden; touch-action: none; cursor: grab;
  --xtal-bg: var(--viewer-bg); --xtal-line: var(--cellline); --xtal-accent: #d4561c; --xtal-dark: 0; }
.viewer.grabbing { cursor: grabbing; }
.viewer canvas { width: 100%; height: 100%; display: block; }
.vt { position: absolute; left: 10px; top: 8px; font-size: 12.5px; color: var(--text-secondary); pointer-events: none; }
.vt b { display: block; color: var(--text-primary); font-size: 13.5px; }
.xtal-tip { position: absolute; display: none; pointer-events: none; background: var(--surface-1); border: 1px solid var(--border); border-radius: 8px; padding: 5px 9px; font-size: 12px; white-space: nowrap; }
.xtal-tip b { display: block; } .xtal-tip span { color: var(--text-muted); }
.skey .chip { display: inline-block; font-size: 12px; border: 1px solid var(--border); border-radius: 999px; padding: 1px 8px; margin: 2px 4px 2px 0; }
.skey .chip i { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 4px; }
.vhint { position: absolute; right: 8px; bottom: 6px; font-size: 11.5px; color: var(--text-muted); }
.snote { font-size: 13px; color: var(--text-secondary); margin: 8px 0 2px; min-height: 3em; }
.skey { font-size: 12.5px; color: var(--text-muted); margin: 0; }
.dot { display: inline-block; width: 10px; height: 10px; border-radius: 50%; vertical-align: -1px; margin: 0 4px 0 8px; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) .viewer { --xtal-dark: 1; --xtal-accent: #f07a3a; } }
:root[data-theme="dark"] .viewer { --xtal-dark: 1; --xtal-accent: #f07a3a; }
footer { color: var(--text-muted); font-size: 13px; }
</style>
</head>
<body>
<main>
  <h1>__TITLE__</h1>
  <p class="lead">후보 조성·열처리를 CALPHAD 평형 계산(pycalphad + MatCalc mc_fe 오픈 DB)과 경험식으로 검사한 결과입니다.
  평형 계산은 충분히 오래 유지했을 때의 상태라, 실제 짧은 열처리와 다를 수 있습니다. <b>참고용</b>이며 실제 성능은 제작과 시험으로 확인해야 합니다.</p>
__CARDS__
  <footer>열역학 DB: MatCalc mc_fe v2.062 (E. Povoden-Karadeniz, TU Wien), ODbL 1.0 / DbCL 1.0. 경험식: K.W. Andrews (1965).</footer>
</main>
<script>
__CRYSTAL__
</script>
<script>
const DATA = __DATA__;
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const NS = "http://www.w3.org/2000/svg";
const el = (tag, attrs = {}, parent) => { const e = document.createElementNS(NS, tag); for (const k in attrs) e.setAttribute(k, attrs[k]); if (parent) parent.appendChild(e); return e; };

function drawChart(host, d, matrix) {
  const series = Object.entries(d.series).filter(([k, s]) => s.matrix === matrix && Math.max(...s.y) > 0.05);
  if (!series.length) { host.insertAdjacentHTML("beforeend", '<p class="ctitle">해당 상 없음</p>'); return; }
  const W = 560, H = matrix ? 210 : 150, m = { l: 40, r: 12, t: matrix ? 40 : 12, b: 26 };
  const ts = d.temps, x0 = ts[0], x1 = ts[ts.length - 1];
  const ymax = matrix ? 100 : Math.max(1, Math.ceil(Math.max(...series.flatMap(([k, s]) => s.y)) * 1.15));
  const X = t => m.l + (t - x0) / (x1 - x0) * (W - m.l - m.r);
  const Y = v => H - m.b - v / ymax * (H - m.t - m.b);
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": matrix ? "기지상 분율" : "탄화물 분율" }, host);
  const ticksY = matrix ? [0, 25, 50, 75, 100] : [0, ymax / 2, ymax];
  for (const v of ticksY) {
    el("line", { x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v), stroke: "var(--grid)", "stroke-width": 1 }, svg);
    el("text", { x: m.l - 6, y: Y(v) + 4, "text-anchor": "end", "font-size": 11, fill: "var(--text-muted)" }, svg).textContent = +v.toFixed(1);
  }
  for (let t = Math.ceil(x0 / 50) * 50; t <= x1; t += 50)
    el("text", { x: X(t), y: H - 8, "text-anchor": "middle", "font-size": 11, fill: "var(--text-muted)" }, svg).textContent = t + "°C";
  // 표시선: 라벨이 가까우면 줄을 바꿔 겹치지 않게
  const placed = [];
  for (const mk of [...d.marks].sort((p, q) => p.t - q.t)) {
    if (mk.t < x0 || mk.t > x1) continue;
    el("line", { x1: X(mk.t), x2: X(mk.t), y1: m.t - 4, y2: H - m.b, stroke: mk.kind === "proc" ? "var(--text-secondary)" : "var(--text-muted)",
      "stroke-width": 1, "stroke-dasharray": mk.kind === "proc" ? "0" : "3 3" }, svg);
    if (!matrix) continue;
    let row = 0;
    while (placed.some(p => p.row === row && Math.abs(p.x - X(mk.t)) < 34)) row++;
    placed.push({ x: X(mk.t), row });
    el("text", { x: X(mk.t) + 3, y: m.t - 6 - row * 12, "font-size": 11, fill: "var(--text-secondary)" }, svg).textContent = mk.label;
  }
  for (const [k, s] of series) {
    const pts = ts.map((t, i) => `${X(t).toFixed(1)},${Y(s.y[i]).toFixed(1)}`).join(" ");
    el("polyline", { points: pts, fill: "none", stroke: `var(--s${s.slot})`, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }, svg);
  }
  const cross = el("line", { y1: m.t, y2: H - m.b, stroke: "var(--text-muted)", "stroke-width": 1, visibility: "hidden" }, svg);
  const dots = series.map(([k, s]) => el("circle", { r: 4, fill: `var(--s${s.slot})`, stroke: "var(--surface-1)", "stroke-width": 2, visibility: "hidden" }, svg));
  const tip = document.createElement("div"); tip.className = "tip"; host.appendChild(tip);
  const hit = el("rect", { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: "transparent" }, svg);
  const move = ev => {
    const r = svg.getBoundingClientRect();
    const px = (ev.clientX - r.left) / r.width * W;
    let i = Math.round((px - m.l) / (W - m.l - m.r) * (ts.length - 1)); i = Math.max(0, Math.min(ts.length - 1, i));
    cross.setAttribute("x1", X(ts[i])); cross.setAttribute("x2", X(ts[i])); cross.setAttribute("visibility", "visible");
    series.forEach(([k, s], j) => { dots[j].setAttribute("cx", X(ts[i])); dots[j].setAttribute("cy", Y(s.y[i])); dots[j].setAttribute("visibility", "visible"); });
    tip.innerHTML = `<b>${ts[i]}°C</b>` + series.map(([k, s]) => `<span><i style="background:var(--s${s.slot})"></i>${s.label} ${s.y[i].toFixed(2)}%</span>`).join("");
    tip.style.display = "block";
    const left = X(ts[i]) / W * r.width;
    tip.style.left = (left > r.width * 0.6 ? left - tip.offsetWidth - 12 : left + 12) + "px";
    tip.style.top = "18px";
  };
  const leave = () => { cross.setAttribute("visibility", "hidden"); dots.forEach(d => d.setAttribute("visibility", "hidden")); tip.style.display = "none"; };
  hit.addEventListener("pointermove", move); hit.addEventListener("pointerleave", leave);
}

function legend(host, d) {
  host.innerHTML = Object.values(d.series).filter(s => Math.max(...s.y) > 0.05)
    .map(s => `<span><i style="background:var(--s${s.slot})"></i>${s.label}</span>`).join("");
}

// ---- 3D 결정 구조: web/crystal.js (외부 라이브러리 없이 Canvas 2D, 오프라인 동작) ----
function stagesFor(p) {
  const st = [{ kind: "fcc", label: `① ${Math.round(p.aust_T || 845)}°C 가열` }];
  if ((p.cooling ?? 2) >= 2) {
    st.push({ kind: "bain", label: "② 담금질" });
    if (p.temper_T > 0) { st.push({ kind: "bcc", label: `③ ${Math.round(p.temper_T)}°C 뜨임 · 기지` }, { kind: "cem", label: "③ 뜨임 · 탄화물" }); }
  } else st.push({ kind: "bcc", label: "② 서냉 후 · 기지" }, { kind: "cem", label: "② 펄라이트 속 탄화물" });
  return st;
}
const viewers = {};
function showStructure(d, s) {
  const v = viewers[d.id] || (viewers[d.id] = Crystal.create(document.getElementById("v" + d.id)));
  const m = Crystal.build(s.kind, { C: d.comp.C || 0, wt: d.comp, n: 2, emph: 5, progress: 1, seed: 11 });
  v.show(m);
  document.getElementById("vt" + d.id).innerHTML = `<b>${m.info.title}</b>${m.info.params}`;
  document.getElementById("sn" + d.id).textContent = m.info.note;
  document.getElementById("sk" + d.id).innerHTML = [["Fe", null], ...Object.entries(m.counts)].map(([el, c]) =>
    `<span class="chip"><i style="background:${Crystal.COLOR[el]}"></i>${el}${c ? (c.fixed ? ` ${c.shown}` : c.gone ? " → 탄화물로" : ` ${c.shown} (실제 ${c.expected.toFixed(1)})`) : ""}</span>`).join("") +
    '<br><span style="font-size:12px">용질 원자는 5배 강조해 그렸습니다(괄호 안이 실제 비율 개수).</span>';
}
DATA.forEach(d => {
  legend(document.getElementById("lg" + d.id), d);
  drawChart(document.getElementById("m" + d.id), d, true);
  drawChart(document.getElementById("k" + d.id), d, false);
  const tabs = document.getElementById("tb" + d.id);
  const st = stagesFor(d.proc);
  const NAMES = { fcc: "오스테나이트", bain: "마르텐사이트", bcc: "페라이트", cem: "시멘타이트" };
  st.forEach((s, j) => {
    const btn = document.createElement("button");
    btn.textContent = `${s.label}: ${NAMES[s.kind]}`;
    btn.setAttribute("aria-pressed", j === 0 ? "true" : "false");
    btn.onclick = () => { tabs.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", "false")); btn.setAttribute("aria-pressed", "true"); showStructure(d, s); };
    tabs.appendChild(btn);
  });
  // 화면에 보일 때 3D를 만든다
  new IntersectionObserver((ents, obs) => { if (ents[0].isIntersecting) { showStructure(d, st[0]); obs.disconnect(); } })
    .observe(document.getElementById("v" + d.id));
});
</script>
</body>
</html>
"""
