"""2단계 역방향 탐색: 목표 성질과 제약 → 후보 조성 + 열처리 조건.

결과는 세 갈래입니다.
  ① 새 조성 후보      : 정방향 모델을 평가 함수로 쓰는 유전 알고리즘
  ② 실존 강종 + 열처리 : 데이터에 있는 AISI 강종마다 가장 좋은 열처리를 찾고 실측 근거를 붙임
  ③ 규격 보증 강종     : ASTM 규격 최소값(보증값)이 목표를 넘는 강종 (Cr 9%까지)

예:
  python design.py --min-yield 800 --min-elong 15
  python design.py --min-yield 800 --min-elong 15 --exclude Ni,Mo --max-cost 0.65 --size 75
  python design.py --min-yield 350 --min-corrosion-index 6 --quench any
  python design.py --data weld --min-yield 550 --min-elong 24
"""
from __future__ import annotations

import argparse
import sys
import time

import numpy as np
import pandas as pd
from scipy.stats import norm

from core import (DISCLAIMER, REF_TEMPER_H, Bundle, canonical, confidence, corrosion_index,
                  cost_breakdown, equivalent_temper_T, format_composition, in_tme_window,
                  load_prices, material_cost, toughness_warnings)
from datasets import DATASETS, DEFAULT, load_spec_catalog

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")
DOMAIN_WEIGHT = {"안쪽": 1.0, "경계": 0.6, "바깥": 0.05}
QUENCH = {"oil": (2,), "water": (3,), "any": (2, 3), "normalize": (1,), "all": (0, 1, 2, 3)}
LABEL = {"YS": "항복강도", "UTS": "인장강도", "elong": "연신율"}
UNIT = {"YS": "MPa", "UTS": "MPa", "elong": "%"}


