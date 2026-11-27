import pandas as pd
import numpy as np
import warnings
warnings.filterwarnings('ignore')
from config import data_path
from feature_pipeline import load_v3_dataset, build_features_from_v3
from train_classifier import train_classifier, walk_forward_eval, find_optimal_threshold, evaluate_on_test

df = load_v3_dataset(data_path())
X, y, meta, cols = build_features_from_v3(df)

print(f"Full X range: {X.index.min()} -> {X.index.max()}")
print(f"Full shape: {X.shape}")
print(f"Full target rate: {y.mean():.3f}")

# Multiple holdout windows across 2024-2026: (train_end, test_month)
holdouts = [
    ('2024-03-31', '2024-04'),
    ('2024-06-30', '2024-07'),
    ('2024-09-30', '2024-10'),
    ('2024-12-31', '2025-01'),
    ('2025-03-31', '2025-04'),
    ('2025-06-30', '2025-07'),
    ('2025-09-30', '2025-10'),
    ('2025-12-31', '2026-01'),
    ('2026-03-31', '2026-04'),
]

print('Test Month | Train PR-AUC | Test PR-AUC | Test Prec | Test Rec | Test F1 | Test Neg% | Train Size | Test Size')
print('-----------|--------------|-------------|-----------|----------|---------|----------|-----------|-----------')

for train_end_str, test_month_str in holdouts:
    train_start = pd.Timestamp('2024-01-01', tz='Europe/Berlin')
    train_end = pd.Timestamp(train_end_str, tz='Europe/Berlin')
    test_start = pd.Timestamp(test_month_str + '-01', tz='Europe/Berlin')
    test_end = test_start + pd.offsets.MonthEnd(1)
    
    if test_start <= train_start or test_start > X.index.max():
        print(f'{test_month_str} | SKIP: out of range')
        continue
        
    train_mask = (X.index >= train_start) & (X.index <= train_end)
    test_mask = (X.index >= test_start) & (X.index <= test_end)
    
    if train_mask.sum() < 1000 or test_mask.sum() < 100:
        print(f'{test_month_str} | SKIP: too small (train={train_mask.sum()}, test={test_mask.sum()})')
        continue
        
    X_tr, y_tr = X[train_mask], y[train_mask]
    X_te, y_te = X[test_mask], y[test_mask]
    
    # Skip if no positive class in train or test
    if y_tr.sum() == 0 or y_te.sum() == 0:
        print(f'{test_month_str} | SKIP: no positive class (train pos={y_tr.sum()}, test pos={y_te.sum()})')
        continue
    
    try:
        cv = walk_forward_eval(X_tr, y_tr, n_splits=3)
        model, _ = train_classifier(X_tr, y_tr)
        y_proba = model.predict_proba(X_tr)[:, 1]
        threshold = find_optimal_threshold(y_tr, y_proba)
        test_m = evaluate_on_test(model, X_te, y_te, threshold)
        
        print(f'{test_month_str} | {cv["pr_auc"]:.3f}       | {test_m["test_pr_auc"]:.3f}        | {test_m["test_precision"]:.3f}     | {test_m["test_recall"]:.3f}    | {test_m["test_f1"]:.3f}  | {test_m["test_negative_rate"]:.1%} | {train_mask.sum():5d} | {test_mask.sum():5d}')
    except Exception as e:
        print(f'{test_month_str} | ERROR: {e}')