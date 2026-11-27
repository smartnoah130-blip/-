"""공통 모듈: 정방향 모델 묶음, 적용 범위 검사, 조성 파싱, 원료비, 야금 규칙(뜨임 시간 환산·인성·내후성)."""
from __future__ import annotations

import json
import re
from pathlib import Path

import joblib
import numpy as np
from scipy.stats import norm

from datasets import DATASETS, DatasetSpec, tempering_parameter

ROOT = Path(__file__).resolve().parent
MODEL_DIR = ROOT / "model"
PRICES_PATH = ROOT / "prices.json"
K_NEIGHBORS = 5
Z90 = norm.ppf(0.95)  # 90% 양측 구간 → 1.645σ
WIDEN = {"안쪽": 1.0, "경계": 1.5, "바깥": 2.0}
DISCLAIMER = ("※ 참고용 예측입니다. 후보를 좁히는 데만 쓰고, 실제 성능은 제작과 시험으로 확인해야 합니다.")

HJ_C = 20.0          # Hollomon-Jaffe 상수 (저합금강에서 흔히 쓰는 값)
REF_TEMPER_H = 1.0   # 저합금강 데이터의 뜨임 시간 가정(데이터에 시간 정보 없음)
PHYS_REL_SD = 0.25   # 물리 보정 항에 붙이는 상대 불확실성
SOFTEN_START = tempering_parameter(np.array([450.0]), np.array([1.0]))[0]  # 450°C·1h 이하는 연화 거의 없음


def model_path(key: str) -> Path:
    return MODEL_DIR / f"{key}_model.joblib"


# ---------------------------------------------------------------------------
# 적용 범위(학습 데이터와의 거리)
# ---------------------------------------------------------------------------
class DomainChecker:
    """표준화한 (조성+공정) 공간에서 가장 가까운 학습 데이터 K개까지의 평균 거리.

    기준 분포(ref)는 교차검증에서 '처음 보는 재료'가 학습 데이터와 떨어진 거리로 만든다.
    """

    def __init__(self, X: np.ndarray, ref: np.ndarray):
        self.mean = X.mean(axis=0)
        self.std = X.std(axis=0)
        self.std[self.std == 0] = 1.0
        self.Z = (X - self.mean) / self.std
        self.min, self.max = X.min(axis=0), X.max(axis=0)
        self.ref = np.sort(ref)
        self.p_in = float(np.percentile(ref, 75))
        self.p_edge = float(np.percentile(ref, 95))

    def z(self, X: np.ndarray) -> np.ndarray:
        return (np.atleast_2d(X) - self.mean) / self.std

    def distance(self, X: np.ndarray, chunk: int = 2000) -> np.ndarray:
        Zq = self.z(X)
        out = np.empty(len(Zq))
        for s in range(0, len(Zq), chunk):
            d = np.linalg.norm(Zq[s:s + chunk, None, :] - self.Z[None, :, :], axis=2)
            out[s:s + chunk] = np.sort(d, axis=1)[:, :K_NEIGHBORS].mean(axis=1)
        return out

    def nearest(self, x: np.ndarray) -> int:
        return int(np.argmin(np.linalg.norm(self.Z - self.z(x)[0], axis=1)))

    def levels(self, dist: np.ndarray) -> np.ndarray:
        return np.where(dist <= self.p_in, "안쪽", np.where(dist <= self.p_edge, "경계", "바깥"))

    def percentile(self, dist: float) -> float:
        return float(np.searchsorted(self.ref, dist) / len(self.ref) * 100)

    def out_of_range(self, x: np.ndarray, names: list[str]) -> list[str]:
        msgs = []
        for i, n in enumerate(names):
            tol = max(0.02, 0.05 * (self.max[i] - self.min[i]))
            if x[i] < self.min[i] - tol or x[i] > self.max[i] + tol:
                msgs.append(f"{n} {x[i]:g} (학습 범위 {self.min[i]:g}~{self.max[i]:g})")
        return msgs


# ---------------------------------------------------------------------------
# 파생 변수와 물리 보정 항
# ---------------------------------------------------------------------------
def carbon_equivalent(X: np.ndarray, keys: list[str]) -> np.ndarray:
    """IIW 탄소당량 CE = C + Mn/6 + (Cr+Mo+V)/5 + (Ni+Cu)/15 (경화능의 대략적 지표)."""
    g = lambda e: X[:, keys.index(e)] if e in keys else 0.0
    return g("C") + g("Mn") / 6 + (g("Cr") + g("Mo") + g("V")) / 5 + (g("Ni") + g("Cu")) / 15


