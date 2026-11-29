"""단일 HTML '합금설계_실험실.html' 만들기 (서버 없이 더블클릭으로 열림).

  python build_html.py            → ../합금설계_실험실.html
  python build_html.py --workers 4 --out 다른이름.html

HTML 안에 넣는 것:
- 2단계 강도 모델(랜덤 포레스트 3개 × 300그루)을 이진 압축해 넣음 → 브라우저가 직접 예측 (파이썬과 같은 값)
- 적용 범위 검사용 학습 데이터(표준화 좌표), 실측 데이터, 원소 단가
- 예시 강종 조성마다 미리 계산한 CALPHAD 상분율(400~1000°C) → 예시 강종은 열처리를 바꿔도 상평형 판정을 브라우저가 다시 함
- 3D 결정 구조 뷰어
새 조성의 상평형 계산은 파이썬이 필요합니다(`python app.py`로 열면 버튼으로 계산 가능).
"""
from __future__ import annotations

import argparse
import base64
import gzip
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
STAGE2 = ROOT.parent / "합금설계_2단계"
sys.path.insert(0, str(STAGE2))

from catalog import CATEGORIES, ELEMENT_INFO, ELEMENT_KIDS, GLOSSARY, HELP, PRESETS, PROCESS_INFO, REF_METALS  # noqa: E402
from core import HJ_C, K_NEIGHBORS, REF_TEMPER_H, WIDEN, Z90, Bundle, load_prices  # noqa: E402
from datasets import DATASETS, LOWALLOY_ELEMENTS  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")
WEB = ROOT / "web"
PHASE_CACHE = WEB / "phase_cache.json"
PHASE_T = list(range(400, 1001, 10))
SPEC = DATASETS["lowalloy"]


# ---------------------------------------------------------------------------
# 모델 → 이진
# ---------------------------------------------------------------------------
def export_forest(models: dict) -> tuple[bytes, dict]:
    """노드 배열: feat(int8, 잎 = -1), right(uint16, 자기 위치에서 오른쪽 자식까지 거리), thr(uint16, 특성별 임계값 표 번호),
    잎 값(float32, 잎 순서대로). 왼쪽 자식은 항상 바로 다음 노드(깊이 우선 저장)."""
    nfeat = models["YS"].n_features_in_
    thr_sets = [set() for _ in range(nfeat)]
    for m in models.values():
        for est in m.estimators_:
            t = est.tree_
            for f, th in zip(t.feature, t.threshold):
                if f >= 0:
                    thr_sets[f].add(float(th))
    thr_tables = [sorted(s) for s in thr_sets]
    thr_index = [{v: i for i, v in enumerate(tab)} for tab in thr_tables]
    feat, right, thr, leaves, tree_start = [], [], [], [], []
    meta = {"targets": list(models), "trees": {}, "thresholds": thr_tables}
    pos = 0
    for target, m in models.items():
        meta["trees"][target] = [len(tree_start), len(m.estimators_)]
        for est in m.estimators_:
            t = est.tree_
            n = t.node_count
            tree_start.append(pos)
            cl, cr, ft, th, val = t.children_left, t.children_right, t.feature, t.threshold, t.value[:, 0, 0]
            for i in range(n):
                if cl[i] == -1:
                    feat.append(-1); right.append(0); thr.append(0); leaves.append(val[i])
                else:
                    assert cl[i] == i + 1, "왼쪽 자식이 바로 다음 노드가 아님"
                    assert cr[i] - i < 65536
                    feat.append(int(ft[i])); right.append(int(cr[i] - i)); thr.append(thr_index[ft[i]][float(th[i])])
            pos += n
    parts = [np.array(tree_start, "<i4"), np.array(feat, "i1"), np.array(right, "<u2"),
             np.array(thr, "<u2"), np.array(leaves, "<f4")]
    meta["sections"] = []
    blob = b""
    for name, a in zip(["treeStart", "feat", "right", "thr", "leaves"], parts):
        pad = (-len(blob)) % 4
        blob += b"\0" * pad
        meta["sections"].append([name, a.dtype.str, len(blob), len(a)])
        blob += a.tobytes()
    meta["nodes"] = pos
    return blob, meta


