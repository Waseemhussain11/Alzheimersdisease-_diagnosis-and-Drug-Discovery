"""
Classical Model Training and Evaluation Pipeline

Trains and evaluates:
1. XGBoost Classifier
2. Random Forest Classifier
3. Ensemble Classifier (weights optimized on Validation set)

Evaluates on out-of-scaffold test partition with full metrics:
- Accuracy, Balanced Accuracy
- Precision, Recall, F1-Score
- ROC-AUC, PR-AUC (Average Precision)
- Confusion Matrix

Saves models, metrics JSON, and training metadata.
"""

import os
import sys
import json
import joblib
import numpy as np
import pandas as pd
from xgboost import XGBClassifier
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    precision_score,
    recall_score,
    f1_score,
    roc_auc_score,
    average_precision_score,
    confusion_matrix,
    classification_report
)

# Add src to path
sys.path.append("src")
from data_loader import load_bace_data

MODELS_DIR = "models"
REPORTS_DIR = "reports"
METRICS_OUTPUT_PATH = "reports/classical_bace1_metrics.json"


def train_xgboost(X_train, y_train, X_val=None, y_val=None):
    print("\n" + "=" * 60)
    print("Training XGBoost Classifier...")
    print("=" * 60)

    # Class weighting to handle imbalance
    scale_pos_weight = np.sum(y_train == 0) / np.sum(y_train == 1)

    model = XGBClassifier(
        n_estimators=200,
        max_depth=6,
        learning_rate=0.08,
        scale_pos_weight=scale_pos_weight,
        eval_metric="logloss",
        random_state=42,
        n_jobs=-1
    )

    if X_val is not None and y_val is not None:
        model.fit(
            X_train, y_train,
            eval_set=[(X_val, y_val)],
            verbose=False
        )
    else:
        model.fit(X_train, y_train)

    print("✅ XGBoost training complete!")
    return model


def train_random_forest(X_train, y_train):
    print("\n" + "=" * 60)
    print("Training Random Forest Classifier...")
    print("=" * 60)

    model = RandomForestClassifier(
        n_estimators=200,
        max_depth=12,
        class_weight="balanced",
        random_state=42,
        n_jobs=-1
    )

    model.fit(X_train, y_train)
    print("✅ Random Forest training complete!")
    return model


def find_best_ensemble_weights(xgb_model, rf_model, X_val, y_val):
    """
    Grid-search validation set for the optimal weighting between XGBoost and RF.
    Tests weight ratios from 0.0 to 1.0 (in increments of 0.05).
    """
    print("\n" + "=" * 60)
    print("Validation-Based Ensemble Weight Selection")
    print("=" * 60)

    p_xgb_val = xgb_model.predict_proba(X_val)[:, 1]
    p_rf_val = rf_model.predict_proba(X_val)[:, 1]

    best_w = 0.55
    best_score = -1.0
    weight_results = []

    for w_xgb in np.linspace(0.0, 1.0, 21):
        w_rf = 1.0 - w_xgb
        p_ens = w_xgb * p_xgb_val + w_rf * p_rf_val
        score = roc_auc_score(y_val, p_ens)
        f1 = f1_score(y_val, (p_ens >= 0.5).astype(int))
        weight_results.append({
            "w_xgb": round(float(w_xgb), 2),
            "w_rf": round(float(w_rf), 2),
            "val_roc_auc": round(float(score), 4),
            "val_f1": round(float(f1), 4)
        })
        if score > best_score:
            best_score = score
            best_w = round(float(w_xgb), 2)

    best_w_rf = round(1.0 - best_w, 2)
    print(f"Validation grid search complete across 21 weight pairs.")
    print(f"Optimal weights on validation set: {best_w*100:.0f}% XGBoost + {best_w_rf*100:.0f}% Random Forest")
    print(f"Best Validation ROC-AUC: {best_score:.4f}")

    return best_w, best_w_rf, weight_results


