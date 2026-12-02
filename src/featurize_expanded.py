"""
Featurization Pipeline for Curated BACE-1 Dataset

Generates 1024-bit Morgan Fingerprints (radius 2, ECFP4-equivalent)
using RDKit for all curated molecules in data/processed/bace_expanded.csv.
Saves X_expanded.npy and y_expanded.npy.
"""

import os
import sys
import pandas as pd
import numpy as np
from tqdm import tqdm
from rdkit import Chem
from rdkit.Chem import AllChem

INPUT_CSV = "data/processed/bace_expanded.csv"
OUTPUT_X = "data/processed/X_expanded.npy"
OUTPUT_Y = "data/processed/y_expanded.npy"


def smiles_to_fingerprint(smiles, n_bits=1024, radius=2):
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return None
    fp = AllChem.GetMorganFingerprintAsBitVect(mol, radius=radius, nBits=n_bits)
    return np.array(fp, dtype=np.uint8)


def featurize():
    if not os.path.exists(INPUT_CSV):
        print(f"❌ Input file {INPUT_CSV} not found!")
        sys.exit(1)

    print("=" * 60)
    print("Featurizing Curated BACE-1 Dataset (1024-bit Morgan, radius 2)")
    print("=" * 60)

    df = pd.read_csv(INPUT_CSV)
    print(f"Loaded {len(df)} compounds from {INPUT_CSV}")

    X_list = []
    y_list = []
    valid_indices = []

    for idx, row in enumerate(tqdm(df.itertuples(), total=len(df), desc="Computing Fingerprints")):
        fp = smiles_to_fingerprint(row.canonical_smiles)
        if fp is not None:
            X_list.append(fp)
            y_list.append(row.label)
            valid_indices.append(idx)
        else:
            print(f"⚠️ Warning: Could not featurize index {idx}: {row.canonical_smiles}")

    X = np.array(X_list, dtype=np.uint8)
    y = np.array(y_list, dtype=np.int64)

    # Save features and labels
    np.save(OUTPUT_X, X)
    np.save(OUTPUT_Y, y)

    # If any invalid molecules were skipped, update CSV to keep row-alignment
    if len(valid_indices) != len(df):
        print(f"Filtering CSV to {len(valid_indices)} valid featurized compounds...")
        df = df.iloc[valid_indices].reset_index(drop=True)
        df.to_csv(INPUT_CSV, index=False)

    print(f"\n✅ Featurization complete!")
    print(f"   X shape : {X.shape} (dtype: {X.dtype})")
    print(f"   y shape : {y.shape} (dtype: {y.dtype})")
    print(f"   Active (1)   : {int(np.sum(y == 1))} ({np.mean(y == 1)*100:.2f}%)")
    print(f"   Inactive (0) : {int(np.sum(y == 0))} ({np.mean(y == 0)*100:.2f}%)")
    print(f"📁 Saved to {OUTPUT_X} and {OUTPUT_Y}")


if __name__ == "__main__":
    featurize()
