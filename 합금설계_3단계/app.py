"""합금 설계 실험실 + 새 조성 상평형 계산 서버.

평소에는 '합금설계_실험실.html'을 더블클릭해 열면 됩니다(서버 필요 없음).
이 서버로 열면 같은 화면에서 '새 조성'의 CALPHAD 상평형 계산 버튼까지 쓸 수 있습니다.

실행:
  python app.py            → http://127.0.0.1:8765 (브라우저가 자동으로 열림)
  python app.py --port 9000 --no-open

- 강도 예측: 2단계 저합금강 모델 (0.5초 이내)
- 상평형: 3단계 CALPHAD 계산 (10~20초, 버튼을 눌렀을 때만)
외부 라이브러리 없이 파이썬 표준 http.server로 돌아가며, 이 컴퓨터(127.0.0.1)에서만 접속할 수 있습니다.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
STAGE2 = ROOT.parent / "합금설계_2단계"
sys.path.insert(0, str(STAGE2))

from core import (REF_TEMPER_H, Bundle, confidence, corrosion_index, equivalent_temper_T,  # noqa: E402
                  load_prices, toughness_warnings)
from datasets import DATASETS, LOWALLOY_ELEMENTS  # noqa: E402

from phase_check import PHASE_LABEL, andrews, check  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

WEB = ROOT / "web"
SPEC = DATASETS["lowalloy"]
EXTRA_ELEMENTS = ["Co", "W", "Nb", "Ti", "Al"]          # 상평형 계산에만 쓰는 원소
ALL_ELEMENTS = LOWALLOY_ELEMENTS + EXTRA_ELEMENTS
CURVE_T = [0] + list(range(150, 726, 25))               # 뜨임 곡선 (0 = 뜨임 없음)
COOLING_NAME = {0: "노냉(풀림)", 1: "공냉(노멀라이징)", 2: "오일 담금질", 3: "수냉 담금질"}

# 입력 허용 범위 (화면 슬라이더와 같음). 학습 범위 밖이어도 계산은 하고 경고한다.
LIMITS = {"C": (0, 1.5), "Si": (0, 3), "Mn": (0, 3), "Ni": (0, 6), "Cr": (0, 6), "Mo": (0, 2), "V": (0, 1),
          "Cu": (0, 2), "B": (0, 0.01), "Co": (0, 5), "W": (0, 5), "Nb": (0, 0.2), "Ti": (0, 0.2), "Al": (0, 1.5),
          "aust_T": (700, 1100), "temper_T": (0, 750), "temper_h": (0.1, 100), "size_mm": (5, 300)}

# ---------------------------------------------------------------------------
# 실존 강종 예시: 데이터의 공칭 조성 + 대표 열처리 1건(실측값 포함)
#   (강종 이름, 데이터의 grade, 원하는 냉각, 원하는 뜨임 온도, 용도 설명)
# ---------------------------------------------------------------------------
PRESETS = [
    ("1020", "AISI 1020 Steel", 1, 0, "저탄소 구조용강. 용접·가공이 쉽고 침탄 부품의 바탕재로 씁니다."),
    ("S45C (≈1045)", "JIS S45C Steel", 1, 0, "한국·일본에서 가장 흔한 기계 구조용 중탄소강. 축, 핀, 기어."),
    ("1080", "AISI 1080 Steel", 2, 425, "고탄소강. 스프링, 와이어, 칼날."),
    ("1095", "AISI 1095 Steel", 2, 370, "고탄소강. 칼날, 공구, 판스프링. 경도는 높지만 인성이 낮습니다."),
    ("4130", "AISI 4130 Steel", 3, 540, "Cr-Mo강. 자전거·항공기 튜브, 압력 용기. 용접성이 좋습니다."),
    ("4140", "AISI 4140 Steel", 2, 540, "Cr-Mo 범용 고강도강. 축, 볼트, 기어."),
    ("4340", "AISI 4340 Steel", 2, 540, "Ni-Cr-Mo강. 굵은 단면도 속까지 경화. 착륙 장치, 크랭크축."),
    ("5160", "AISI 5160 Steel", 2, 480, "Cr 스프링강. 자동차 판스프링, 도검."),
    ("6150", "AISI 6150 Steel", 2, 540, "Cr-V강. 스프링, 공구, 고강도 축."),
    ("8620", "AISI 8620 Steel", 2, 0, "Ni-Cr-Mo 침탄용강. 표면을 침탄해 기어·캠축에 씁니다."),
    ("9255", "AISI 9255 Steel", 2, 480, "Si-Mn 스프링강. 코일 스프링, 정(끌)."),
    ("E9310", "AISI E9310 Steel", 2, 0, "고Ni 침탄강. 항공기 기어처럼 인성이 중요한 부품."),
    ("S5 공구강", "AISI Type S5 Tool Steel", 2, 205, "충격용 공구강(Si-Mn-Mo). 끌, 펀치."),
    ("W1 공구강", "AISI Type W1 Tool Steel", 3, 205, "수냉 공구강. 단순 탄소 공구강."),
]

_bundle: Bundle | None = None
_data = None
_prices = None
_phase_cache: dict[str, dict] = {}
_phase_lock = threading.Lock()


def bundle() -> Bundle:
    global _bundle, _data, _prices
    if _bundle is None:
        _bundle = Bundle.load("lowalloy")
        _data = SPEC.loader()
        _prices = load_prices()
    return _bundle


# ---------------------------------------------------------------------------
# 입력 정리
# ---------------------------------------------------------------------------
def clean_input(body: dict) -> tuple[dict, dict]:
    comp_in = body.get("comp", {}) or {}
    comp = {}
    for e in ALL_ELEMENTS:
        lo, hi = LIMITS[e]
        comp[e] = float(min(max(float(comp_in.get(e, 0) or 0), lo), hi))
    if sum(comp.values()) > 40:
        raise ValueError("합금 원소 합이 40%를 넘습니다. 이 도구는 철강(Fe 기지)용입니다.")
    p = body.get("proc", {}) or {}
    proc = {
        "cooling": int(min(max(int(p.get("cooling", 2)), 0), 3)),
        "aust_T": float(min(max(float(p.get("aust_T", 845)), LIMITS["aust_T"][0]), LIMITS["aust_T"][1])),
        "temper_T": float(min(max(float(p.get("temper_T", 0) or 0), 0), LIMITS["temper_T"][1])),
        "temper_h": float(min(max(float(p.get("temper_h", 1) or 1), LIMITS["temper_h"][0]), LIMITS["temper_h"][1])),
        "size_mm": float(min(max(float(p.get("size_mm", 25)), LIMITS["size_mm"][0]), LIMITS["size_mm"][1])),
        "carburize": 0.0, "cold_drawn": 0.0,
    }
    return comp, proc


def model_x(comp: dict, proc: dict, temper_T: float | None = None) -> np.ndarray:
    q = dict(proc)
    if temper_T is not None:
        q["temper_T"] = temper_T
    if q["temper_T"] > 0:
        q["temper_T"] = float(equivalent_temper_T(q["temper_T"], q["temper_h"]))
    return np.array([comp[e] for e in SPEC.elements] + [q[v.key] for v in SPEC.process], float)


# ---------------------------------------------------------------------------
# 예측
# ---------------------------------------------------------------------------
def predict(body: dict) -> dict:
    b = bundle()
    comp, proc = clean_input(body)
    x = model_x(comp, proc)
    X = np.vstack([x] + [model_x(comp, proc, t) for t in CURVE_T])
    p = b.predict(X)
    z = 1.645

    def stat(t, i):
        m, s = float(p[t][0][i]), float(p[t][1][i])
        return {"mean": round(m, 1), "lo": round(max(m - z * s, 0), 1), "hi": round(m + z * s, 1)}

    pred = {t: stat(t, 0) for t in SPEC.targets}
    curve = {"T": CURVE_T, **{t: [stat(t, i + 1) for i in range(len(CURVE_T))] for t in SPEC.targets},
             "level": [str(v) for v in p["level"][1:]]}
    level = str(p["level"][0])
    names = SPEC.elements + [v.name for v in SPEC.process]
    out_range = b.checker.out_of_range(x, names)
    extra = [e for e in EXTRA_ELEMENTS if comp[e] > 0]

    warns = []
    if extra:
        warns.append(f"{', '.join(extra)}은(는) 강도 모델에 없는 원소라 강도 예측에서는 무시합니다(상평형 계산에는 반영).")
    if out_range:
        warns.append("학습 범위 밖: " + "; ".join(out_range))
    if pred["YS"]["mean"] > pred["UTS"]["mean"]:
        warns.append("예측 항복강도가 인장강도보다 높습니다(물리적으로 불가능). 둘 다 불확실합니다.")
    if level == "바깥":
        warns.append("학습 데이터와 매우 다른 조건이라 예측을 믿기 어렵습니다.")
    if proc["cooling"] <= 1 and proc["temper_T"] > 0:
        warns.append("풀림·노멀라이징 뒤의 뜨임은 보통 하지 않습니다. 데이터에 거의 없는 조합입니다.")
    warns += [f"[인성] {w}" for w in toughness_warnings("lowalloy", comp, proc)]

    # 가장 비슷한 실측 + 같은 강종의 실측 점들(뜨임 곡선 위에 찍음)
    d = _data
    row = d.iloc[b.checker.nearest(x)]
    comp_gap = max(abs(row[e] - comp[e]) for e in SPEC.elements)
    nearest = {"grade": str(row["grade"]).replace(" Steel", ""), "process": SPEC.describe_process(
        {v.key: row[v.key] for v in SPEC.process}), "YS": float(row["YS"]), "UTS": float(row["UTS"]),
        "elong": None if np.isnan(row["elong"]) else float(row["elong"]), "same_comp": bool(comp_gap < 0.03)}
    measured = []
    if comp_gap < 0.03:
        same = d[(d["group"] == row["group"]) & (d["cooling"] == proc["cooling"])
                 & ((d["size_mm"] - proc["size_mm"]).abs() <= 15) & (d["carburize"] < 0.5) & (d["cold_drawn"] < 0.5)]
        for _, r in same.iterrows():
            measured.append({"T": float(r["temper_T"]), "YS": float(r["YS"]), "UTS": float(r["UTS"]),
                             "elong": None if np.isnan(r["elong"]) else float(r["elong"]),
                             "size": float(r["size_mm"])})

    breakdown = []
    for e in ALL_ELEMENTS:
        if comp[e] > 0 and e in _prices:
            breakdown.append({"el": e, "usd": round(comp[e] / 100 * _prices[e], 4)})
    fe = max(0.0, 100 - sum(comp.values()))
    breakdown.append({"el": "Fe", "usd": round(fe / 100 * _prices.get("Fe", 0), 4)})
    breakdown.sort(key=lambda r: -r["usd"])
    cost = sum(r["usd"] for r in breakdown)

    emp = andrews(comp)
    ce = comp["C"] + comp["Mn"] / 6 + (comp["Cr"] + comp["Mo"] + comp["V"]) / 5 + (comp["Ni"] + comp["Cu"]) / 15
    eq_T = float(equivalent_temper_T(proc["temper_T"], proc["temper_h"])) if proc["temper_T"] > 0 else 0.0
    return {
        "comp": comp, "proc": proc, "process_text": SPEC.describe_process(proc),
        "pred": pred, "curve": curve, "level": level,
        "percentile": round(b.checker.percentile(float(p["dist"][0])), 0),
        "confidence": confidence(level, out_range, []), "warnings": warns,
        "nearest": nearest, "measured": measured,
        "cost": round(cost, 3), "cost_breakdown": breakdown,
        "corrosion_index": round(corrosion_index(comp), 2),
        "andrews": {k: round(v, 0) for k, v in emp.items()}, "CE": round(ce, 3),
        "temper_eq_T": round(eq_T, 0), "cooling_name": COOLING_NAME[proc["cooling"]],
    }


# ---------------------------------------------------------------------------
# 상평형 (느림: 결과를 캐시)
# ---------------------------------------------------------------------------
def phase(body: dict) -> dict:
    comp, proc = clean_input(body)
    key = json.dumps([comp, proc], sort_keys=True)
    with _phase_lock:
        if key in _phase_cache:
            return _phase_cache[key]
    c = {k: v for k, v in comp.items() if v > 0}
    res = check(c, proc)
    series = {}
    for n in sorted({k for d in res.fractions for k in d}):
        series[n] = {"label": PHASE_LABEL.get(n, n), "matrix": n in ("FCC_A1", "BCC_A2", "LIQUID"),
                     "y": [round(d.get(n, 0.0) * 100, 3) for d in res.fractions]}
    out = {
        "verdict": res.verdict,
        "checks": [{"level": k.level, "item": k.item, "detail": k.detail} for k in res.checks],
        "ae1": res.ae1, "ae3": res.ae3, "emp": res.emp,
        "temps": res.temps.tolist(), "series": series,
        "at_aust": {k: round(v * 100, 2) for k, v in res.at_aust.items()},
        "at_temper": {k: round(v * 100, 2) for k, v in res.at_temper.items()},
        "labels": PHASE_LABEL,
    }
    with _phase_lock:
        _phase_cache[key] = out
    return out


def presets() -> list[dict]:
    bundle()
    d = _data
    out = []
    for name, grade, cooling, temper, note in PRESETS:
        rows = d[(d["grade"] == grade) & (d["carburize"] < 0.5) & (d["cold_drawn"] < 0.5)]
        if rows.empty:
            continue
        score = ((rows["cooling"] != cooling) * 1000 + (rows["temper_T"] - temper).abs()
                 + (rows["size_mm"] - 25).abs() * 2 + rows["imputed"].astype(str).str.len() * 0.1)
        r = rows.loc[score.idxmin()]
        comp = {e: round(float(r[e]), 4) for e in LOWALLOY_ELEMENTS}
        proc = {"cooling": int(r["cooling"]), "aust_T": float(r["aust_T"]), "temper_T": float(r["temper_T"]),
                "temper_h": 1.0, "size_mm": float(r["size_mm"])}
        out.append({"name": name, "grade": grade, "note": note, "comp": comp, "proc": proc,
                    "process_text": SPEC.describe_process({**proc, "carburize": 0, "cold_drawn": 0}),
                    "measured": {"YS": float(r["YS"]), "UTS": float(r["UTS"]),
                                 "elong": None if np.isnan(r["elong"]) else float(r["elong"])}})
    return out


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
HTML = ROOT.parent / "합금설계_실험실.html"   # build_html.py가 만든 단일 HTML (예측은 브라우저가 직접 함)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # 조용히
        pass

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False, allow_nan=False, default=float).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            return self._send(200, HTML.read_bytes(), "text/html; charset=utf-8")
        if path == "/api/presets":
            return self._json(200, presets())
        self._send(404, b"not found", "text/plain")

    def do_POST(self):
        path = self.path.split("?")[0]
        try:
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(n) or b"{}")
            if path == "/api/predict":
                return self._json(200, _nan_to_none(predict(body)))
            if path == "/api/phase":
                return self._json(200, _nan_to_none(phase(body)))
            self._send(404, b"not found", "text/plain")
        except ValueError as e:
            self._json(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self._json(500, {"error": f"{type(e).__name__}: {e}"})


def _nan_to_none(o):
    if isinstance(o, dict):
        return {k: _nan_to_none(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_nan_to_none(v) for v in o]
    if isinstance(o, (float, np.floating)):
        return None if not np.isfinite(o) else float(o)
    if isinstance(o, np.integer):
        return int(o)
    return o


def main() -> None:
    ap = argparse.ArgumentParser(description="합금 설계 실험실 (로컬 웹앱)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-open", action="store_true", help="브라우저를 자동으로 열지 않음")
    args = ap.parse_args()
    if not HTML.exists():
        import build_html
        build_html.build(HTML, 4)
    print("모델을 불러오는 중...", flush=True)
    bundle()
    url = f"http://127.0.0.1:{args.port}/"
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"합금 설계 실험실: {url}  (끝내려면 Ctrl+C)", flush=True)
    if not args.no_open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
