"""
ChEMBL BACE-1 Data Retrieval and Curation Pipeline

Retrieves authentic experimentally measured human BACE-1 (CHEMBL4822)
IC50 bioactivity records from the official ChEMBL REST API.
Curates, standardizes, filters, and labels data with pIC50 >= 6.0.
"""

import os
import sys
import json
import time
import requests
import numpy as np
import pandas as pd
from rdkit import Chem
from rdkit.Chem import AllChem

# Target and filtering constants
TARGET_CHEMBL_ID = "CHEMBL4822"  # Human Beta-secretase 1 (BACE-1)
STANDARD_TYPE = "IC50"
STANDARD_UNITS = "nM"
PIC50_THRESHOLD = 6.0  # 1,000 nM = 1 uM; active if IC50 <= 1000 nM (pIC50 >= 6.0)

RAW_DATA_PATH = "data/raw/bace_chembl_raw.json"
OUTPUT_CSV_PATH = "data/processed/bace_expanded.csv"
BASE_URL = "https://www.ebi.ac.uk/chembl/api/data/activity.json"


def fetch_all_chembl_activities(save_raw=True):
    print("=" * 60)
    print(f"Retrieving BACE-1 IC50 records for target: {TARGET_CHEMBL_ID}")
    print("=" * 60)

    params = {
        "target_chembl_id": TARGET_CHEMBL_ID,
        "standard_type": STANDARD_TYPE,
        "limit": 1000,
        "offset": 0
    }

    all_activities = []
    page = 1

    while True:
        try:
            print(f"📥 Page {page} | Requesting offset {params['offset']} (retrieved {len(all_activities)} so far)...")
            response = requests.get(BASE_URL, params=params, timeout=45)

            if response.status_code != 200:
                print(f"⚠️ ChEMBL API responded with status {response.status_code}. Retrying in 5s...")
                time.sleep(5)
                continue

            data = response.json()
            activities = data.get("activities", [])

            if not activities:
                break

            all_activities.extend(activities)
            page_meta = data.get("page_meta", {})
            total_count = page_meta.get("total_count", "unknown")
            print(f"   Downloaded {len(activities)} records (Total: {len(all_activities)} / {total_count})")

            if len(activities) < params["limit"]:
                break

            params["offset"] += params["limit"]
            page += 1
            time.sleep(0.3)  # Respect ChEMBL rate limits

        except Exception as e:
            print(f"❌ Error during request: {e}. Retrying in 5s...")
            time.sleep(5)

    print(f"\n✅ Total raw records retrieved from ChEMBL: {len(all_activities)}")

    if save_raw:
        os.makedirs(os.path.dirname(RAW_DATA_PATH), exist_ok=True)
        with open(RAW_DATA_PATH, "w", encoding="utf-8") as f:
            json.dump(all_activities, f)
        print(f"💾 Raw records cached to {RAW_DATA_PATH}")

    return all_activities


def standardize_smiles(smiles):
    """
    Standardizes SMILES using RDKit: parses, desalted/cleans where possible,
    and returns the canonical SMILES string. Returns None for unparseable molecules.
    """
    if not isinstance(smiles, str) or not smiles.strip():
        return None
    try:
        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            return None
        # Remove small salt fragments if present, keeping the largest organic component
        frags = Chem.GetMolFrags(mol, asMols=True)
        if len(frags) > 1:
            mol = max(frags, key=lambda m: m.GetNumHeavyAtoms())
        return Chem.MolToSmiles(mol, canonical=True)
    except Exception:
        return None