def calculate_metrics(y_true, y_pred, y_prob, model_name):
    cm = confusion_matrix(y_true, y_pred).tolist()
    acc = float(accuracy_score(y_true, y_pred))
    bal_acc = float(balanced_accuracy_score(y_true, y_pred))
    prec = float(precision_score(y_true, y_pred, zero_division=0))
    rec = float(recall_score(y_true, y_pred, zero_division=0))
    f1 = float(f1_score(y_true, y_pred, zero_division=0))
    roc_auc = float(roc_auc_score(y_true, y_prob))
    pr_auc = float(average_precision_score(y_true, y_prob))

    # Print summary
    print(f"\n--- {model_name} Test Evaluation ---")
    print(f"  Accuracy          : {acc*100:.2f}%")
    print(f"  Balanced Accuracy : {bal_acc*100:.2f}%")
    print(f"  Precision         : {prec:.4f}")
    print(f"  Recall            : {rec:.4f}")
    print(f"  F1-Score          : {f1:.4f}")
    print(f"  ROC-AUC           : {roc_auc:.4f}")
    print(f"  PR-AUC            : {pr_auc:.4f}")
    print(f"  Confusion Matrix  : TN={cm[0][0]}, FP={cm[0][1]}, FN={cm[1][0]}, TP={cm[1][1]}")

    return {
        "model_name": model_name,
        "accuracy": acc,
        "balanced_accuracy": bal_acc,
        "precision": prec,
        "recall": rec,
        "f1_score": f1,
        "roc_auc": roc_auc,
        "pr_auc": pr_auc,
        "confusion_matrix": cm,
        "classification_report": classification_report(y_true, y_pred, target_names=["INACTIVE", "ACTIVE"], output_dict=True)
    }


def main():
    os.makedirs(MODELS_DIR, exist_ok=True)
    os.makedirs(REPORTS_DIR, exist_ok=True)

    # 1. Load data
    data = load_bace_data()
    X_train, y_train = data["X_train"], data["y_train"]
    X_val, y_val = data["X_val"], data["y_val"]
    X_test, y_test = data["X_test"], data["y_test"]

    # 2. Train XGBoost
    xgb_model = train_xgboost(X_train, y_train, X_val, y_val)

    # 3. Train Random Forest
    rf_model = train_random_forest(X_train, y_train)

    # 4. Determine ensemble weights via validation set
    w_xgb, w_rf, weight_search = find_best_ensemble_weights(xgb_model, rf_model, X_val, y_val)

    # 5. Evaluate on held-out out-of-scaffold test set
    print("\n" + "=" * 60)
    print("EVALUATION ON HELD-OUT OUT-OF-SCAFFOLD TEST SET (N = 1617)")
    print("=" * 60)

    # XGBoost test
    p_xgb_test = xgb_model.predict_proba(X_test)[:, 1]
    pred_xgb_test = (p_xgb_test >= 0.5).astype(int)
    metrics_xgb = calculate_metrics(y_test, pred_xgb_test, p_xgb_test, "XGBoost Classifier")

    # RF test
    p_rf_test = rf_model.predict_proba(X_test)[:, 1]
    pred_rf_test = (p_rf_test >= 0.5).astype(int)
    metrics_rf = calculate_metrics(y_test, pred_rf_test, p_rf_test, "Random Forest Classifier")

    # Ensemble test
    p_ens_test = w_xgb * p_xgb_test + w_rf * p_rf_test
    pred_ens_test = (p_ens_test >= 0.5).astype(int)
    metrics_ens = calculate_metrics(
        y_test, pred_ens_test, p_ens_test,
        f"Consensus Ensemble ({int(w_xgb*100)}:{int(w_rf*100)})"
    )

    # 6. Save models
    xgb_save_path = os.path.join(MODELS_DIR, "classical_model.pkl")
    rf_save_path = os.path.join(MODELS_DIR, "rf_model.pkl")
    joblib.dump(xgb_model, xgb_save_path)
    joblib.dump(rf_model, rf_save_path)
    print(f"\n💾 Saved XGBoost model to {xgb_save_path}")
    print(f"💾 Saved Random Forest model to {rf_save_path}")

    # 7. Save comprehensive metrics report
    report = {
        "dataset": "ChEMBL Human BACE-1 (CHEMBL4822) IC50 Curated",
        "split_method": "Bemis-Murcko Scaffold Split",
        "train_size": len(X_train),
        "val_size": len(X_val),
        "test_size": len(X_test),
        "features": "1024-bit Morgan Fingerprints (radius 2)",
        "ensemble_weights": {"xgboost": w_xgb, "random_forest": w_rf},
        "models": {
            "xgboost": metrics_xgb,
            "random_forest": metrics_rf,
            "ensemble": metrics_ens
        },
        "validation_weight_search": weight_search
    }

    with open(METRICS_OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print(f"📊 Comprehensive evaluation report saved to {METRICS_OUTPUT_PATH}")

    print("\n🎉 Classical BACE-1 training and evaluation complete!")


if __name__ == "__main__":
    main()