def model_payload(b: Bundle, data) -> dict:
    ck = b.checker
    blob, meta = export_forest(b.models)
    rows = []
    for _, r in data.iterrows():
        rows.append([str(r["grade"]).replace(" Steel", ""), int(r["group"]), int(r["cooling"]), float(r["aust_T"]),
                     float(r["temper_T"]), float(r["size_mm"]), int(r["carburize"] >= 0.5), int(r["cold_drawn"] >= 0.5),
                     float(r["YS"]), float(r["UTS"]), None if np.isnan(r["elong"]) else float(r["elong"])])
    return {
        "forest": base64.b64encode(gzip.compress(blob, 9)).decode("ascii"), "forestMeta": meta,
        "features": SPEC.features, "featureNames": SPEC.elements + [v.name for v in SPEC.process],
        "elements": SPEC.elements,
        "calib": {t: list(v) for t, v in b.calib.items()},
        "smooth": SPEC.extra.get("smooth", {}), "widen": WIDEN, "z90": float(Z90), "k": K_NEIGHBORS,
        "hjC": HJ_C, "refHours": REF_TEMPER_H,
        "checker": {"mean": ck.mean.tolist(), "std": ck.std.tolist(), "min": ck.min.tolist(), "max": ck.max.tolist(),
                    "Z": np.round(ck.Z, 5).tolist(), "ref": np.round(ck.ref, 6).tolist(),
                    "pIn": ck.p_in, "pEdge": ck.p_edge},
        "rows": rows,
        "prices": load_prices(),
        "metrics": {t: {k: round(float(v), 3) for k, v in m.items()} for t, m in b.metrics.items()}
        if isinstance(b.metrics, dict) and all(isinstance(m, dict) for m in b.metrics.values()) else {},
    }


# ---------------------------------------------------------------------------
# 예시 강종
# ---------------------------------------------------------------------------
def presets(data) -> list[dict]:
    out = []
    for name, grade, cat, cooling, temper, note in PRESETS:
        rows = data[(data["grade"] == grade) & (data["carburize"] < 0.5) & (data["cold_drawn"] < 0.5)]
        if rows.empty:
            print(f"  (데이터에 없음, 건너뜀) {grade}")
            continue
        score = ((rows["cooling"] != cooling) * 1000 + (rows["temper_T"] - temper).abs()
                 + (rows["size_mm"] - 25).abs() * 2 + rows["imputed"].astype(str).str.len() * 0.1)
        r = rows.loc[score.idxmin()]
        comp = {e: round(float(r[e]), 4) for e in LOWALLOY_ELEMENTS}
        proc = {"cooling": int(r["cooling"]), "aust_T": float(r["aust_T"]), "temper_T": float(r["temper_T"]),
                "temper_h": 1.0, "size_mm": float(r["size_mm"])}
        out.append({"name": name, "grade": grade, "cat": cat, "note": note, "comp": comp, "proc": proc,
                    "measured": {"YS": float(r["YS"]), "UTS": float(r["UTS"]),
                                 "elong": None if np.isnan(r["elong"]) else float(r["elong"])},
                    "nRows": int(len(data[data["grade"] == grade]))})
    return out


def comp_key(comp: dict) -> str:
    return ",".join(f"{e}={comp.get(e, 0):.4f}" for e in LOWALLOY_ELEMENTS)


def _phase_one(args):
    key, comp = args
    from phase_check import equilibrium_fractions
    t0 = time.time()
    fr = equilibrium_fractions({k: v for k, v in comp.items() if v > 0}, np.array(PHASE_T, float))
    return key, [{k: round(v, 6) for k, v in d.items()} for d in fr], time.time() - t0