def curate_and_clean_activities(raw_activities):
    """
    Applies rigorous scientific curation:
    1. Filter for target_chembl_id == CHEMBL4822, standard_type == 'IC50'
    2. Filter standard_units == 'nM'
    3. Filter standard_relation in ['=', '~'] (exact quantitative measurement)
    4. Reject records with data_validity_comment indicating potential errors
    5. Clean standard_value > 0
    6. Standardize and canonicalize SMILES with RDKit
    7. Convert IC50 (nM) -> pIC50 (-log10(M))
    8. Discrepancy handling: group by canonical SMILES, aggregate replicates with median pIC50
    9. Assign binary label: 1 if median pIC50 >= 6.0 else 0
    """
    print("\n" + "=" * 60)
    print("Curating and Standardizing BACE-1 Bioactivity Records")
    print("=" * 60)

    df = pd.DataFrame(raw_activities)
    stage_counts = {"raw_total": len(df)}

    # 1. Target and type verification
    df = df[df["target_chembl_id"] == TARGET_CHEMBL_ID]
    df = df[df["standard_type"] == STANDARD_TYPE]
    stage_counts["after_target_and_type"] = len(df)
    print(f"1. Target CHEMBL4822 & Type IC50: {len(df)} records")

    # 2. Standard units verification
    df = df[df["standard_units"] == STANDARD_UNITS]
    stage_counts["after_units_nM"] = len(df)
    print(f"2. Standard Units 'nM': {len(df)} records")

    # 3. Standard relation verification (quantitative equality)
    # Exclude non-exact '>' or '<' bounds where exact IC50 is unknown
    valid_relations = ["=", "~"]
    df = df[df["standard_relation"].isin(valid_relations)]
    stage_counts["after_exact_relation"] = len(df)
    print(f"3. Exact relations ('=' or '~'): {len(df)} records")

    # 4. Check data validity comments (exclude flagged suspicious entries)
    # ChEMBL flags: e.g. "Outside typical range", "Manually flagged", etc.
    if "data_validity_comment" in df.columns:
        invalid_mask = df["data_validity_comment"].str.lower().str.contains(
            "outside|invalid|unusual|flagged", na=False
        )
        df = df[~invalid_mask]
    stage_counts["after_validity_filter"] = len(df)
    print(f"4. After validity comment check: {len(df)} records")

    # 5. Clean standard_value > 0 and numeric
    df["standard_value"] = pd.to_numeric(df["standard_value"], errors="coerce")
    df = df.dropna(subset=["standard_value", "canonical_smiles"])
    df = df[df["standard_value"] > 0]
    stage_counts["after_positive_numeric_value"] = len(df)
    print(f"5. Positive numeric standard_value: {len(df)} records")

    # 6. Canonicalize SMILES and validate structures
    print("6. Standardizing molecular structures via RDKit...")
    df["canonical_smiles"] = df["canonical_smiles"].apply(standardize_smiles)
    df = df.dropna(subset=["canonical_smiles"])
    stage_counts["after_rdkit_canonicalization"] = len(df)
    print(f"   Valid RDKit molecules: {len(df)} records")

    # 7. Convert IC50 in nM to pIC50 in -log10(Molar)
    # IC50 (M) = standard_value * 1e-9
    # pIC50 = -log10(standard_value * 1e-9) = 9.0 - log10(standard_value)
    df["pIC50"] = -np.log10(df["standard_value"] * 1e-9)

    # Sanity filter: typical small-molecule bioactivity pIC50 falls in [2.0, 12.0]
    df = df[(df["pIC50"] >= 2.0) & (df["pIC50"] <= 12.0)]
    stage_counts["after_realistic_pIC50_range"] = len(df)
    print(f"7. Plausible bioactivity range (pIC50 2-12): {len(df)} records")

    # 8. Deduplicate and handle replicates/conflicts
    # For multiple experimental measurements of the same compound:
    # Use median pIC50 to robustly eliminate measurement variance/outliers
    grouped = df.groupby("canonical_smiles").agg(
        pIC50_median=("pIC50", "median"),
        pIC50_std=("pIC50", "std"),
        num_measurements=("pIC50", "count"),
        molecule_chembl_id=("molecule_chembl_id", "first")
    ).reset_index()

    grouped["pIC50"] = grouped["pIC50_median"]
    # Threshold: pIC50 >= 6.0 corresponds to IC50 <= 1000 nM (1 uM)
    grouped["label"] = (grouped["pIC50"] >= PIC50_THRESHOLD).astype(int)
    stage_counts["unique_molecules"] = len(grouped)

    active_count = int(grouped["label"].sum())
    inactive_count = len(grouped) - active_count
    stage_counts["active_molecules"] = active_count
    stage_counts["inactive_molecules"] = inactive_count

    print(f"8. Unique compounds after replicate aggregation: {len(grouped)}")
    print(f"   - ACTIVE   (pIC50 >= 6.0 / IC50 <= 1 uM) : {active_count} ({active_count/len(grouped)*100:.1f}%)")
    print(f"   - INACTIVE (pIC50 < 6.0  / IC50 > 1 uM)  : {inactive_count} ({inactive_count/len(grouped)*100:.1f}%)")

    # Save summary log alongside dataset
    curation_summary = {
        "target_chembl_id": TARGET_CHEMBL_ID,
        "target_name": "Beta-secretase 1 (Human BACE-1)",
        "source": BASE_URL,
        "standard_type": STANDARD_TYPE,
        "standard_units": STANDARD_UNITS,
        "pic50_threshold": PIC50_THRESHOLD,
        "stage_counts": stage_counts
    }
    with open("data/processed/curation_summary.json", "w", encoding="utf-8") as f:
        json.dump(curation_summary, f, indent=2)

    os.makedirs(os.path.dirname(OUTPUT_CSV_PATH), exist_ok=True)
    grouped.to_csv(OUTPUT_CSV_PATH, index=False)
    print(f"\n💾 Curated dataset saved to: {OUTPUT_CSV_PATH}")

    return grouped, curation_summary


def main():
    # If cached raw data already exists, option to load or re-fetch
    raw_data = None
    if os.path.exists(RAW_DATA_PATH):
        print(f"Found cached raw data at {RAW_DATA_PATH}, checking size...")
        try:
            with open(RAW_DATA_PATH, "r", encoding="utf-8") as f:
                raw_data = json.load(f)
            print(f"Loaded {len(raw_data)} cached records.")
        except Exception:
            raw_data = None

    if not raw_data:
        raw_data = fetch_all_chembl_activities()

    if not raw_data:
        print("❌ Failed to retrieve ChEMBL data.")
        sys.exit(1)

    df_clean, summary = curate_and_clean_activities(raw_data)
    print(f"\n🎉 Curation pipeline complete: {len(df_clean)} verified compounds ready for featurization.")


if __name__ == "__main__":
    main()