# ---------------------------------------------------------------------------
# 탐색 공간
# ---------------------------------------------------------------------------
class Space:
    def __init__(self, spec, data, args):
        self.spec = spec
        self.names = spec.features
        n_el = len(spec.elements)
        lo = data[self.names].min().to_numpy(float)
        hi = data[self.names].max().to_numpy(float)
        self.kind = ["range"] * n_el
        self.zero_ok = [False] * n_el
        self.choices: dict[int, tuple] = {}
        self.step = [spec.element_step.get(e, 0.01) for e in spec.elements]

        lo[:n_el] = 0.0
        self.excluded = {canonical(e) for e in (args.exclude.split(",") if args.exclude else []) if e}
        unknown = self.excluded - set(spec.elements)
        if unknown:
            print(f"참고: {', '.join(sorted(unknown))}은(는) 이 데이터에 없는 원소라 원래 쓰이지 않습니다.")
        self.bounds = {}
        for b in args.bound or []:
            sym, _, rng = b.partition("=")
            a, _, z = rng.partition(":")
            sym = canonical(sym)
            if sym not in spec.elements:
                sys.exit(f"--bound: '{sym}'은(는) 이 데이터의 원소가 아닙니다 ({', '.join(spec.elements)})")
            i = spec.elements.index(sym)
            lo[i], hi[i] = float(a), float(z)
            self.bounds[sym] = (float(a), float(z))
        for e in self.excluded & set(spec.elements):
            i = spec.elements.index(e)
            lo[i] = hi[i] = 0.0

        fixed = dict(kv.split("=") for kv in (args.fix or []))
        for j, p in enumerate(spec.process):
            i = n_el + j
            self.step.append(p.step)
            self.zero_ok.append(p.zero_ok)
            if p.key in fixed:
                self.kind.append("fixed")
                lo[i] = hi[i] = float(fixed[p.key])
            elif p.kind == "fixed":
                self.kind.append("fixed")
                lo[i] = hi[i] = p.default
            elif p.kind == "choice":
                self.kind.append("choice")
                self.choices[i] = p.choices
            else:
                self.kind.append("range")
                lo[i], hi[i] = p.lo, p.hi
        if spec.key == "lowalloy":
            i = self.names.index("cooling")
            if "cooling" not in fixed:
                self.choices[i] = QUENCH[args.quench]
            if args.size is not None:
                k = self.names.index("size_mm")
                lo[k] = hi[k] = args.size
            if args.no_temper:
                k = self.names.index("temper_T")
                self.kind[k] = "fixed"
                lo[k] = hi[k] = 0.0
        self.lo, self.hi = lo, hi
        self.span = np.maximum(hi - lo, 1e-9)

    def repair(self, X: np.ndarray) -> np.ndarray:
        X = np.clip(X, self.lo, self.hi)
        for i, k in enumerate(self.kind):
            if k == "fixed":
                X[:, i] = self.lo[i]
            elif i in self.choices:
                ch = np.array(self.choices[i], float)
                X[:, i] = ch[np.abs(X[:, i][:, None] - ch[None, :]).argmin(axis=1)]
        if self.spec.key == "lowalloy":  # 풀림(노냉)한 강은 뜨임하지 않는다
            ic, it = self.names.index("cooling"), self.names.index("temper_T")
            X[X[:, ic] == 0, it] = 0.0
        if self.spec.hj:  # 용접 PWHT: 온도와 시간 중 하나가 0이면 둘 다 0
            a, b = (self.names.index(k) for k in self.spec.hj)
            none = (X[:, a] <= 0) | (X[:, b] <= 0)
            X[none, a] = 0
            X[none, b] = 0
        return X

    def random(self, n: int, rng: np.random.Generator) -> np.ndarray:
        X = self.lo + rng.random((n, len(self.lo))) * (self.hi - self.lo)
        for i, z in enumerate(self.zero_ok):
            if z and self.kind[i] == "range":
                X[rng.random(n) < 0.15, i] = 0.0
        return self.repair(X)

    def round(self, X: np.ndarray) -> np.ndarray:
        step = np.array(self.step)
        R = np.round(X / step) * step
        same = self.lo == self.hi
        R[:, same] = self.lo[same]
        return self.repair(R)

    def mutate(self, X: np.ndarray, rng: np.random.Generator, rate: float = 0.25) -> np.ndarray:
        X = X + (rng.random(X.shape) < rate) * rng.normal(0, 0.12, X.shape) * self.span
        n_el = len(self.spec.elements)
        for i in range(X.shape[1]):
            flip = rng.random(len(X)) < 0.05
            if self.kind[i] == "range" and (self.zero_ok[i] or i < n_el):
                X[flip & (X[:, i] > 0), i] = 0.0
                if self.zero_ok[i]:
                    revive = flip & (X[:, i] <= 0)
                    X[revive, i] = self.lo[i] + rng.random(revive.sum()) * (self.hi[i] - self.lo[i])
            if i in self.choices:
                pick = rng.random(len(X)) < rate
                X[pick, i] = rng.choice(self.choices[i], pick.sum())
        return X


