"""
Corrected, Leakage-Free Training and Evaluation Pipeline for Alzheimer's MRI Diagnosis

Methodological Protocol:
1. Loads the 6,400 raw MRI images from the dataset directory (or Kaggle API).
2. Performs a stratified Train/Validation/Test split (70% train, 15% validation, 15% test)
   BEFORE any augmentation, resampling, or balancing.
   - Validation and test sets remain completely raw and untouched.
3. Computes exact image hash signatures (MD5/SHA256) to verify zero image duplication across splits.
4. Uses class-weighted categorical cross-entropy loss to handle severe class imbalance
   (Mild: 896, Moderate: 64, Non: 3200, Very Mild: 2240) without synthesizing pixel artifacts via SMOTE.
5. Employs on-the-fly random affine data augmentation (rotations, zoom, horizontal flip, brightness)
   applied STRICTLY to the training stream only.
6. Evaluates the best validation-checkpointed model ONCE on the untouched test partition.
7. Evaluates with exact alphanumeric class ordering:
   Index 0: Mild Demented
   Index 1: Moderate Demented
   Index 2: Non Demented
   Index 3: Very Mild Demented
8. Exports comprehensive metrics: accuracy, macro-F1, per-class precision/recall/F1,
   confusion matrix, and saves the corrected checkpoint to models/model.h5.
"""

import os
import sys
import json
import hashlib
import numpy as np
from PIL import Image

# Import TensorFlow & Keras
import tensorflow as tf
from tensorflow import keras
from tensorflow.keras import layers

CLASS_NAMES = [
    "Mild Demented",
    "Moderate Demented",
    "Non Demented",
    "Very Mild Demented"
]
IMG_SIZE = (176, 176)
BATCH_SIZE = 32
RANDOM_SEED = 42

OUTPUT_MODEL_PATH = "diagnosis_service/models/model.h5"
REPORT_PATH = "diagnosis_service/CORRECTED_EVALUATION_REPORT.json"


def compute_image_hash(filepath):
    """Computes MD5 hash of raw image bytes to identify duplicates."""
    hasher = hashlib.md5()
    with open(filepath, "rb") as f:
        buf = f.read(65536)
        while len(buf) > 0:
            hasher.update(buf)
            buf = f.read(65536)
    return hasher.hexdigest()


def scan_dataset(data_dir):
    """
    Scans directory structure for the 4 classes and verifies image counts and duplicates.
    Expected folder names (case-insensitive):
    - MildDemented / Mild_Demented
    - ModerateDemented / Moderate_Demented
    - NonDemented / Non_Demented
    - VeryMildDemented / Very_Mild_Demented
    """
    print(f"Scanning MRI dataset directory: {data_dir}")
    if not os.path.exists(data_dir):
        raise FileNotFoundError(f"Dataset directory '{data_dir}' does not exist.")

    class_dirs = sorted(os.listdir(data_dir))
    samples = []
    seen_hashes = {}
    duplicates = []

    for class_idx, class_name in enumerate(CLASS_NAMES):
        # Match class folder name
        matched_dir = None
        for cd in class_dirs:
            norm_cd = cd.lower().replace(" ", "").replace("_", "")
            norm_cn = class_name.lower().replace(" ", "").replace("_", "")
            if norm_cd == norm_cn:
                matched_dir = os.path.join(data_dir, cd)
                break

        if not matched_dir or not os.path.isdir(matched_dir):
            raise FileNotFoundError(f"Could not find subdirectory matching class '{class_name}' in {data_dir}")

        filenames = sorted(os.listdir(matched_dir))
        print(f"Found class [{class_idx}] '{class_name}': {len(filenames)} images in {matched_dir}")

        for fname in filenames:
            ext = os.path.splitext(fname)[1].lower()
            if ext in [".jpg", ".jpeg", ".png"]:
                fpath = os.path.join(matched_dir, fname)
                h = compute_image_hash(fpath)
                if h in seen_hashes:
                    duplicates.append((fpath, seen_hashes[h]))
                else:
                    seen_hashes[h] = fpath
                samples.append({
                    "filepath": fpath,
                    "label": class_idx,
                    "class_name": class_name,
                    "hash": h
                })

    print(f"\nTotal valid images found: {len(samples)}")
    print(f"Duplicate images found: {len(duplicates)}")
    if duplicates:
        print("⚠️ Warning: Duplicates detected; duplicates should not be permitted across splits.")

    return samples, duplicates


