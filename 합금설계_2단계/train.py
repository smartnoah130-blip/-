"""2단계 학습: (조성 + 열처리/공정) → 항복강도·인장강도·연신율.

실행: python train.py [--data weld]
"""
from __future__ import annotations

import argparse
import sys

import numpy as np
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, r2_score
from sklearn.model_selection import GroupKFold

from core import (Bundle, DomainChecker, design_matrix, fit_softening, rf_feature_names,
                  softening_basis)
from datasets import DATASETS

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")
SEED = 42
COVERAGE = 90


def make_model() -> RandomForestRegressor:
    return RandomForestRegressor(n_estimators=300, min_samples_leaf=2, max_features=0.6,
                                 random_state=SEED, n_jobs=-1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="all", choices=list(DATASETS) + ["all"],
                    help="학습할 데이터 (기본: 전부)")
    args = ap.parse_args()
    for key in (DATASETS if args.data == "all" else [args.data]):
        train_one(DATASETS[key])
        print("\n" + "=" * 70 + "\n")


def train_one(spec) -> None:
    df = spec.loader()
    feats = spec.features
    X_all = df[feats].to_numpy(float)
    groups_all = df[spec.groups].to_numpy()
    print(f"데이터 [{spec.key}]: {spec.title}")
    print(f"  출처: {spec.citation}")
    print(f"  {len(df)}건, 서로 다른 재료 {len(np.unique(groups_all))}종. {spec.note}\n")

    cv = GroupKFold(n_splits=5, shuffle=True, random_state=SEED)

    # 적용 범위 기준: '처음 보는 재료'가 학습 데이터와 떨어진 거리 분포
    ref = np.zeros(len(X_all))
    for tr, te in cv.split(X_all, groups=groups_all):
        ref[te] = DomainChecker(X_all[tr], np.ones(1)).distance(X_all[te])
    checker = DomainChecker(X_all, ref)

    models, calib, metrics, softening = {}, {}, {}, {}
    names = rf_feature_names(spec)
    for t, (name, unit) in spec.targets.items():
        mask = df[t].notna().to_numpy()
        X, y, g = X_all[mask], df.loc[mask, t].to_numpy(float), groups_all[mask]
        D = design_matrix(spec, X)

        # 물리 보정 항: 뜨임(PWHT) 연화를 같은 재료 비교 쌍에서 맞춘 선형식으로 먼저 빼고,
        # 나머지(조성 효과 등)만 랜덤 포레스트가 배운다 → 데이터가 적은 고온 PWHT에서도 연화 경향 유지
        phys = np.zeros_like(y)
        if spec.hj:
            k0, k1, n_pairs = fit_softening(spec, df, t)
            softening[t] = (k0, k1)
            dP, dPce = softening_basis(spec, X)
            phys = k0 * dP + k1 * dPce
            print(f"   [{name}] PWHT 연화 물리 항: ΔP×({k0:+.1f} {k1:+.1f}×(CE−0.4)) {unit}  (비교 쌍 {n_pairs}개)")
        y_fit = y - phys

        pred, std = np.zeros_like(y), np.zeros_like(y)
        for tr, te in cv.split(D, groups=g):
            m = make_model().fit(D[tr], y_fit[tr])
            per_tree = np.stack([tree.predict(D[te]) for tree in m.estimators_])
            pred[te], std[te] = per_tree.mean(axis=0) + phys[te], per_tree.std(axis=0)

        err = np.abs(y - pred)
        floor = float(np.percentile(std, 5))
        k = float(np.percentile(err / np.maximum(std, floor), COVERAGE))
        cover = float(np.mean(err <= k * np.maximum(std, floor)) * 100)
        mae, r2 = mean_absolute_error(y, pred), r2_score(y, pred)
        print(f"[{name}] n={len(y)}  MAE={mae:.1f} {unit}  R²={r2:.3f}  "
              f"(평균 {y.mean():.0f}, 표준편차 {y.std():.0f} {unit})  90% 구간 포함률 {cover:.0f}%")

        final = make_model().fit(D, y_fit)
        top = np.argsort(final.feature_importances_)[::-1][:5]
        print("   중요 변수: " + ", ".join(f"{names[i]} {final.feature_importances_[i]:.2f}" for i in top))
        models[t], calib[t] = final, (k, floor)
        metrics[t] = {"mae": mae, "r2": r2, "n": int(len(y))}

    path = Bundle(spec, models, calib, checker, metrics, softening).save()
    print(f"\n교차검증은 같은 재료(열처리만 다른 행)를 한 묶음으로 나눠, 처음 보는 재료에 대한 성능입니다.")
    print(f"모델 저장: {path}")


if __name__ == "__main__":
    main()
