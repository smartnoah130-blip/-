"""2단계 정방향 예측: 조성 + 열처리 → 성질과 신뢰도.

저합금강(기본):
  python predict.py "Fe-0.4C-0.9Mn-0.25Si-1Cr-0.2Mo" --quench oil --aust 850 --temper 550 --temper-time 2
  python predict.py "Fe-0.4C-0.9Mn-0.25Si-1Cr-0.2Mo" --quench oil --aust 850 --sweep
용접금속:
  python predict.py "Fe-0.07C-0.35Si-1.4Mn-1Ni" --data weld --pwht 580 2
"""
from __future__ import annotations

import argparse
import sys

import numpy as np

from core import (DISCLAIMER, REF_TEMPER_H, Bundle, confidence, corrosion_index, cost_breakdown,
                  equivalent_temper_T, format_composition, load_prices, material_cost,
                  parse_composition, toughness_warnings)
from datasets import DATASETS, DEFAULT

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")
QUENCH = {"furnace": 0, "anneal": 0, "air": 1, "normalize": 1, "oil": 2, "water": 3,
          "노냉": 0, "공냉": 1, "오일": 2, "유냉": 2, "수냉": 3}


def model_proc(spec, proc: dict) -> dict:
    """사용자 공정 → 모델 입력. 뜨임 시간이 1시간이 아니면 같은 효과의 1시간 온도로 바꾼다."""
    q = {p.key: proc[p.key] for p in spec.process}
    if "temper_h" in proc and q.get("temper_T", 0) > 0:
        q["temper_T"] = float(equivalent_temper_T(q["temper_T"], proc["temper_h"]))
    return q


def build_x(spec, comp: dict, proc: dict) -> np.ndarray:
    q = model_proc(spec, proc)
    return np.array([comp[e] for e in spec.elements] + [q[p.key] for p in spec.process], float)


def report(bundle: Bundle, comp: dict, proc: dict, unknown: list[str], data=None, prices=None) -> str:
    spec = bundle.spec
    prices = prices or load_prices()
    x = build_x(spec, comp, proc)
    p = bundle.predict(x)
    level, dist = p["level"][0], p["dist"][0]
    names = spec.elements + [v.name for v in spec.process]
    out_range = bundle.checker.out_of_range(x, names)
    cost = material_cost(x[: len(spec.elements)], spec.elements, prices)[0]

    lines = [f"조성: {format_composition(comp)}",
             f"  원료비 약 {cost:.2f} USD/kg ({cost_breakdown(comp, prices)})  ·  "
             f"내후성 지수(ASTM G101) {corrosion_index(comp):.1f}",
             f"공정: {spec.describe_process(proc)}"]
    if "temper_h" in proc and proc["temper_h"] != REF_TEMPER_H and proc.get("temper_T", 0) > 0:
        lines.append(f"  (뜨임 {proc['temper_h']:g}시간 → 1시간 기준 {x[spec.features.index('temper_T')]:.0f}°C로 환산, Hollomon-Jaffe)")
    lines.append(f"학습 데이터와의 거리: {level}  (처음 보는 재료의 {bundle.checker.percentile(dist):.0f}%보다 멂)")
    for t, (name, unit) in spec.targets.items():
        mean, half = p[t][0][0], 1.645 * p[t][1][0]
        lines.append(f"  {name:<5}: {mean:6.0f} {unit:<3}  (90% 구간 {max(mean - half, 0):.0f} ~ {mean + half:.0f})")

    if data is not None:
        row = data.iloc[bundle.checker.nearest(x)]
        near_c = {e: row[e] for e in spec.elements}
        near_p = {v.key: row[v.key] for v in spec.process}
        el = "" if np.isnan(row["elong"]) else f", 연신율 {row['elong']:.1f}%"
        label = f" [{row['grade']}]" if "grade" in row else ""
        lines.append(f"가장 비슷한 실측{label}: {format_composition(near_c)}")
        lines.append(f"  {spec.describe_process(near_p)}")
        lines.append(f"  → 항복 {row['YS']:.0f} MPa, 인장 {row['UTS']:.0f} MPa{el}")

    warns = []
    if unknown:
        warns.append(f"모델이 모르는 원소는 무시했습니다: {', '.join(unknown)}")
    if out_range:
        warns.append("학습 범위를 벗어난 변수: " + "; ".join(out_range))
    if p["YS"][0][0] > p["UTS"][0][0]:
        warns.append("예측 항복강도가 인장강도보다 높습니다(물리적으로 불가능). 둘 다 불확실합니다.")
    if level == "바깥":
        warns.append("학습 데이터와 매우 다른 조건입니다. 예측값을 믿기 어렵습니다. "
                     "`design.py`의 실존 강종 추천(ASTM 보증값)이나 3단계 상평형 검사를 함께 보세요.")
    warns += [f"[인성] {w}" for w in toughness_warnings(spec.key, comp, proc)]
    lines.append(f"신뢰도: {confidence(level, out_range, unknown)}")
    lines += [f"  ⚠ {w}" for w in warns]
    return "\n".join(lines)


