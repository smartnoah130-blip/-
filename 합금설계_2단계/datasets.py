"""학습 데이터 정의.

데이터셋마다 DatasetSpec 하나: 조성 변수, 공정·열처리 변수(탐색 범위 포함), 목표 성질,
불러오기 함수, 공정 조건을 사람이 읽는 문장으로 바꾸는 함수.
새 데이터(예: 논문 표에서 뽑은 데이터)를 붙이려면 같은 모양의 DatasetSpec을 추가하면 됩니다.
"""
from __future__ import annotations

import io
import re
import tarfile
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"


@dataclass
class ProcessVar:
    key: str
    name: str                      # 한국어 이름
    unit: str
    default: float                 # 예측할 때 따로 안 정하면 쓰는 값
    kind: str = "range"            # 역탐색 방식: range(연속) / choice(보기 중 하나) / fixed(고정)
    lo: float = 0.0
    hi: float = 0.0
    choices: tuple = ()
    zero_ok: bool = False          # range일 때 0(=처리 안 함)도 허용
    step: float = 1.0              # 결과 반올림 단위


@dataclass
class DatasetSpec:
    key: str
    title: str
    citation: str
    elements: list[str]
    element_step: dict[str, float]
    process: list[ProcessVar]
    targets: dict[str, tuple[str, str]]
    loader: Callable[[], pd.DataFrame]
    describe_process: Callable[[dict], str]
    sweep_key: str                 # --sweep 때 바꿔 보는 변수
    sweep_values: list[float]
    note: str = ""
    hj: tuple[str, str] | None = None  # (온도, 시간) 열 → Hollomon-Jaffe 파생 변수
    groups: str = "group"
    extra: dict = field(default_factory=dict)

    @property
    def features(self) -> list[str]:
        return self.elements + [p.key for p in self.process]

    def pvar(self, key: str) -> ProcessVar:
        return next(p for p in self.process if p.key == key)


def tempering_parameter(T_c: np.ndarray, t_h: np.ndarray) -> np.ndarray:
    """Hollomon-Jaffe 뜨임 파라미터 P = T[K]·(20 + log10 t[h]) / 1000. 처리 안 함은 상온 1시간으로 본다."""
    T = np.where(T_c > 0, T_c, 25.0) + 273.15
    t = np.where(t_h > 0, t_h, 1.0)
    return T * (20 + np.log10(t)) / 1000


def _group_ids(df: pd.DataFrame, cols: list[str]) -> np.ndarray:
    return df[cols].round(4).astype(str).agg("|".join, axis=1).factorize()[0]


# ===========================================================================
# 1) 저합금강·탄소강 (Birbilis, Ghorbani, Zhao 2025, Mendeley Data, CC BY 4.0)
# ===========================================================================
BIRBILIS_URL = ("https://data.mendeley.com/public-files/datasets/jmwb9ddd43/files/"
                "cc944ab8-d3c8-448c-ac1d-172e8cc7e11d/file_downloaded")
BIRBILIS_RAW = DATA_DIR / "birbilis_steel_database.xlsx"
LOWALLOY_ELEMENTS = ["C", "Si", "Mn", "Ni", "Cr", "Mo", "V", "Cu", "B"]
COOLING = {0: "노냉(풀림)", 1: "공냉", 2: "오일 담금질", 3: "수냉 담금질"}
MAX_ALLOY = 8.0  # 합금 원소 합(%)이 이보다 큰 강(스테인리스 등)은 뺀다

_T = r"(\d{3,4})\s*C\b"  # "845C"


def _first(patterns: list[str], text: str) -> float:
    for p in patterns:
        m = re.search(p, text, flags=re.I)
        if m:
            return float(m.group(1))
    return np.nan


