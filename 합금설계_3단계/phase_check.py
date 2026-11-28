"""3단계 물리 검사: 후보 조성 + 열처리가 상평형·변태 관점에서 말이 되는지 확인한다.

1) CALPHAD(pycalphad + MatCalc mc_fe 오픈 DB): 온도별 평형 상분율, Ae1·Ae3
2) 경험식(Andrews 1965): 가열 변태점 Ac1·Ac3, 마르텐사이트 시작 온도 Ms
3) 판정: 담금질 가열 온도가 충분한가, 뜨임 온도가 Ae1 아래인가, 담금질 균열·잔류 오스테나이트 위험

CALPHAD는 '충분히 오래 두었을 때'의 평형이라, 실제 짧은 열처리와 다를 수 있습니다
(특히 뜨임 중 탄화물 종류). 가열 변태점은 평형값보다 보통 10~40°C 높습니다.
"""
from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
TDB_PATH = ROOT / "data" / "mc_fe_v2062_pycalphad.tdb"

# DB에 있는 원소만 계산에 넣는다 (wt% 기준 키 → DB 원소명)
DB_ELEMENTS = {"C": "C", "Si": "SI", "Mn": "MN", "Ni": "NI", "Cr": "CR", "Mo": "MO", "V": "V",
               "Cu": "CU", "B": "B", "Co": "CO", "W": "W", "Nb": "NB", "Ti": "TI", "Al": "AL", "N": "N"}
STEEL_PHASES = ["LIQUID", "FCC_A1", "BCC_A2", "HCP_A3", "CEMENTITE", "M7C3", "M23C6", "M6C",
                "MOC_ETA", "KSI_CARBIDE", "SIGMA", "LAVES_PHASE"]  # 흑연 제외: 강에서는 준안정 Fe-Fe3C 계를 따름
PHASE_LABEL = {"FCC_A1": "오스테나이트(FCC)", "BCC_A2": "페라이트(BCC)", "CEMENTITE": "시멘타이트 Fe3C",
               "M7C3": "M7C3 탄화물", "M23C6": "M23C6 탄화물", "M6C": "M6C 탄화물", "MC": "MC 탄화물(VC 등)",
               "M2C": "M2C 탄화물(Mo2C)", "LIQUID": "액상", "GRAPHITE": "흑연", "SIGMA": "시그마상",
               "LAVES_PHASE": "라베스상", "KSI_CARBIDE": "ξ 탄화물", "MOC_ETA": "η 탄화물", "HCP_A3": "HCP"}

_db = None


def database():
    global _db
    if _db is None:
        from pycalphad import Database
        if not TDB_PATH.exists():
            raise SystemExit(f"열역학 DB가 없습니다: {TDB_PATH}\n README의 '열역학 DB 준비'를 보세요.")
        _db = Database(str(TDB_PATH))
    return _db


def mole_fractions(wt: dict[str, float]) -> dict[str, float]:
    db = database()
    wt = {DB_ELEMENTS[k]: v for k, v in wt.items() if v > 0 and k in DB_ELEMENTS}
    mass = {el: db.refstates[el]["mass"] for el in list(wt) + ["FE"]}
    n = {el: w / mass[el] for el, w in wt.items()}
    ntot = sum(n.values()) + (100 - sum(wt.values())) / mass["FE"]
    return {el: n[el] / ntot for el in n}


def equilibrium_fractions(wt: dict[str, float], temps_c: np.ndarray) -> list[dict[str, float]]:
    """온도별 {상 이름: 몰 분율}. 두 번째 FCC(고탄소)는 MC 탄화물, 탄소 많은 HCP는 M2C로 바꿔 부른다."""
    from pycalphad import equilibrium, variables as v
    db = database()
    x = mole_fractions(wt)
    comps = ["FE", "VA"] + list(x)
    temps_k = np.asarray(temps_c, float) + 273.15
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        eq = equilibrium(db, comps, STEEL_PHASES,
                         {v.T: temps_k, v.P: 101325, v.N: 1, **{v.X(k): val for k, val in x.items()}})
    phases = eq.Phase.values.reshape(len(temps_k), -1)
    frac = eq.NP.values.reshape(len(temps_k), -1)
    xc = (eq.X.sel(component="C").values.reshape(len(temps_k), -1) if "C" in x
          else np.zeros_like(frac))
    out = []
    for i in range(len(temps_k)):
        d: dict[str, float] = {}
        for ph, f, c in zip(phases[i], frac[i], xc[i]):
            if not ph or not np.isfinite(f) or f < 1e-5:
                continue
            name = str(ph)
            if name == "FCC_A1" and c > 0.25:
                name = "MC"
            elif name == "HCP_A3" and c > 0.2:
                name = "M2C"
            d[name] = d.get(name, 0.0) + float(f)
        out.append(d)
    return out