def sweep(bundle: Bundle, comp: dict, proc: dict) -> str:
    spec = bundle.spec
    key = spec.sweep_key
    var = spec.pvar(key)
    rows = []
    for v in spec.sweep_values:
        q = {**proc, key: v}
        if spec.key == "weld":  # PWHT는 온도와 시간이 함께 있어야 함
            q["pwht_h"] = 0 if v == 0 else (proc["pwht_h"] or 2)
        rows.append(q)
    X = np.array([build_x(spec, comp, q) for q in rows])
    p = bundle.predict(X)
    lines = [f"{var.name:<12}" + "".join(f"{n:>13}" for n, _ in spec.targets.values()) + "   범위   비고"]
    for i, q in enumerate(rows):
        label = "없음" if q[key] == 0 else f"{q[key]:g}{var.unit}"
        vals = "".join(f"{p[t][0][i]:8.0f} ±{1.645 * p[t][1][i]:<4.0f}" for t in spec.targets)
        note = "취성 주의" if toughness_warnings(spec.key, comp, q) else ""
        lines.append(f"{label:<12}{vals}   {p['level'][i]}   {note}")
    return "\n".join(lines)


def proc_from_args(spec, args) -> dict:
    proc = {p.key: p.default for p in spec.process}
    if spec.key == "lowalloy":
        if args.quench:
            if args.quench.lower() not in QUENCH:
                sys.exit(f"--quench 값은 {', '.join(QUENCH)} 중 하나")
            proc["cooling"] = QUENCH[args.quench.lower()]
        for k, v in [("aust_T", args.aust), ("temper_T", args.temper), ("size_mm", args.size)]:
            if v is not None:
                proc[k] = v
        proc["temper_h"] = args.temper_time
    elif spec.key == "weld":
        proc["pwht_T"], proc["pwht_h"] = args.pwht
        if args.heat_input is not None:
            proc["heat_input"] = args.heat_input
    for item in args.set or []:
        k, _, v = item.partition("=")
        if k not in proc:
            sys.exit(f"--set: 알 수 없는 변수 '{k}'. 가능한 변수: {', '.join(proc)}")
        proc[k] = float(v)
    return proc


def main() -> None:
    ap = argparse.ArgumentParser(description="조성 + 열처리 → 성질 예측")
    ap.add_argument("composition", help='예: "Fe-0.4C-0.9Mn-1Cr-0.2Mo"')
    ap.add_argument("--data", default=DEFAULT, choices=list(DATASETS))
    g = ap.add_argument_group("저합금강 열처리")
    g.add_argument("--quench", help="냉각: oil / water / air(노멀라이징) / furnace(풀림). 기본 oil")
    g.add_argument("--aust", type=float, help="담금질(가열) 온도 °C, 기본 845")
    g.add_argument("--temper", type=float, help="뜨임 온도 °C, 0이면 뜨임 없음(기본)")
    g.add_argument("--temper-time", type=float, default=REF_TEMPER_H, help="뜨임 시간 h (기본 1)")
    g.add_argument("--size", type=float, help="단면 지름 mm, 기본 25")
    w = ap.add_argument_group("용접금속")
    w.add_argument("--pwht", nargs=2, type=float, metavar=("온도", "시간"), default=(0, 0))
    w.add_argument("--heat-input", type=float, help="입열량 kJ/mm, 기본 1.0")
    ap.add_argument("--set", action="append", metavar="변수=값", help="공정 변수 직접 지정")
    ap.add_argument("--prices", help="원소 단가 파일 (기본 prices.json)")
    ap.add_argument("--sweep", action="store_true", help="뜨임(PWHT) 온도를 바꿔 가며 예측")
    args = ap.parse_args()

    bundle = Bundle.load(args.data)
    spec = bundle.spec
    try:
        comp, unknown = parse_composition(args.composition, spec.elements)
    except ValueError as e:
        sys.exit(f"입력 오류: {e}")
    proc = proc_from_args(spec, args)

    print(report(bundle, comp, proc, unknown, spec.loader(), load_prices(args.prices)))
    if args.sweep:
        print("\n" + sweep(bundle, comp, proc))
    print("\n" + DISCLAIMER)


if __name__ == "__main__":
    main()
