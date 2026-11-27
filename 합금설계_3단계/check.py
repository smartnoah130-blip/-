"""3단계: 후보 조성 + 열처리의 상평형 검사와 HTML 보고서.

사용 예:
  python check.py "Fe-0.4C-0.25Si-0.9Mn-1Cr-0.2Mo" --quench oil --aust 845 --temper 540
  python check.py --from ..\\합금설계_2단계\\candidates.json        (2단계 design.py --json 결과)
결과: 화면 요약 + 상평형_보고서.html (온도별 상분율 그래프, 3D 결정 구조)
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STAGE2 = ROOT.parent / "합금설계_2단계"
sys.path.insert(0, str(STAGE2))

from core import format_composition, parse_composition  # noqa: E402  (2단계 모듈 재사용)
from datasets import DATASETS  # noqa: E402

import report  # noqa: E402
from phase_check import check, describe_phases  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")
QUENCH = {"furnace": 0, "anneal": 0, "air": 1, "normalize": 1, "oil": 2, "water": 3}
ALL_ELEMENTS = ["C", "Si", "Mn", "Ni", "Cr", "Mo", "V", "Cu", "B", "Co", "W", "Nb", "Ti", "Al"]


def items_from_args(args) -> list[dict]:
    if args.from_json:
        items = json.loads(Path(args.from_json).read_text(encoding="utf-8"))
        for it in items:
            it["composition_text"] = format_composition(it["composition"])
        return items
    if not args.composition:
        sys.exit("조성을 주거나 --from 파일.json 을 주세요.")
    comp, unknown = parse_composition(args.composition, ALL_ELEMENTS)
    if unknown:
        print(f"참고: 계산에 넣지 않은 원소: {', '.join(unknown)}")
    proc = {"cooling": QUENCH[args.quench], "aust_T": args.aust, "temper_T": args.temper,
            "size_mm": args.size, "temper_h": args.temper_time}
    spec = DATASETS["lowalloy"]
    return [{"label": "입력 조성", "composition": {k: v for k, v in comp.items() if v > 0},
             "composition_text": format_composition({k: v for k, v in comp.items() if v > 0}),
             "process": proc, "process_text": spec.describe_process(proc)}]


def main() -> None:
    ap = argparse.ArgumentParser(description="후보 조성 + 열처리 상평형 검사 (CALPHAD)")
    ap.add_argument("composition", nargs="?", help='예: "Fe-0.4C-0.9Mn-0.25Si-1Cr-0.2Mo"')
    ap.add_argument("--from", dest="from_json", help="2단계 design.py --json 으로 저장한 후보 파일")
    ap.add_argument("--quench", default="oil", choices=list(QUENCH))
    ap.add_argument("--aust", type=float, default=845, help="가열(오스테나이트화) 온도 °C")
    ap.add_argument("--temper", type=float, default=0, help="뜨임 온도 °C (0=없음)")
    ap.add_argument("--temper-time", type=float, default=1.0)
    ap.add_argument("--size", type=float, default=25)
    ap.add_argument("--html", default="상평형_보고서.html", help="보고서 파일 (기본 상평형_보고서.html)")
    ap.add_argument("--no-html", action="store_true")
    args = ap.parse_args()

    items = items_from_args(args)
    print("열역학 DB를 불러오는 중 (처음 5~10초)...", flush=True)
    results = []
    for it in items:
        t0 = time.time()
        r = check(it["composition"], it["process"])
        results.append((it, r))
        print(f"\n━━ {it.get('label', '')}  →  {r.verdict}  ({time.time() - t0:.0f}초)")
        print(f"  조성  : {it['composition_text']}")
        print(f"  열처리: {it.get('process_text', '')}")
        e = r.emp
        print(f"  변태점: Ae1 {r.ae1 or float('nan'):.0f} / Ae3 {r.ae3 or float('nan'):.0f}°C (CALPHAD 평형), "
              f"Ac1 {e['Ac1']:.0f} / Ac3 {e['Ac3']:.0f} / Ms {e['Ms']:.0f}°C (Andrews)")
        if r.at_aust:
            print(f"  가열 온도의 평형 상: {describe_phases(r.at_aust)}")
        if r.at_temper:
            print(f"  뜨임 온도의 평형 상: {describe_phases(r.at_temper)}")
        for c in r.checks:
            print(f"  [{c.level}] {c.item}: {c.detail}")

    n_bad = sum(r.verdict == "탈락" for _, r in results)
    n_warn = sum(r.verdict == "주의" for _, r in results)
    print(f"\n요약: {len(results)}개 중 통과 {len(results) - n_bad - n_warn}, 주의 {n_warn}, 탈락 {n_bad}")
    if not args.no_html:
        path = report.write(args.html, results)
        print(f"보고서: {path.resolve()}")
    print("※ 평형 계산과 경험식에 기반한 참고용 검사입니다. 실제 열처리 결과는 시험으로 확인해야 합니다.")


if __name__ == "__main__":
    main()