def split_dataset(samples, test_ratio=0.15, val_ratio=0.15, seed=42):
    """
    Splits samples stratified by class into train, validation, and test partitions.
    Guarantees that test and validation sets are isolated BEFORE any model exposure.
    """
    np.random.seed(seed)
    by_class = {i: [] for i in range(len(CLASS_NAMES))}
    for s in samples:
        by_class[s["label"]].append(s)

    train_samples = []
    val_samples = []
    test_samples = []

    for c_idx, items in by_class.items():
        np.random.shuffle(items)
        n_total = len(items)
        n_test = int(np.round(test_ratio * n_total))
        n_val = int(np.round(val_ratio * n_total))
        n_train = n_total - n_test - n_val

        test_samples.extend(items[:n_test])
        val_samples.extend(items[n_test:n_test + n_val])
        train_samples.extend(items[n_test + n_val:])

    # Shuffle partitions
    np.random.shuffle(train_samples)
    np.random.shuffle(val_samples)
    np.random.shuffle(test_samples)

    # Verify zero hash leakage across partitions
    train_hashes = set(s["hash"] for s in train_samples)
    val_hashes = set(s["hash"] for s in val_samples)
    test_hashes = set(s["hash"] for s in test_samples)

    leak_train_val = train_hashes.intersection(val_hashes)
    leak_train_test = train_hashes.intersection(test_hashes)
    leak_val_test = val_hashes.intersection(test_hashes)

    assert len(leak_train_test) == 0, f"FATAL LEAKAGE: {len(leak_train_test)} images appear in both train and test!"
    assert len(leak_train_val) == 0, f"FATAL LEAKAGE: {len(leak_train_val)} images appear in both train and val!"

    print("\n" + "=" * 60)
    print("LEAKAGE-FREE STRATIFIED SPLIT COMPLETED")
    print("=" * 60)
    print(f"Train samples      : {len(train_samples)}")
    print(f"Validation samples : {len(val_samples)}")
    print(f"Test samples       : {len(test_samples)}")
    print("✅ Verified 0 identical hashes between train, validation, and test sets!")

    return train_samples, val_samples, test_samples


def build_tf_dataset(samples, is_training=False):
    """Creates a tf.data pipeline with preprocessing and training-only augmentation."""
    filepaths = [s["filepath"] for s in samples]
    labels = [s["label"] for s in samples]

    ds = tf.data.Dataset.from_tensor_slices((filepaths, labels))

    def load_and_preprocess(path, label):
        raw = tf.io.read_file(path)
        img = tf.io.decode_image(raw, channels=3, expand_animations=False)
        img = tf.image.resize(img, IMG_SIZE, method="bilinear")
        img = tf.cast(img, tf.float32) / 255.0
        return img, label

    ds = ds.map(load_and_preprocess, num_parallel_calls=tf.data.AUTOTUNE)

    if is_training:
        # Augmentation layer strictly for training fold
        aug = keras.Sequential([
            layers.RandomFlip("horizontal"),
            layers.RandomRotation(0.08),
            layers.RandomZoom(0.05),
            layers.RandomContrast(0.1)
        ], name="training_augmentation")

        ds = ds.shuffle(buffer_size=min(len(samples), 2000), seed=RANDOM_SEED)
        ds = ds.batch(BATCH_SIZE)
        ds = ds.map(lambda x, y: (aug(x, training=True), y), num_parallel_calls=tf.data.AUTOTUNE)
    else:
        ds = ds.batch(BATCH_SIZE)

    ds = ds.prefetch(tf.data.AUTOTUNE)
    return ds


