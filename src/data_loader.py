"""
Data Loader with Scaffold-Based Splitting for BACE-1 Dataset

Implements Bemis-Murcko scaffold splitting to ensure zero molecular analogue leakage
between training and test partitions.
Saves split metadata for complete experimental reproducibility.
"""

import os
import json
import numpy as np
import pandas as pd
from rdkit import Chem
from rdkit.Chem.Scaffolds import MurckoScaffold
from collections import defaultdict

CSV_PATH = "data/processed/bace_expanded.csv"
X_PATH = "data/processed/X_expanded.npy"
Y_PATH = "data/processed/y_expanded.npy"
SPLIT_METADATA_PATH = "data/processed/scaffold_split_metadata.json"


def generate_scaffold(smiles, include_chirality=False):
    """Generates the Bemis-Murcko scaffold SMILES string for a molecule."""
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return ""
    try:
        return MurckoScaffold.MurckoScaffoldSmiles(mol=mol, includeChirality=include_chirality)
    except Exception:
        return ""


def scaffold_split(df, test_size=0.2, val_size=0.1, random_seed=42):
    """
    Partitions dataset by Bemis-Murcko scaffolds into train, val, and test sets.
    Scaffolds with the most compounds are distributed to balance partitions,
    ensuring that no structural scaffold appears in more than one partition.
    """
    print(f"Generating Bemis-Murcko scaffolds for {len(df)} compounds...")
    scaffold_to_indices = defaultdict(list)

    for idx, smiles in enumerate(df["canonical_smiles"]):
        scaffold = generate_scaffold(smiles)
        scaffold_to_indices[scaffold].append(idx)

    # Sort scaffold sets by size (largest scaffolds first) for deterministic, balanced allocation
    scaffold_sets = list(scaffold_to_indices.values())
    scaffold_sets.sort(key=lambda s: len(s), reverse=True)

    total_len = len(df)
    n_test = int(np.floor(test_size * total_len))
    n_val = int(np.floor(val_size * total_len))
    n_train = total_len - n_test - n_val

    train_indices = []
    val_indices = []
    test_indices = []

    for s_set in scaffold_sets:
        if len(test_indices) + len(s_set) <= n_test:
            test_indices.extend(s_set)
        elif len(val_indices) + len(s_set) <= n_val:
            val_indices.extend(s_set)
        else:
            train_indices.extend(s_set)

    # Ensure integer lists
    train_indices = np.array(train_indices, dtype=np.int64)
    val_indices = np.array(val_indices, dtype=np.int64)
    test_indices = np.array(test_indices, dtype=np.int64)

    return train_indices, val_indices, test_indices


def load_bace_data(test_size=0.2, val_size=0.1, random_seed=42, use_cache=True):
    """
    Loads features X and labels y, along with scaffold-partitioned indices.
    """
    if not os.path.exists(X_PATH) or not os.path.exists(Y_PATH) or not os.path.exists(CSV_PATH):
        raise FileNotFoundError(
            f"Missing required data files. Ensure {CSV_PATH}, {X_PATH}, and {Y_PATH} exist."
        )

    X = np.load(X_PATH)
    y = np.load(Y_PATH)
    df = pd.read_csv(CSV_PATH)

    assert len(X) == len(y) == len(df), f"Shape mismatch: X={len(X)}, y={len(y)}, df={len(df)}"

    train_idx, val_idx, test_idx = scaffold_split(df, test_size=test_size, val_size=val_size, random_seed=random_seed)

    split_metadata = {
        "method": "Bemis-Murcko Scaffold Split",
        "total_compounds": len(df),
        "train_count": len(train_idx),
        "val_count": len(val_idx),
        "test_count": len(test_idx),
        "train_active": int(np.sum(y[train_idx] == 1)),
        "train_inactive": int(np.sum(y[train_idx] == 0)),
        "val_active": int(np.sum(y[val_idx] == 1)),
        "val_inactive": int(np.sum(y[val_idx] == 0)),
        "test_active": int(np.sum(y[test_idx] == 1)),
        "test_inactive": int(np.sum(y[test_idx] == 0)),
        "test_active_ratio": float(np.mean(y[test_idx] == 1)),
        "train_active_ratio": float(np.mean(y[train_idx] == 1)),
        "test_indices": test_idx.tolist(),
        "val_indices": val_idx.tolist(),
        "train_indices": train_idx.tolist()
    }

    with open(SPLIT_METADATA_PATH, "w", encoding="utf-8") as f:
        json.dump(split_metadata, f, indent=2)

    print("=" * 60)
    print("Scaffold-Based Split Summary")
    print("=" * 60)
    print(f"Total Samples  : {len(df)}")
    print(f"Train Samples  : {len(train_idx)} ({len(train_idx)/len(df)*100:.1f}%) | Active: {split_metadata['train_active']}, Inactive: {split_metadata['train_inactive']}")
    print(f"Val Samples    : {len(val_idx)} ({len(val_idx)/len(df)*100:.1f}%) | Active: {split_metadata['val_active']}, Inactive: {split_metadata['val_inactive']}")
    print(f"Test Samples   : {len(test_idx)} ({len(test_idx)/len(df)*100:.1f}%) | Active: {split_metadata['test_active']}, Inactive: {split_metadata['test_inactive']}")
    print(f"Split metadata saved to: {SPLIT_METADATA_PATH}")

    return {
        "X_train": X[train_idx],
        "y_train": y[train_idx],
        "X_val": X[val_idx],
        "y_val": y[val_idx],
        "X_test": X[test_idx],
        "y_test": y[test_idx],
        "train_idx": train_idx,
        "val_idx": val_idx,
        "test_idx": test_idx,
        "df": df
    }


if __name__ == "__main__":
    data = load_bace_data()
    print("\n✅ data_loader.py completed successfully!")