def phase_table(ps: list[dict], workers: int) -> dict:
    cache = json.loads(PHASE_CACHE.read_text(encoding="utf-8")) if PHASE_CACHE.exists() else {}
    todo = {comp_key(p["comp"]): p["comp"] for p in ps if comp_key(p["comp"]) not in cache}
    if todo:
        print(f"CALPHAD 상분율 미리 계산: {len(todo)}개 조성 (조성당 20~40초, 작업 {workers}개 병렬)...", flush=True)
        with ProcessPoolExecutor(workers) as ex:
            for i, (key, fr, sec) in enumerate(ex.map(_phase_one, todo.items()), 1):
                cache[key] = fr
                PHASE_CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
                print(f"  [{i}/{len(todo)}] {sec:.0f}초", flush=True)
    return {"temps": PHASE_T, "byComp": {k: cache[k] for k in {comp_key(p["comp"]) for p in ps}}}


# ---------------------------------------------------------------------------
def build(out: Path, workers: int, site: Path | None = None) -> Path:
    """out: 단일 HTML 파일. site가 있으면 웹사이트용 폴더(site/index.html + site/assets/*.js)도 만든다."""
    t0 = time.time()
    b = Bundle.load("lowalloy")
    data = SPEC.loader()
    ps = presets(data)
    from phase_check import PHASE_LABEL
    payload = model_payload(b, data)
    payload.update({"presets": ps, "categories": CATEGORIES, "elementInfo": ELEMENT_INFO, "processInfo": PROCESS_INFO,
                    "phase": phase_table(ps, workers), "phaseLabels": PHASE_LABEL, "refMetals": REF_METALS, "elementKids": ELEMENT_KIDS, "help": HELP, "glossary": GLOSSARY,
                    "built": time.strftime("%Y-%m-%d")})
    src = (WEB / "index.html").read_text(encoding="utf-8")
    js = lambda name: (WEB / name).read_text(encoding="utf-8").replace("</script", "<\\/script")
    data_js = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    names = ["crystal.js", "engine.js", "designer.js", "nlu.js"]
    html = src
    for n in names:
        html = html.replace(f'<script src="{n}"></script>', f"<script>\n{js(n)}\n</script>")
    html = html.replace('<script src="model_data.js"></script>', f"<script>window.MODEL_DATA = {data_js};</script>")
    out.write_text(html, encoding="utf-8")
    print(f"만듦: {out}  ({out.stat().st_size / 1e6:.1f} MB, 예시 강종 {len(ps)}종, {time.time() - t0:.0f}초)")
    if site:
        # 웹사이트: 스크립트를 따로 두어 브라우저가 캐시하게 함 (모델 데이터 약 3.5 MB)
        assets = site / "assets"
        assets.mkdir(parents=True, exist_ok=True)
        ver = time.strftime("%Y%m%d%H%M%S")
        page = src
        for n in names:
            (assets / n).write_text((WEB / n).read_text(encoding="utf-8"), encoding="utf-8")
            page = page.replace(f'<script src="{n}"></script>', f'<script src="assets/{n}?v={ver}"></script>')
        (assets / "model_data.js").write_text(f"window.MODEL_DATA = {data_js};", encoding="utf-8")
        page = page.replace('<script src="model_data.js"></script>', f'<script src="assets/model_data.js?v={ver}"></script>')
        (site / "index.html").write_text(page, encoding="utf-8")
        print(f"웹사이트 화면: {site}")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="합금 설계 실험실 만들기 (단일 HTML + 웹사이트 화면)")
    ap.add_argument("--out", default=str(ROOT.parent / "합금설계_실험실.html"))
    ap.add_argument("--site", nargs="?", const=str(ROOT.parent / "합금설계_웹사이트" / "site"), default=None,
                    help="웹사이트 화면 폴더도 만들기 (기본 ../합금설계_웹사이트/site)")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--phase-only", action="store_true", help="예시 강종 상분율 캐시만 채움")
    args = ap.parse_args()
    if args.phase_only:
        phase_table(presets(SPEC.loader()), args.workers)
    else:
        build(Path(args.out), args.workers, Path(args.site) if args.site else None)