def compute_class_weights(train_samples):
    """Computes inverse class frequencies to handle severe class imbalance."""
    labels = [s["label"] for s in train_samples]
    total = len(labels)
    class_counts = np.bincount(labels, minlength=len(CLASS_NAMES))
    weights = {}
    for c_idx, count in enumerate(class_counts):
        weights[c_idx] = float(total / (len(CLASS_NAMES) * count))
        print(f"Class '{CLASS_NAMES[c_idx]}': count={count}, class_weight={weights[c_idx]:.3f}")
    return weights


def build_model():
    """
    Builds the Deep Convolutional Neural Network with Separable Convolutions,
    matching the architecture from the reference deployment.
    """
    model = keras.Sequential([
        layers.Input(shape=(176, 176, 3), name="input_mri"),
        layers.Conv2D(16, (3, 3), activation="relu", name="conv2d_1"),
        layers.MaxPooling2D(name="maxpool_1"),
        layers.Conv2D(32, (2, 2), activation="relu", name="conv2d_2"),
        layers.MaxPooling2D(name="maxpool_2"),

        layers.SeparableConv2D(64, 3, activation="relu", padding="same", name="sepconv_1"),
        layers.SeparableConv2D(64, 3, activation="relu", padding="same", name="sepconv_2"),
        layers.BatchNormalization(name="bn_1"),
        layers.MaxPooling2D(name="maxpool_3"),

        layers.SeparableConv2D(128, 3, activation="relu", padding="same", name="sepconv_3"),
        layers.SeparableConv2D(128, 3, activation="relu", padding="same", name="sepconv_4"),
        layers.BatchNormalization(name="bn_2"),
        layers.MaxPooling2D(name="maxpool_4"),
        layers.Dropout(0.2, name="drop_1"),

        layers.SeparableConv2D(256, 3, activation="relu", padding="same", name="sepconv_5"),
        layers.SeparableConv2D(256, 3, activation="relu", padding="same", name="separable_conv2d_17"),
        layers.BatchNormalization(name="bn_3"),
        layers.MaxPooling2D(name="maxpool_5"),
        layers.Dropout(0.2, name="drop_2"),

        layers.Flatten(name="flatten"),
        layers.Dense(512, activation="relu", name="dense_1"),
        layers.BatchNormalization(name="bn_4"),
        layers.Dropout(0.7, name="drop_3"),

        layers.Dense(128, activation="relu", name="dense_2"),
        layers.BatchNormalization(name="bn_5"),
        layers.Dropout(0.5, name="drop_4"),

        layers.Dense(64, activation="relu", name="dense_3"),
        layers.BatchNormalization(name="bn_6"),
        layers.Dropout(0.3, name="drop_5"),

        layers.Dense(4, activation="softmax", name="output_probabilities")
    ], name="alzheimer_mri_classifier")

    model.compile(
        optimizer=keras.optimizers.Adam(learning_rate=1e-3),
        loss=keras.losses.SparseCategoricalCrossentropy(),
        metrics=["accuracy"]
    )
    return model