# ---------------------------------------------------------------------------
# 평가
# ---------------------------------------------------------------------------
class Objective:
    def __init__(self, bundle: Bundle, goals, args, prices):
        self.b, self.goals, self.prices = bundle, goals, prices
        self.spec = bundle.spec
        self.n_el = len(self.spec.elements)
        self.max_cost = args.max_cost
        self.min_ci = args.min_corrosion_index
        self.prefer = args.prefer
        self.allow_brittle = args.allow_brittle
        self.temper_h = getattr(args, "temper_time", REF_TEMPER_H)

    def to_model(self, X: np.ndarray) -> np.ndarray:
        """뜨임 시간이 1시간이 아니면 Hollomon-Jaffe로 1시간 기준 온도로 바꿔 모델에 넣는다."""
        if self.spec.key != "lowalloy" or self.temper_h == REF_TEMPER_H:
            return X
        X = X.copy()
        j = self.spec.features.index("temper_T")
        X[:, j] = equivalent_temper_T(X[:, j], self.temper_h)
        return X

    def evaluate(self, X: np.ndarray) -> dict:
        p = self.b.predict(self.to_model(X))
        prob = np.ones(len(X))
        overshoot = np.zeros(len(X))
        for t, op, v in self.goals:
            mean, sigma = p[t]
            z = (mean - v) / sigma if op == ">=" else (v - mean) / sigma
            prob *= norm.cdf(z)
            if op == ">=" and t in ("YS", "UTS"):
                overshoot += np.maximum(0, mean / v - 1.2)
        dom = np.vectorize(DOMAIN_WEIGHT.get)(p["level"])
        physical = np.where(p["YS"][0] <= p["UTS"][0], 1.0, 0.3)
        tough = np.ones(len(X))
        if self.spec.key == "lowalloy" and not self.allow_brittle:
            f = self.spec.features
            T, cool = X[:, f.index("temper_T")], X[:, f.index("cooling")]
            tough = np.where(in_tme_window(T, cool) | ((cool >= 2) & (T == 0)), 0.3, 1.0)
        cost = material_cost(X[:, : self.n_el], self.spec.elements, self.prices)
        ci = np.array([corrosion_index(dict(zip(self.spec.elements, x[: self.n_el]))) for x in X])

        score = prob * dom * physical * tough
        elong = p["elong"][0]
        if self.prefer == "balanced":
            score = score * np.exp(-3 * overshoot) + 0.002 * elong - 0.002 * cost
        elif self.prefer == "cost":
            score = score - 0.3 * cost
        elif self.prefer == "strength":
            score = score + 0.0002 * p["YS"][0]
        elif self.prefer == "ductility":
            score = score + 0.01 * elong
        bad = np.zeros(len(X), bool)
        if self.max_cost is not None:
            bad |= cost > self.max_cost
        if self.min_ci is not None:
            bad |= ci < self.min_ci
        score = np.where(bad, -1.0, score)
        return {"score": score, "prob": prob, "cost": cost, "ci": ci, "pred": p}