def parse_processing(text: str) -> dict:
    """'Oil Quenched From 830C (1525F), 540C (1000F) Temper, 25 mm (1 In.) Round' 같은 문장 → 변수."""
    s = str(text)
    low = s.lower()
    tempered = re.search(r"temper(?!ature)", low) is not None  # 'Low Temperature'는 뜨임이 아님
    known = tempered or re.search(r"quench|normali|anneal|rolled|drawn|carburiz|stress reliev", low)
    if not known:
        return {"known": False}
    # 침탄 열사이클 후 뜨임은 담금질을 거친 것(대개 오일)
    quench = "quench" in low or ("carburiz" in low and tempered)
    if quench:
        cooling = 3 if "water" in low or "brine" in low else 2
    elif "anneal" in low:
        cooling = 0
    else:  # normalized, hot rolled, cold drawn, plate, as-received
        cooling = 1

    aust = _first([rf"quenched\s+(?:from\s+)?{_T}", rf"reheat(?:ed)?\s+(?:to\s+)?{_T}",
                   rf"{_T}\s*\(\d+\s*F\)\s*reheat", rf"austeniti[sz]ed\s+(?:at\s+)?{_T}",
                   rf"normali[sz]ed\s+(?:at\s+)?{_T}", rf"anneal(?:ed)?\s+(?:at\s+)?{_T}"], s)

    if "stress reliev" in low and not tempered:  # 응력 제거 풀림: 온도가 있으면 낮은 뜨임과 비슷하게 취급
        temper = _first([rf"stress relieved?\s+(?:at\s+)?{_T}"], s)
        temper = 0.0 if np.isnan(temper) else temper
    elif tempered:
        temper = _first([rf"{_T}\s*\(\d+\s*F\)\s*temper", rf"tempered\s+(?:at\s+)?{_T}",
                         rf"tempered,?\s*\(?{_T}", rf"temper(?:ed)?\s*\(?{_T}"], s)
    else:
        temper = 0.0

    size = np.nan
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*mm(?!\s*case)", s, flags=re.I):
        if "case" not in s[m.end():m.end() + 8].lower():
            size = float(m.group(1))
            break

    return {"known": True, "cooling": cooling, "aust_T": aust, "temper_T": temper, "size_mm": size,
            "carburize": float("carburiz" in low), "cold_drawn": float("cold drawn" in low or "cold-drawn" in low)}


def load_lowalloy() -> pd.DataFrame:
    if not BIRBILIS_RAW.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        print("저합금강 데이터 내려받는 중 (Mendeley Data, CC BY 4.0)...")
        urllib.request.urlretrieve(BIRBILIS_URL, BIRBILIS_RAW)
    d = pd.read_excel(BIRBILIS_RAW)
    d = d.rename(columns={"(Ultimate) Tensile strength (MPa)": "UTS", "Yield strength (MPa)": "YS",
                          "Ductility (%)": "elong", "Processing condition": "processing", "Name": "grade"})
    all_el = ["Al", "Cu", "Mn", "N", "Ni", "Ti", "S", "Zr", "P", "Si", "V", "Mo", "Co", "C", "Nb", "B", "Cr"]
    d[all_el] = d[all_el].fillna(0.0)
    d = d[d[all_el].sum(axis=1) <= MAX_ALLOY]
    d = d[(d["Co"] == 0) & (d["YS"] <= d["UTS"])].copy()

    proc = pd.DataFrame([parse_processing(t) for t in d["processing"]], index=d.index)
    d = pd.concat([d, proc], axis=1)
    d = d[d["known"] == True].copy()  # 공정을 알 수 없는 행('Grade A' 등)은 뺀다
    d["cooling"] = d["cooling"].astype(float)
    # 빠진 값 채우기(채운 변수는 imputed 열에 기록)
    d["imputed"] = ""
    for col in ["aust_T", "temper_T", "size_mm"]:
        d.loc[d[col].isna(), "imputed"] += col + " "
    d["aust_T"] = d["aust_T"].fillna(d.groupby("cooling")["aust_T"].transform("median")).fillna(870.0)
    d["temper_T"] = d["temper_T"].fillna(d.loc[d["temper_T"] > 0, "temper_T"].median())
    d["size_mm"] = d["size_mm"].fillna(25.0)
    d["group"] = _group_ids(d, LOWALLOY_ELEMENTS)
    return d.reset_index(drop=True)