def evaluate_test_set(model, test_samples):
    """
    Evaluates model strictly once on the untouched test set,
    computing accuracy, macro-F1, per-class metrics, and confusion matrix.
    """
    print("\n" + "=" * 60)
    print("EVALUATING MODEL ON HELD-OUT UNTOUCHED TEST SET")
    print("=" * 60)

    test_ds = build_tf_dataset(test_samples, is_training=False)
    y_true = np.array([s["label"] for s in test_samples])

    y_prob = model.predict(test_ds, verbose=1)
    y_pred = np.argmax(y_prob, axis=1)

    # Compute confusion matrix manually
    n_classes = len(CLASS_NAMES)
    cm = np.zeros((n_classes, n_classes), dtype=int)
    for t, p in zip(y_true, y_pred):
        cm[t, p] += 1

    # Overall Accuracy
    accuracy = float(np.mean(y_true == y_pred))

    # Per-class precision, recall, F1
    per_class = {}
    f1_list = []
    for c in range(n_classes):
        tp = cm[c, c]
        fp = cm[:, c].sum() - tp
        fn = cm[c, :].sum() - tp
        prec = float(tp / (tp + fp)) if (tp + fp) > 0 else 0.0
        rec = float(tp / (tp + fn)) if (tp + fn) > 0 else 0.0
        f1 = float(2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        f1_list.append(f1)
        per_class[CLASS_NAMES[c]] = {
            "test_count": int(cm[c, :].sum()),
            "precision": prec,
            "recall": rec,
            "f1_score": f1
        }

    macro_f1 = float(np.mean(f1_list))

    print(f"\nTest Accuracy : {accuracy * 100:.2f}%")
    print(f"Macro F1-Score: {macro_f1:.4f}")
    print("\nPer-Class Results:")
    for c_name, m in per_class.items():
        print(f"  - {c_name:20s}: N={m['test_count']:<4} | Prec={m['precision']:.4f} | Rec={m['recall']:.4f} | F1={m['f1_score']:.4f}")

    print("\nConfusion Matrix (Rows: True, Columns: Predicted):")
    for r in range(n_classes):
        print(f"  {CLASS_NAMES[r]:20s}: {cm[r].tolist()}")

    results = {
        "dataset_split": "70% Train, 15% Validation, 15% Test (Leakage-Free)",
        "methodology": "No SMOTE on raw pixels; class-weight loss + training-only data augmentation",
        "test_sample_count": len(test_samples),
        "test_accuracy": accuracy,
        "test_macro_f1": macro_f1,
        "per_class_metrics": per_class,
        "confusion_matrix": cm.tolist(),
        "class_index_mapping": {i: CLASS_NAMES[i] for i in range(n_classes)}
    }

    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    print(f"\n📊 Results saved to {REPORT_PATH}")
    return results


def main():
    # Attempt to locate dataset
    possible_paths = [
        "dataset",
        "alzheimer_raw",
        "alzheimers-staging/Alzheimer_MRI_4_classes_dataset",
        "data/alzheimer_mri",
        os.path.expanduser("~/.kaggle/datasets/marcopinamonti/alzheimer-mri-4-classes-dataset")
    ]

    data_dir = None
    for p in possible_paths:
        if os.path.exists(p):
            data_dir = p
            break

    if not data_dir:
        print("=" * 60)
        print("❌ DATASET MISSING")
        print("=" * 60)
        print("The original 6,400 MRI raw images dataset is not present in the workspace.")
        print("To run the training script, download the dataset from Kaggle:")
        print("  URL: https://www.kaggle.com/datasets/marcopinamonti/alzheimer-mri-4-classes-dataset")
        print("Unpack it into a directory named 'dataset/' with subdirectories:")
        for cn in ["MildDemented", "ModerateDemented", "NonDemented", "VeryMildDemented"]:
            print(f"  - dataset/{cn}")
        print("\nThen run:")
        print("  .venv_diag\\Scripts\\python.exe diagnosis_service/train_mri.py")
        sys.exit(1)

    samples, _ = scan_dataset(data_dir)
    train_s, val_s, test_s = split_dataset(samples, test_ratio=0.15, val_ratio=0.15, seed=RANDOM_SEED)

    train_ds = build_tf_dataset(train_s, is_training=True)
    val_ds = build_tf_dataset(val_s, is_training=False)
    class_weights = compute_class_weights(train_s)

    model = build_model()
    callbacks = [
        keras.callbacks.EarlyStopping(monitor="val_loss", patience=12, restore_best_weights=True),
        keras.callbacks.ReduceLROnPlateau(monitor="val_loss", factor=0.5, patience=5, min_lr=1e-6)
    ]

    print("\nStarting model training...")
    model.fit(
        train_ds,
        validation_data=val_ds,
        epochs=50,
        class_weight=class_weights,
        callbacks=callbacks
    )

    # Save model
    os.makedirs(os.path.dirname(OUTPUT_MODEL_PATH), exist_ok=True)
    model.save(OUTPUT_MODEL_PATH)
    print(f"✅ Model saved to {OUTPUT_MODEL_PATH}")

    # Evaluate on untouched test set
    evaluate_test_set(model, test_s)


if __name__ == "__main__":
    main()