def run_ga(space: Space, obj: Objective, data, rng, pop: int, gens: int):
    spec = space.spec
    n_seed = pop // 2
    seeds = data[spec.features].to_numpy(float)[rng.integers(0, len(data), n_seed)]
    P = np.vstack([space.repair(space.mutate(seeds, rng, 0.15)), space.random(pop - n_seed, rng)])
    f = obj.evaluate(P)["score"]
    archive_X, archive_f = [P], [f]
    n_elite = max(2, pop // 20)
    for g in range(gens):
        elite = np.argsort(f)[::-1][:n_elite]
        a = rng.integers(0, pop, (pop - n_elite, 3))
        pa = a[np.arange(len(a)), f[a].argmax(axis=1)]
        b = rng.integers(0, pop, (pop - n_elite, 3))
        pb = b[np.arange(len(b)), f[b].argmax(axis=1)]
        mask = rng.random((len(pa), P.shape[1])) < 0.5
        child = space.repair(space.mutate(np.where(mask, P[pa], P[pb]), rng))
        P = np.vstack([P[elite], child])
        f = np.concatenate([f[elite], obj.evaluate(child)["score"]])
        archive_X.append(child)
        archive_f.append(f[n_elite:])
    return np.vstack(archive_X), np.concatenate(archive_f)


def pick_diverse(space: Space, obj: Objective, X: np.ndarray, f: np.ndarray, n: int):
    top = np.argsort(f)[::-1][: max(400, n * 40)]
    R = np.unique(space.round(X[top]), axis=0)
    ev = obj.evaluate(R)
    order = np.argsort(ev["score"])[::-1]
    Z = obj.b.checker.z(R)
    chosen = []
    for i in order:
        if ev["score"][i] < 0:
            break
        if all(np.linalg.norm(Z[i] - Z[j]) > 0.6 for j in chosen):
            chosen.append(i)
        if len(chosen) == n:
            break
    return R, ev, chosen


# ---------------------------------------------------------------------------
# ② 실존 강종 + 최적 열처리
# ---------------------------------------------------------------------------
def real_grades(space: Space, obj: Objective, data: pd.DataFrame, n: int):
    spec = space.spec
    f = spec.features
    n_el = len(spec.elements)
    comps = data.groupby("group").agg(
        {**{e: "first" for e in spec.elements}, "grade": lambda s: ", ".join(sorted(set(s))[:3])})
    keep = np.ones(len(comps), bool)
    for e in space.excluded & set(spec.elements):
        keep &= comps[e].to_numpy() <= 0.05
    for e, (a, z) in space.bounds.items():
        keep &= (comps[e].to_numpy() >= a - 1e-9) & (comps[e].to_numpy() <= z + 1e-9)
    comps = comps[keep]
    if comps.empty:
        return []

    # 열처리 격자: 공간이 허용하는 냉각 × 대표 가열 온도 × 뜨임 온도
    ic, ia, it = f.index("cooling"), f.index("aust_T"), f.index("temper_T")
    coolings = space.choices.get(ic, (space.lo[ic],))
    temps = [space.lo[it]] if space.kind[it] == "fixed" else [0.0] + list(np.arange(150, 706, 15))
    base = np.array([space.lo[i] if space.kind[i] == "fixed" else 0.0 for i in range(len(f))])
    rows, owner = [], []
    for gi, (_, c) in enumerate(comps.iterrows()):
        g_rows = data[data["group"] == c.name]
        for cool in coolings:
            sub = g_rows[g_rows["cooling"] == cool]
            aust = sub["aust_T"].median() if len(sub) else spec.pvar("aust_T").default
            if space.kind[ia] == "fixed":
                aust = space.lo[ia]
            for T in temps:
                x = base.copy()
                x[:n_el] = c[spec.elements].to_numpy(float)
                x[ic], x[ia], x[it] = cool, aust, T
                rows.append(x)
                owner.append(gi)
    X = space.repair(np.array(rows))
    X, uniq = np.unique(X, axis=0, return_index=True)
    owner = np.array(owner)[uniq]
    ev = obj.evaluate(X)
    best = {}
    for i in np.argsort(ev["score"])[::-1]:
        if ev["score"][i] < 0:
            break
        if owner[i] not in best:
            best[owner[i]] = i
        if len(best) == n:
            break
    out = []
    for gi, i in best.items():
        c = comps.iloc[gi]
        x = X[i]
        # 실측 근거: 같은 강종·같은 냉각에서 뜨임 온도가 가장 가까운 실측 행
        g_rows = data[(data["group"] == c.name) & (data["cooling"] == x[ic])]
        if x[it] > 0:
            g_rows = g_rows[g_rows["temper_T"] > 0]
        ev_row = None
        if len(g_rows):
            j = (g_rows["temper_T"] - x[it]).abs().idxmin()
            if abs(g_rows.at[j, "temper_T"] - x[it]) <= 40:
                ev_row = g_rows.loc[j]
        out.append((c["grade"], x, i, ev, ev_row))
    return out


# ---------------------------------------------------------------------------
# ③ 규격 보증값
# ---------------------------------------------------------------------------
def spec_grades(space: Space, goals, args, prices, n: int) -> pd.DataFrame:
    cat = load_spec_catalog()
    m = np.ones(len(cat), bool)
    for t, op, v in goals:
        if op == ">=":
            m &= cat[t].to_numpy() >= v
    for e in space.excluded & set(space.spec.elements):
        m &= cat[e].to_numpy() <= 0.05
    for e, (a, z) in space.bounds.items():
        m &= (cat[e].to_numpy() >= a - 1e-9) & (cat[e].to_numpy() <= z + 1e-9)
    cat = cat[m].copy()
    els = space.spec.elements
    cat["cost"] = material_cost(cat[els].to_numpy(float), els, prices)
    cat["ci"] = [corrosion_index(dict(zip(els, r))) for r in cat[els].to_numpy(float)]
    if args.max_cost is not None:
        cat = cat[cat["cost"] <= args.max_cost]
    if args.min_corrosion_index is not None:
        cat = cat[cat["ci"] >= args.min_corrosion_index]
    return cat.sort_values(["cost", "YS"]).drop_duplicates(["grade", "designation"]).head(n)


# ---------------------------------------------------------------------------
# 출력
# ---------------------------------------------------------------------------
def show_prediction(spec, goals, ev, i, indent="  "):
    p = ev["pred"]
    for tg, (name, u) in spec.targets.items():
        mean, half = p[tg][0][i], 1.645 * p[tg][1][i]
        marks = [("✔" if (mean >= v if op == ">=" else mean <= v) else "✘") for t2, op, v in goals if t2 == tg]
        print(f"{indent}{name:<5}: {mean:6.0f} {u:<3} (90% 구간 {max(mean - half, 0):.0f}~{mean + half:.0f}) {' '.join(marks)}")


def proc_dict(spec, x, temper_h):
    n_el = len(spec.elements)
    proc = dict(zip([p.key for p in spec.process], x[n_el:]))
    if spec.key == "lowalloy":
        proc["temper_h"] = temper_h
    return proc


def main() -> None:
    ap = argparse.ArgumentParser(description="목표 성질 → 후보 조성 + 열처리 (역방향 탐색)")
    ap.add_argument("--data", default=DEFAULT, choices=list(DATASETS))
    t = ap.add_argument_group("목표 (MPa, %)")
    t.add_argument("--min-yield", type=float)
    t.add_argument("--max-yield", type=float)
    t.add_argument("--min-tensile", type=float)
    t.add_argument("--max-tensile", type=float)
    t.add_argument("--min-elong", type=float)
    c = ap.add_argument_group("제약")
    c.add_argument("--exclude", help="쓰지 않을 원소, 쉼표로 구분 (예: Ni,Co)")
    c.add_argument("--bound", action="append", metavar="원소=최소:최대", help="원소 범위 (예: Cr=0.8:1.2)")
    c.add_argument("--max-cost", type=float, help="원료비 상한 USD/kg")
    c.add_argument("--min-corrosion-index", type=float,
                   help="ASTM G101 내후성 지수 하한 (6 이상이면 내후성강 수준)")
    c.add_argument("--fix", action="append", metavar="변수=값", help="공정 변수 고정 (예: aust_T=850)")
    c.add_argument("--quench", default="any", choices=list(QUENCH), help="저합금강 냉각 (기본 oil 또는 water)")
    c.add_argument("--no-temper", action="store_true", help="뜨임 없이 (저합금강)")
    c.add_argument("--temper-time", type=float, default=REF_TEMPER_H, help="뜨임 시간 h (저합금강, 기본 1)")
    c.add_argument("--size", type=float, help="단면 지름 mm (저합금강, 기본 25)")
    c.add_argument("--allow-brittle", action="store_true",
                   help="인성이 나쁜 조건(250~400°C 뜨임, 뜨임 없는 담금질)도 허용")
    ap.add_argument("--prefer", default="balanced", choices=["balanced", "cost", "strength", "ductility"],
                    help="목표를 만족하는 후보 중 무엇을 우선할지 (기본: 지나친 초과 강도 감점 + 연신율 약간 우대)")
    ap.add_argument("--mode", default="all", choices=["all", "new", "grades"],
                    help="all: 새 조성 + 실존 강종 + 규격 강종 / new: 새 조성만 / grades: 실존·규격 강종만")
    ap.add_argument("--prices", help="원소 단가 파일 (기본 prices.json)")
    ap.add_argument("--json", metavar="파일", help="후보(①②)를 JSON으로 저장 → 3단계 check.py --from 파일")
    ap.add_argument("-n", type=int, default=3, help="갈래별 후보 개수")
    ap.add_argument("--pop", type=int, default=300)
    ap.add_argument("--gens", type=int, default=30)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    goals = [(tg, op, v) for tg, op, v in [
        ("YS", ">=", args.min_yield), ("YS", "<=", args.max_yield),
        ("UTS", ">=", args.min_tensile), ("UTS", "<=", args.max_tensile),
        ("elong", ">=", args.min_elong)] if v is not None]
    if not goals:
        sys.exit("목표를 하나 이상 주세요. 예: --min-yield 800 --min-elong 15")

    bundle = Bundle.load(args.data)
    spec = bundle.spec
    data = spec.loader()
    prices = load_prices(args.prices)
    rng = np.random.default_rng(args.seed)
    space = Space(spec, data, args)
    obj = Objective(bundle, goals, args, prices)
    temper_h = args.temper_time

    goal_txt = ", ".join(f"{LABEL[t]} {'≥' if op == '>=' else '≤'} {v:g} {UNIT[t]}" for t, op, v in goals)
    extra = []
    if args.max_cost:
        extra.append(f"원료비 ≤ {args.max_cost} USD/kg")
    if args.min_corrosion_index is not None:
        extra.append(f"내후성 지수 ≥ {args.min_corrosion_index}")
    print(f"데이터: {spec.title}")
    print(f"목표: {goal_txt}" + (", " + ", ".join(extra) if extra else ""))
    if spec.key == "lowalloy" and not args.allow_brittle:
        print("인성: 250~400°C 뜨임(TME)과 뜨임 없는 담금질은 피합니다 (--allow-brittle로 해제)")
    print()

    n_el = len(spec.elements)
    names = spec.elements + [p.name for p in spec.process]
    best_prob = 0.0
    exported = []

    def export(label, x, ev, i):
        p = ev["pred"]
        exported.append({
            "label": label, "data": spec.key,
            "composition": {e: round(float(v), 4) for e, v in zip(spec.elements, x[:n_el])},
            "process": {k: float(v) for k, v in proc_dict(spec, x, temper_h).items()},
            "process_text": spec.describe_process(proc_dict(spec, x, temper_h)),
            "prediction": {t: {"mean": round(float(p[t][0][i]), 1), "half90": round(float(1.645 * p[t][1][i]), 1)}
                           for t in spec.targets},
            "probability": round(float(ev["prob"][i]), 3), "cost": round(float(ev["cost"][i]), 3),
            "goals": goal_txt})

    # ① 새 조성 ----------------------------------------------------------
    if args.mode in ("all", "new"):
        t0 = time.time()
        X, f = run_ga(space, obj, data, rng, args.pop, args.gens)
        R, ev, chosen = pick_diverse(space, obj, X, f, args.n)
        print(f"━━ ① 새 조성 후보 (유전 알고리즘, {time.time() - t0:.0f}초, 평가 {len(X):,}개) ━━")
        if not chosen:
            print("  제약(원료비·내후성 등)을 만족하는 후보가 없습니다.\n")
        for rank, i in enumerate(chosen, 1):
            x = R[i]
            comp = dict(zip(spec.elements, x[:n_el]))
            proc = proc_dict(spec, x, temper_h)
            level = ev["pred"]["level"][i]
            out_range = bundle.checker.out_of_range(obj.to_model(x[None])[0], names)
            best_prob = max(best_prob, ev["prob"][i])
            export(f"새 조성 후보 {rank}", x, ev, i)
            print(f"후보 {rank}  목표 만족 확률 {ev['prob'][i] * 100:.0f}%  ·  신뢰도 {confidence(level, out_range, [])}")
            print(f"  조성  : {format_composition(comp)}")
            print(f"  열처리: {spec.describe_process(proc)}")
            show_prediction(spec, goals, ev, i)
            print(f"  원료비 약 {ev['cost'][i]:.2f} USD/kg ({cost_breakdown(comp, prices)})  ·  내후성 지수 {ev['ci'][i]:.1f}")
            row = data.iloc[bundle.checker.nearest(obj.to_model(x[None])[0])]
            tag = f"[{row['grade']}] " if "grade" in row else ""
            el = "" if np.isnan(row["elong"]) else f"/{row['elong']:.0f}%"
            print(f"  가장 비슷한 실측: {tag}항복/인장/연신 {row['YS']:.0f}/{row['UTS']:.0f}{el}  "
                  f"({spec.describe_process({k.key: row[k.key] for k in spec.process})})")
            for w in toughness_warnings(spec.key, comp, proc):
                print(f"  ⚠ [인성] {w}")
            if level != "안쪽":
                print(f"  ⚠ 학습 데이터 범위 {level}: 예측 구간을 넓혀 계산했습니다.")
            if out_range:
                print("  ⚠ 학습 범위 밖: " + "; ".join(out_range))
            print()

    # ② 실존 강종 + 열처리 -------------------------------------------------
    if args.mode in ("all", "grades") and spec.key == "lowalloy":
        print("━━ ② 실존 강종 + 최적 열처리 (데이터의 AISI 강종, 대표값 모델) ━━")
        found = real_grades(space, obj, data, args.n)
        if not found:
            print("  조건에 맞는 실존 강종이 없습니다.\n")
        for rank, (grade, x, i, ev, ev_row) in enumerate(found, 1):
            comp = dict(zip(spec.elements, x[:n_el]))
            proc = proc_dict(spec, x, temper_h)
            best_prob = max(best_prob, ev["prob"][i])
            export(f"실존 강종 {rank}: {grade}", x, ev, i)
            print(f"강종 {rank}  {grade}  ·  목표 만족 확률 {ev['prob'][i] * 100:.0f}%  ·  원료비 약 {ev['cost'][i]:.2f} USD/kg")
            print(f"  공칭 조성: {format_composition(comp)}")
            print(f"  열처리  : {spec.describe_process(proc)}")
            show_prediction(spec, goals, ev, i)
            if ev_row is not None:
                print(f"  실측 근거: {spec.describe_process({k.key: ev_row[k.key] for k in spec.process})} → "
                      f"항복/인장/연신 {ev_row['YS']:.0f}/{ev_row['UTS']:.0f}/{ev_row['elong']:.0f}%")
            else:
                print("  실측 근거: 이 열처리 근처의 실측값 없음 (모델 보간)")
            for w in toughness_warnings(spec.key, comp, proc):
                print(f"  ⚠ [인성] {w}")
            print()

    # ③ 규격 보증 강종 ------------------------------------------------------
    if args.mode in ("all", "grades") and spec.key == "lowalloy":
        mins = [g for g in goals if g[1] == ">="]
        print("━━ ③ 규격 최소값(보증값)으로 목표를 만족하는 ASTM 강종 (열처리는 각 규격을 따름) ━━")
        if not mins:
            print("  하한 목표가 없어 해당 없음.\n")
        else:
            cat = spec_grades(space, goals, args, prices, args.n)
            if cat.empty:
                print("  보증값으로 목표를 만족하는 규격 강종이 없습니다.\n")
            for _, r in cat.iterrows():
                comp = {e: r[e] for e in spec.elements}
                print(f"  • {r['grade']} — {r['designation']}")
                print(f"    보증 최소: 항복 {r['YS']:.0f} / 인장 {r['UTS']:.0f} MPa / 연신 {r['elong']:.0f}%  ·  "
                      f"원료비 약 {r['cost']:.2f} USD/kg  ·  내후성 지수 {r['ci']:.1f}")
                print(f"    공칭 조성: {format_composition(comp)}")
            if not cat.empty:
                print("    (규격 최소값은 모델 예측이 아니라 규격이 보증하는 값입니다. 두께·등급별 조건은 규격서를 확인하세요.)\n")

    if args.mode in ("all", "new") and best_prob < 0.5:
        print("⚠ 목표를 확실히 만족하는 후보를 찾지 못했습니다(가장 좋은 후보도 확률 50% 미만). "
              "목표가 이 데이터 범위를 넘을 수 있습니다.\n")
    print("목표 만족 확률은 모델의 예측 구간을 정규분포로 보고 계산한 값으로, 실제 확률이 아닙니다.")
    print(DISCLAIMER)
    if args.json and exported:
        import json
        from pathlib import Path
        Path(args.json).write_text(json.dumps(exported, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n후보 {len(exported)}개 저장: {args.json}  → 3단계: python check.py --from {args.json}")


if __name__ == "__main__":
    main()