def load_spec_catalog() -> pd.DataFrame:
    """ASTM 규격 강종의 규격 최소값(보증값) 목록. 'Grade 22, Class 2'처럼 등급으로만 적힌 행.

    학습에는 쓰지 않는다(대표값이 아니라 최소값이라 섞으면 모델이 왜곡됨).
    실존 강종 추천에서 '보증값으로 목표를 만족하는 규격'을 찾는 데만 쓴다.
    """
    if not BIRBILIS_RAW.exists():
        load_lowalloy()
    d = pd.read_excel(BIRBILIS_RAW).rename(columns={
        "(Ultimate) Tensile strength (MPa)": "UTS", "Yield strength (MPa)": "YS",
        "Ductility (%)": "elong", "Processing condition": "designation", "Name": "grade"})
    all_el = ["Al", "Cu", "Mn", "N", "Ni", "Ti", "S", "Zr", "P", "Si", "V", "Mo", "Co", "C", "Nb", "B", "Cr"]
    d[all_el] = d[all_el].fillna(0.0)
    known = [parse_processing(t).get("known", False) for t in d["designation"]]
    m = (d["grade"].astype(str).str.startswith("ASTM") & ~pd.Series(known, index=d.index)
         & (d[all_el].sum(axis=1) <= 12) & (d["Cr"] < 10.5) & (d["Co"] == 0) & (d["YS"] <= d["UTS"]))
    cols = ["grade", "designation"] + LOWALLOY_ELEMENTS + ["YS", "UTS", "elong"]
    return d.loc[m, cols].drop_duplicates().reset_index(drop=True)


def describe_lowalloy(p: dict) -> str:
    c = int(round(p["cooling"]))
    parts = []
    if p.get("carburize", 0) >= 0.5:
        parts.append("침탄 열사이클")
    if c >= 2:
        parts.append(f"{p['aust_T']:.0f}°C에서 {COOLING[c]}")
    elif c == 1:
        parts.append(f"{p['aust_T']:.0f}°C 노멀라이징(공냉)")
    else:
        parts.append(f"{p['aust_T']:.0f}°C 풀림(노냉)")
    if p["temper_T"] > 0:
        h = p.get("temper_h", 1.0)
        parts.append(f"{p['temper_T']:.0f}°C {h:g}시간 뜨임" if "temper_h" in p else f"{p['temper_T']:.0f}°C 뜨임")
    if p.get("cold_drawn", 0) >= 0.5:
        parts.append("냉간 인발")
    return " → ".join(parts) + f"  (단면 지름 {p['size_mm']:g} mm)"


LOWALLOY = DatasetSpec(
    key="lowalloy",
    title="저합금강·탄소강 (AISI 4140, 4340, 8620 등)",
    citation=("N. Birbilis, M. Ghorbani, S. Zhao, 'A database of mechanical properties of steels', "
              "Mendeley Data V1 (2025), doi:10.17632/jmwb9ddd43.1, CC BY 4.0"),
    elements=LOWALLOY_ELEMENTS,
    element_step={"B": 0.0005, "C": 0.01},
    process=[
        ProcessVar("cooling", "냉각", "", 2, kind="choice", choices=(2, 3)),
        ProcessVar("aust_T", "담금질/가열 온도", "°C", 845, lo=790, hi=900, step=5),
        ProcessVar("temper_T", "뜨임 온도", "°C", 0, lo=150, hi=705, zero_ok=True, step=5),
        ProcessVar("size_mm", "단면 지름", "mm", 25, kind="fixed"),
        ProcessVar("carburize", "침탄 열사이클", "", 0, kind="fixed"),
        ProcessVar("cold_drawn", "냉간 인발", "", 0, kind="fixed"),
    ],
    targets={"YS": ("항복강도", "MPa"), "UTS": ("인장강도", "MPa"), "elong": ("연신율", "%")},
    loader=load_lowalloy,
    describe_process=describe_lowalloy,
    sweep_key="temper_T",
    sweep_values=[0, 150, 205, 260, 315, 370, 425, 480, 540, 595, 650, 705],
    note=("핸드북형 대표값(강종별 공칭 조성)입니다. 공정 조건은 문장에서 자동 추출했고, "
          "온도·크기가 빠진 행은 중앙값으로 채웠습니다. 뜨임 시간 정보는 없습니다(1시간으로 가정)."),
    extra={"smooth": {"temper_T": 20.0, "aust_T": 10.0}},
)