# ---------------------------------------------------------------------------
# 경험식 (Andrews 1965, J. Iron Steel Inst.)
# ---------------------------------------------------------------------------
def andrews(wt: dict[str, float]) -> dict[str, float]:
    g = lambda e: wt.get(e, 0.0)
    ac1 = 723 - 10.7 * g("Mn") - 16.9 * g("Ni") + 29.1 * g("Si") + 16.9 * g("Cr") + 6.38 * g("W")
    ac3 = (910 - 203 * np.sqrt(max(g("C"), 0)) - 15.2 * g("Ni") + 44.7 * g("Si") + 104 * g("V")
           + 31.5 * g("Mo") + 13.1 * g("W"))
    ms = 539 - 423 * g("C") - 30.4 * g("Mn") - 17.7 * g("Ni") - 12.1 * g("Cr") - 7.5 * g("Mo")
    return {"Ac1": float(ac1), "Ac3": float(ac3), "Ms": float(ms)}


# ---------------------------------------------------------------------------
# 판정
# ---------------------------------------------------------------------------
@dataclass
class Check:
    item: str
    level: str     # 통과 / 주의 / 탈락 / 참고
    detail: str


@dataclass
class PhaseResult:
    composition: dict
    process: dict
    temps: np.ndarray
    fractions: list[dict]
    ae1: float | None
    ae3: float | None
    emp: dict
    at_aust: dict
    at_temper: dict
    checks: list[Check] = field(default_factory=list)

    @property
    def verdict(self) -> str:
        levels = {c.level for c in self.checks}
        return "탈락" if "탈락" in levels else "주의" if "주의" in levels else "통과"


def _austenite(d: dict) -> float:
    return d.get("FCC_A1", 0.0)


def _ferrite(d: dict) -> float:
    return d.get("BCC_A2", 0.0)


def critical_temps(temps: np.ndarray, fr: list[dict]) -> tuple[float | None, float | None]:
    """Ae1: 오스테나이트가 처음 나타나는 온도, Ae3: 페라이트가 사라지는 온도 (선형 보간)."""
    aus = np.array([_austenite(d) for d in fr])
    fer = np.array([_ferrite(d) for d in fr])
    ae1 = ae3 = None
    for i in range(1, len(temps)):
        if ae1 is None and aus[i - 1] < 1e-3 <= aus[i]:
            ae1 = float(temps[i - 1] + (temps[i] - temps[i - 1]) * (1e-3 - aus[i - 1]) / max(aus[i] - aus[i - 1], 1e-9))
        if ae3 is None and fer[i - 1] > 1e-3 >= fer[i]:
            ae3 = float(temps[i - 1] + (temps[i] - temps[i - 1]) * (fer[i - 1] - 1e-3) / max(fer[i - 1] - fer[i], 1e-9))
    return ae1, ae3


def describe_phases(d: dict, min_frac: float = 0.002) -> str:
    items = sorted(((k, f) for k, f in d.items() if f >= min_frac), key=lambda kv: -kv[1])
    return ", ".join(f"{PHASE_LABEL.get(k, k)} {f * 100:.1f}%" for k, f in items) or "-"


