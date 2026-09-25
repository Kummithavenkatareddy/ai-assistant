"""
Result Logging and Evaluation Summary Module.

Maintains CSV records of wake-word tests in tools/wakeword_testing/results/wakeword_results.csv
and generates statistical evaluation summaries without altering production data.
"""

import csv
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional

import numpy as np

from config import RESULTS_CSV_PATH, DEFAULT_THRESHOLD, ensure_directories

CSV_COLUMNS = [
    "timestamp",
    "label",
    "audio_file",
    "duration_sec",
    "max_score",
    "mean_score",
    "threshold",
    "threshold_crossings",
    "detected",
]


def init_csv():
    """Ensure results directory exists and CSV header is written if new."""
    ensure_directories()
    if not RESULTS_CSV_PATH.exists():
        with open(RESULTS_CSV_PATH, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
            writer.writeheader()


def log_result(
    label: str,
    audio_file: str,
    duration_sec: float,
    max_score: float,
    mean_score: float,
    threshold: float,
    threshold_crossings: int,
) -> Dict[str, Any]:
    """Append a test evaluation record to the results CSV."""
    init_csv()

    record = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "label": label.strip(),
        "audio_file": audio_file,
        "duration_sec": f"{duration_sec:.2f}",
        "max_score": f"{max_score:.4f}",
        "mean_score": f"{mean_score:.4f}",
        "threshold": f"{threshold:.2f}",
        "threshold_crossings": threshold_crossings,
        "detected": "YES" if max_score >= threshold else "NO",
    }

    with open(RESULTS_CSV_PATH, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writerow(record)

    return record


def read_results() -> List[Dict[str, Any]]:
    """Read all entries from the results CSV."""
    if not RESULTS_CSV_PATH.exists():
        return []

    results = []
    with open(RESULTS_CSV_PATH, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            results.append(row)
    return results


def print_summary(threshold_override: Optional[float] = None) -> None:
    """
    Summarize existing evaluation results from the CSV file.
    Does NOT claim 'accuracy' unless dataset and labeling justify that terminology.
    """
    results = read_results()
    print("\n" + "=" * 60)
    print("Wake-word evaluation summary")
    print("=" * 60)

    if not results:
        print("  No evaluation results recorded yet in:")
        print(f"  {RESULTS_CSV_PATH}")
        print("  Run evaluations using: python run_test.py --evaluate")
        print("=" * 60 + "\n")
        return

    pos_max_scores: List[float] = []
    neg_max_scores: List[float] = []
    other_max_scores: List[float] = []

    pos_count = 0
    neg_count = 0

    effective_threshold = threshold_override if threshold_override is not None else DEFAULT_THRESHOLD

    pos_detections = 0
    neg_detections = 0

    for row in results:
        lbl = row.get("label", "").strip().lower()
        try:
            m_score = float(row.get("max_score", 0.0))
        except ValueError:
            continue

        # Check if positive or negative label
        is_pos = "pos" in lbl or "hey_sam" in lbl or "hey sam" in lbl or lbl in ["target", "true"]
        is_neg = "neg" in lbl or any(k in lbl for k in [
            "hey son", "hey same", "hey samba", "hey assistant",
            "conversation", "silence", "noise", "background noise"
        ])

        if is_pos:
            pos_count += 1
            pos_max_scores.append(m_score)
            if m_score >= effective_threshold:
                pos_detections += 1
        elif is_neg:
            neg_count += 1
            neg_max_scores.append(m_score)
            if m_score >= effective_threshold:
                neg_detections += 1
        else:
            # If not explicitly labeled as pos or neg, classify by label
            other_max_scores.append(m_score)

    print(f"Results File:      {RESULTS_CSV_PATH}")
    print(f"Total Evaluated:   {len(results)}")
    print(f"Positive samples:  {pos_count}")
    print(f"Negative samples:  {neg_count}")
    if other_max_scores:
        print(f"Unclassified:      {len(other_max_scores)}")
    print("-" * 60)

    if pos_max_scores:
        arr_pos = np.array(pos_max_scores)
        print("Positive max-score:")
        print(f"  min:  {arr_pos.min():.4f}")
        print(f"  mean: {arr_pos.mean():.4f}")
        print(f"  max:  {arr_pos.max():.4f}")
    else:
        print("Positive max-score: [No positive samples recorded]")

    print()

    if neg_max_scores:
        arr_neg = np.array(neg_max_scores)
        print("Negative max-score:")
        print(f"  min:  {arr_neg.min():.4f}")
        print(f"  mean: {arr_neg.mean():.4f}")
        print(f"  max:  {arr_neg.max():.4f}")
    else:
        print("Negative max-score: [No negative samples recorded]")

    print("-" * 60)
    print(f"Evaluation Threshold: {effective_threshold:.2f}")
    print(f"Positive detections:  {pos_detections} / {pos_count} ({(pos_detections/pos_count*100):.1f}%)" if pos_count > 0 else f"Positive detections:  0 / 0")
    print(f"False detections:     {neg_detections} / {neg_count} ({(neg_detections/neg_count*100):.1f}%)" if neg_count > 0 else f"False detections:     0 / 0")
    print("-" * 60)
    print("IMPORTANT NOTE:")
    print("  Do not call this 'accuracy' unless the dataset and labeling")
    print("  justify that terminology. A reliable threshold requires diverse")
    print("  acoustic conditions, multiple speakers, and negative samples.")
    print("=" * 60 + "\n")