# ===========================================================================
# 2) 저합금 페라이트계 용접금속 (MAP_DATA_WELD, Cool & Bhadeshia, Univ. of Cambridge)
# ===========================================================================
WELD_URL = "https://www.phase-trans.msm.cam.ac.uk/map/data/tar/welddb.tar"
WELD_RAW = DATA_DIR / "welddb.data"
WELD_COLS = ("C Si Mn S P Ni Cr Mo V Cu Co W O Ti N Al B Nb Sn As Sb current voltage acdc "
             "polarity heat_input interpass weld_type pwht_T pwht_h YS UTS elong RA charpy_T "
             "charpy_J hardness fatt primary_ferrite ferrite_2nd acicular martensite "
             "ferrite_carbide weld_id").split()
WELD_ELEMENTS = ["C", "Si", "Mn", "Ni", "Cr", "Mo", "V", "Cu", "Co", "W"]


def load_weld() -> pd.DataFrame:
    if not WELD_RAW.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        print(f"용접금속 데이터 내려받는 중: {WELD_URL}")
        with urllib.request.urlopen(WELD_URL, timeout=60) as r:
            blob = r.read()
        with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
            WELD_RAW.write_bytes(tar.extractfile(tar.getmember("welddb.data")).read())
    d = pd.read_csv(WELD_RAW, sep=r"\s+", header=None, names=WELD_COLS, na_values=["N"])
    for c in d.columns.drop(["acdc", "polarity", "weld_type", "weld_id"]):
        d[c] = pd.to_numeric(d[c].astype(str).str.lstrip("<"), errors="coerce")
    d = d.dropna(subset=["YS", "UTS"]).copy()
    # 'N'(보고 안 됨)인 합금 원소는 의도적으로 넣지 않은 것으로 보고 0으로 둔다(C-Mn 용접금속이 대부분).
    d[WELD_ELEMENTS] = d[WELD_ELEMENTS].fillna(0.0)
    d["group"] = _group_ids(d, WELD_ELEMENTS + ["heat_input", "interpass"])
    return d.reset_index(drop=True)


def describe_weld(p: dict) -> str:
    weld = f"용접(입열 {p['heat_input']:.1f} kJ/mm, 층간 {p['interpass']:.0f}°C)"
    T, h = p["pwht_T"], p["pwht_h"]
    if T <= 0 or h <= 0:
        return f"{weld} → 열처리 없음(용접 그대로)"
    if T < 300:
        return f"{weld} → {T:.0f}°C {h:g}시간 수소 제거 처리"
    return f"{weld} → PWHT {T:.0f}°C {h:g}시간"


WELD = DatasetSpec(
    key="weld",
    title="저합금 용접금속 (MAP_DATA_WELD)",
    citation="T. Cool, H.K.D.H. Bhadeshia, MAP_DATA_WELD, Materials Algorithms Project, Univ. of Cambridge",
    elements=WELD_ELEMENTS,
    element_step={"C": 0.005},
    process=[
        ProcessVar("heat_input", "입열량", "kJ/mm", 1.0, lo=0.6, hi=4.0, step=0.1),
        ProcessVar("interpass", "층간온도", "°C", 200, kind="fixed"),
        ProcessVar("pwht_T", "PWHT 온도", "°C", 0, lo=550, hi=750, zero_ok=True, step=10),
        ProcessVar("pwht_h", "PWHT 시간", "h", 0, lo=1, hi=10, zero_ok=True, step=0.5),
    ],
    targets={"YS": ("항복강도", "MPa"), "UTS": ("인장강도", "MPa"), "elong": ("연신율", "%")},
    loader=load_weld,
    describe_process=describe_weld,
    sweep_key="pwht_T",
    sweep_values=[0, 550, 580, 600, 620, 650, 690, 720, 750],
    note=("용접금속 실측 데이터입니다. 열처리 변수는 용접 후 열처리(PWHT)이며 담금질 조건은 없습니다. "
          "PWHT 0°C는 용접 그대로, 200~250°C는 수소 제거 처리입니다."),
    hj=("pwht_T", "pwht_h"),
)

DATASETS = {LOWALLOY.key: LOWALLOY, WELD.key: WELD}
DEFAULT = LOWALLOY.key