def design_matrix(spec: DatasetSpec, X: np.ndarray) -> np.ndarray:
    """랜덤 포레스트 입력 = 기본 변수 + 탄소당량.

    뜨임(PWHT) 온도·시간이 있는 데이터(spec.hj)는 그 효과를 물리 항(softening_basis)이 전담하므로
    랜덤 포레스트 입력에서 뺀다. 넣어 두면 '고온 PWHT는 주로 Cr-Mo 용접금속에만 했다'는
    데이터 편향을 배워 온도에 따라 값이 들쭉날쭉해진다.
    """
    X = np.atleast_2d(X)
    keys = spec.features
    keep = [i for i, k in enumerate(keys) if not (spec.hj and k in spec.hj)]
    return np.column_stack([X[:, keep], carbon_equivalent(X, keys)[:, None]])


def rf_feature_names(spec: DatasetSpec) -> list[str]:
    names = spec.elements + [p.name for p in spec.process if not (spec.hj and p.key in spec.hj)]
    return names + ["탄소당량"]


def softening_basis(spec: DatasetSpec, X: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """뜨임(PWHT) 연화 물리 항의 기저: (ΔP, ΔP·(CE−0.4)). ΔP = 450°C·1h를 넘는 뜨임 파라미터."""
    X = np.atleast_2d(X)
    keys = spec.features
    T, t = spec.hj
    dP = np.maximum(0.0, tempering_parameter(X[:, keys.index(T)], X[:, keys.index(t)]) - SOFTEN_START)
    ce = carbon_equivalent(X, keys)
    return dP, dP * (ce - 0.4)


def fit_softening(spec: DatasetSpec, df, target: str) -> tuple[float, float, int]:
    """같은 재료를 열처리만 바꿔 잰 쌍으로 연화 계수 (k0, k1)를 최소제곱으로 맞춘다."""
    X = df[spec.features].to_numpy(float)
    dP, dPce = softening_basis(spec, X)
    rows, ys = [], []
    for _, idx in df.groupby(spec.groups).indices.items():
        base = [i for i in idx if dP[i] == 0 and not np.isnan(df[target].iat[i])]
        if not base:
            continue
        y0 = df[target].to_numpy(float)[base].mean()
        for i in idx:
            if dP[i] > 0 and not np.isnan(df[target].iat[i]):
                rows.append([dP[i], dPce[i]])
                ys.append(df[target].iat[i] - y0)
    if len(rows) < 10:
        return 0.0, 0.0, len(rows)
    k, *_ = np.linalg.lstsq(np.array(rows), np.array(ys), rcond=None)
    return float(k[0]), float(k[1]), len(rows)


# ---------------------------------------------------------------------------
# 정방향 모델 묶음
# ---------------------------------------------------------------------------
class Bundle:
    """학습된 모델 + 보정값 + 적용 범위 검사기 (+ 물리 보정 계수)."""

    def __init__(self, spec: DatasetSpec, models: dict, calib: dict, checker: DomainChecker,
                 metrics: dict, softening: dict | None = None):
        self.spec_key = spec.key
        self.models, self.calib, self.checker, self.metrics = models, calib, checker, metrics
        self.softening = softening or {}

    @property
    def spec(self) -> DatasetSpec:
        return DATASETS[self.spec_key]

    def save(self) -> Path:
        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        path = model_path(self.spec_key)
        joblib.dump(self, path, compress=3)
        return path

    @staticmethod
    def load(key: str) -> "Bundle":
        path = model_path(key)
        if not path.exists():
            raise SystemExit(f"모델이 없습니다. 먼저 `python train.py`를 실행하세요. ({path.name})")
        b = joblib.load(path)
        if not hasattr(b, "softening"):
            raise SystemExit("모델 형식이 바뀌었습니다. `python train.py`로 다시 학습하세요.")
        return b

    def physics(self, X: np.ndarray, target: str) -> np.ndarray:
        if target not in self.softening:
            return np.zeros(len(np.atleast_2d(X)))
        k0, k1 = self.softening[target]
        dP, dPce = softening_basis(self.spec, X)
        return k0 * dP + k1 * dPce

    def _rf(self, model, X: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """랜덤 포레스트 평균·표준편차. spec.extra['smooth']의 변수는 주변 값으로 가우시안 평균해
        계단 모양(데이터에 있는 온도 사이에서 값이 안 변하는 문제)을 없앤다. 0(처리 안 함)은 그대로."""
        smooth = self.spec.extra.get("smooth", {})
        if not smooth:
            per_tree = np.stack([tree.predict(design_matrix(self.spec, X)) for tree in model.estimators_])
            return per_tree.mean(axis=0), per_tree.std(axis=0)
        offs = np.array([-1.5, -0.75, 0.0, 0.75, 1.5])
        w = np.exp(-0.5 * offs ** 2)
        w /= w.sum()
        means, stds = 0.0, 0.0
        for o, wi in zip(offs, w):
            Xs = X.copy()
            for key, sigma in smooth.items():
                j = self.spec.features.index(key)
                on = Xs[:, j] > 0
                Xs[on, j] = Xs[on, j] + o * sigma
            per_tree = np.stack([tree.predict(design_matrix(self.spec, Xs)) for tree in model.estimators_])
            means = means + wi * per_tree.mean(axis=0)
            stds = stds + wi * per_tree.std(axis=0)
        return means, stds

    def predict(self, X: np.ndarray) -> dict:
        """반환: {'level','dist', target: (평균, σ)} — σ는 90% 구간 반폭/1.645 (범위 밖이면 넓힘)."""
        X = np.atleast_2d(np.asarray(X, float))
        dist = self.checker.distance(X)
        level = self.checker.levels(dist)
        widen = np.vectorize(WIDEN.get)(level)
        out = {"dist": dist, "level": level}
        for t, model in self.models.items():
            rf_mean, std = self._rf(model, X)
            phys = self.physics(X, t)
            mean = rf_mean + phys
            k, floor = self.calib[t]
            sigma = k * np.maximum(std, floor) * widen / Z90
            sigma = np.sqrt(sigma ** 2 + (PHYS_REL_SD * phys) ** 2)
            out[t] = (mean, sigma)
        return out


# ---------------------------------------------------------------------------
# 야금 규칙
# ---------------------------------------------------------------------------
def equivalent_temper_T(T_c: float | np.ndarray, hours, ref_hours: float = REF_TEMPER_H):
    """뜨임 시간이 기준(1시간)과 다를 때, Hollomon-Jaffe 파라미터가 같은 '기준 시간 온도'로 바꾼다.

    (T+273)(C+log t) = (T_eq+273)(C+log t_ref)
    """
    T_c = np.asarray(T_c, float)
    hours = np.maximum(np.asarray(hours, float), 1e-3)
    T_eq = (T_c + 273.15) * (HJ_C + np.log10(hours)) / (HJ_C + np.log10(ref_hours)) - 273.15
    return np.where(T_c > 0, T_eq, 0.0)


def corrosion_index(comp: dict[str, float], P: float = 0.02) -> float:
    """ASTM G101 Legault-Leckie 대기 내식성(내후성) 지수. 6.0 이상이면 내후성강 수준.

    I = 26.01Cu + 3.88Ni + 1.20Cr + 1.49Si + 17.28P − 7.29Cu·Ni − 9.10Ni·P − 33.39Cu²
    (P는 설계 변수가 아니어서 기본 0.02%로 가정)
    """
    g = lambda e: comp.get(e, 0.0)
    cu, ni = g("Cu"), g("Ni")
    return (26.01 * cu + 3.88 * ni + 1.20 * g("Cr") + 1.49 * g("Si") + 17.28 * P
            - 7.29 * cu * ni - 9.10 * ni * P - 33.39 * cu ** 2)


def toughness_warnings(spec_key: str, comp: dict[str, float], proc: dict[str, float]) -> list[str]:
    """인성 관련 경험 규칙. 정량 예측이 아니라 피해야 할 조건을 알려 준다."""
    if spec_key != "lowalloy" or proc.get("cooling", 0) < 2:
        return []
    T = proc.get("temper_T", 0)
    w = []
    if T == 0:
        w.append("뜨임 없는 담금질 조직은 매우 취약합니다. 실제 부품에는 뜨임이 필요합니다.")
    elif 250 <= T <= 400:
        w.append("뜨임 온도 250~400°C는 '뜨임 마르텐사이트 취성(TME)' 구간이라 충격 인성이 떨어집니다.")
    elif 375 <= T <= 575 and comp.get("Ni", 0) + comp.get("Cr", 0) + comp.get("Mn", 0) > 1.5 and comp.get("Mo", 0) < 0.15:
        w.append("Ni·Cr·Mn강을 375~575°C에서 뜨임하거나 이 구간을 천천히 지나면 '뜨임 취성'이 생길 수 있습니다. "
                 "뜨임 뒤 빠르게 식히거나 Mo를 0.15~0.5% 넣으세요.")
    return w


def in_tme_window(proc_T: np.ndarray, cooling: np.ndarray) -> np.ndarray:
    return (cooling >= 2) & (proc_T >= 250) & (proc_T <= 400)


# ---------------------------------------------------------------------------
# 조성 파싱 / 표기
# ---------------------------------------------------------------------------
_TOKEN = re.compile(r"^([0-9]*\.?[0-9]+)\s*([A-Za-z]{1,2})$|^([A-Za-z]{1,2})\s*[=:]?\s*([0-9]*\.?[0-9]+)$")


def canonical(sym: str) -> str:
    return sym[0].upper() + sym[1:].lower()


def parse_composition(text: str, elements: list[str]) -> tuple[dict[str, float], list[str]]:
    """"Fe-0.07C-1.4Mn-1Ni" / "C=0.07, Mn=1.4" / "C0.07 Mn1.4" → ({원소: wt%}, 모르는 원소 목록)."""
    comp = {e: 0.0 for e in elements}
    unknown = []
    for tok in [t for t in re.split(r"[-,;\s]+", text.strip()) if t]:
        if tok.lower() == "fe":
            continue
        m = _TOKEN.match(tok)
        if not m:
            raise ValueError(f"'{tok}'을(를) 해석할 수 없습니다. 예: 0.07C 또는 C=0.07")
        value, sym = (float(m.group(1)), m.group(2)) if m.group(1) else (float(m.group(4)), m.group(3))
        sym = canonical(sym)
        if sym == "Fe":
            continue
        if sym in comp:
            comp[sym] += value
        else:
            unknown.append(f"{sym}={value:g}")
    if sum(comp.values()) >= 100:
        raise ValueError("합금 원소 합이 100%를 넘습니다.")
    return comp, unknown


def format_composition(comp: dict[str, float]) -> str:
    parts = []
    for e, v in comp.items():
        if v >= 0.0001:
            parts.append(f"{v:.4f}".rstrip("0").rstrip(".") + e)
    return "Fe-" + "-".join(parts) if parts else "Fe"


# ---------------------------------------------------------------------------
# 원료비 (대략)
# ---------------------------------------------------------------------------
def load_prices(path: str | Path | None = None) -> dict[str, float]:
    data = json.loads(Path(path or PRICES_PATH).read_text(encoding="utf-8"))
    return {k: float(v) for k, v in data["usd_per_kg"].items()}


def prices_info(path: str | Path | None = None) -> str:
    data = json.loads(Path(path or PRICES_PATH).read_text(encoding="utf-8"))
    return data.get("기준", "기준 미기재")


def material_cost(X_elem: np.ndarray, elements: list[str], prices: dict[str, float]) -> np.ndarray:
    """합금 1 kg의 원료비 추정(USD/kg) = Σ (wt%/100 × 원소 단가) + 잔부 Fe × Fe 단가."""
    X_elem = np.atleast_2d(X_elem)
    p = np.array([prices.get(e, 0.0) for e in elements])
    fe = 100 - X_elem.sum(axis=1)
    return (X_elem @ p + fe * prices["Fe"]) / 100


def cost_breakdown(comp: dict[str, float], prices: dict[str, float], top: int = 3) -> str:
    parts = [(e, v / 100 * prices.get(e, 0.0)) for e, v in comp.items() if v > 0]
    parts.append(("Fe", (100 - sum(comp.values())) / 100 * prices["Fe"]))
    parts.sort(key=lambda p: -p[1])
    return ", ".join(f"{e} {c:.2f}" for e, c in parts[:top])


def confidence(level: str, out_range: list[str], unknown: list[str]) -> str:
    if level == "안쪽" and not out_range and not unknown:
        return "높음"
    if level == "바깥" or len(out_range) >= 2 or unknown:
        return "낮음"
    return "중간"