def check(composition: dict[str, float], process: dict, t_lo: float = 550, t_hi: float = 1000,
          step: float = 10) -> PhaseResult:
    """저합금강 공정(cooling, aust_T, temper_T)을 검사한다. 용접금속이면 PWHT 온도를 뜨임으로 본다."""
    aust = float(process.get("aust_T", 0) or 0)
    temper = float(process.get("temper_T", process.get("pwht_T", 0)) or 0)
    if temper > 0:  # 뜨임 온도가 그래프에 보이도록 (DB는 400°C 이상에서 보정됨)
        t_lo = max(400.0, min(t_lo, np.floor((temper - 40) / step) * step))
    temps = np.arange(t_lo, t_hi + 1e-9, step)
    cooling = process.get("cooling", None)
    extra = [t for t in (aust, temper) if t > 0]
    all_t = np.unique(np.concatenate([temps, extra]))
    fr_all = equilibrium_fractions(composition, all_t)
    by_t = dict(zip(all_t.tolist(), fr_all))
    fr = [by_t[t] for t in temps.tolist()]
    ae1, ae3 = critical_temps(temps, fr)
    emp = andrews(composition)
    res = PhaseResult(composition, process, temps, fr, ae1, ae3, emp,
                      by_t.get(aust, {}), by_t.get(temper, {}))
    C = composition.get("C", 0.0)

    # 1) 담금질/가열 온도 -------------------------------------------------
    if aust > 0 and cooling is not None:
        a = _austenite(res.at_aust)
        f = _ferrite(res.at_aust)
        target = max(ae3 or 0, emp["Ac3"])
        if f > 0.02:
            res.checks.append(Check("가열 온도", "탈락",
                f"{aust:.0f}°C에서 평형 페라이트가 {f * 100:.0f}% 남습니다(Ae3≈{ae3:.0f}°C). "
                f"완전 오스테나이트화가 안 돼 담금질해도 무른 페라이트가 섞입니다. {target + 30:.0f}°C 이상을 권장."))
        elif aust < target + 20:
            res.checks.append(Check("가열 온도", "주의",
                f"{aust:.0f}°C는 Ae3({ae3:.0f}°C)·Ac3(경험식 {emp['Ac3']:.0f}°C)에 가깝습니다. "
                f"가열 속도·유지 시간이 짧으면 오스테나이트화가 덜 될 수 있습니다. 보통 Ac3+30~50°C."))
        else:
            res.checks.append(Check("가열 온도", "통과",
                f"{aust:.0f}°C: 오스테나이트 {a * 100:.0f}% (Ae3≈{ae3:.0f}°C, Ac3≈{emp['Ac3']:.0f}°C)."))
        if aust > target + 120:
            res.checks.append(Check("가열 온도", "주의",
                f"Ac3보다 {aust - target:.0f}°C 높습니다. 결정립이 커져 인성이 떨어질 수 있습니다."))
        undissolved = {k: v for k, v in res.at_aust.items() if k not in ("FCC_A1", "BCC_A2", "LIQUID") and v > 0.002}
        if undissolved:
            res.checks.append(Check("미고용 탄화물", "참고",
                f"{aust:.0f}°C에서도 남는 상: {describe_phases(undissolved)} (결정립 성장 억제에는 도움)"))
        if res.at_aust.get("LIQUID", 0) > 0:
            res.checks.append(Check("가열 온도", "탈락", "가열 온도에서 액상이 생깁니다(국부 용융)."))

    # 2) 뜨임 온도 -------------------------------------------------------
    if temper > 0:
        # 가열 변태점 Ac1(경험식)은 평형 Ae1보다 높다. 1~2시간 뜨임에서 실제로 문제가 되는 것은 Ac1 이상.
        ae1v = ae1 if ae1 is not None else emp["Ac1"]
        ac1 = max(emp["Ac1"], ae1v)
        if temper >= ac1:
            res.checks.append(Check("뜨임 온도", "탈락",
                f"{temper:.0f}°C가 Ac1({emp['Ac1']:.0f}°C)·Ae1({ae1v:.0f}°C) 이상이라 다시 오스테나이트가 생기고, "
                "식으면 새 마르텐사이트가 생겨 뜨임이 안 됩니다."))
        elif temper >= ae1v:
            res.checks.append(Check("뜨임 온도", "주의",
                f"{temper:.0f}°C는 평형 Ae1({ae1v:.0f}°C) 이상, 가열 변태점 Ac1({emp['Ac1']:.0f}°C) 아래입니다. "
                f"평형으로는 오스테나이트 {res.at_temper.get('FCC_A1', 0) * 100:.0f}%까지 생길 수 있어, 오래 유지하거나 "
                "노 온도가 오르면 일부가 오스테나이트로 바뀔 수 있습니다."))
        else:
            res.checks.append(Check("뜨임 온도", "통과",
                f"{temper:.0f}°C < Ae1 {ae1v:.0f}°C. 평형 상: {describe_phases(res.at_temper)}"))
            if temper >= ae1v - 20:
                res.checks.append(Check("뜨임 온도", "참고",
                    f"Ae1까지 {ae1v - temper:.0f}°C 여유입니다. 노 온도 편차(보통 ±5~10°C)를 고려하세요."))
        if temper < 400:
            res.checks.append(Check("뜨임 상", "참고",
                f"{temper:.0f}°C는 DB 보정 범위(400°C 이상) 밖이고, 저온 뜨임에서는 평형 탄화물 대신 "
                "ε 탄화물·미세 시멘타이트가 생깁니다. 위 평형 상은 경향만 보세요."))
        if res.at_temper.get("M2C", 0) > 0.002 or res.at_temper.get("MC", 0) > 0.002:
            res.checks.append(Check("2차 경화", "참고",
                "뜨임 온도에서 M2C/MC 탄화물이 안정합니다. 500~600°C 뜨임에서 2차 경화(강도 회복)가 나타날 수 있습니다."))

    # 3) 담금질 ---------------------------------------------------------
    if cooling is not None and cooling >= 2:
        ms = emp["Ms"]
        if ms < 200:
            res.checks.append(Check("Ms 온도", "주의",
                f"Ms≈{ms:.0f}°C로 낮습니다. 잔류 오스테나이트가 많이 남거나 담금질 균열 위험이 있습니다."))
        else:
            res.checks.append(Check("Ms 온도", "통과", f"Ms≈{ms:.0f}°C (Andrews 경험식)."))
        if cooling == 3 and C >= 0.35:
            res.checks.append(Check("담금질 균열", "주의",
                f"C {C:.2f}%강을 물에 담금질하면 균열 위험이 큽니다. 오일 담금질이나 폴리머 담금질을 고려하세요."))
    return res
