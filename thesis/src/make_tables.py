"""Generate thesis coverage-precision figure strictly from verified result artifacts."""

from __future__ import annotations

import json
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
THESIS_DIR = SRC_DIR.parent
RESULTS_PATH = THESIS_DIR / "results" / "proposed" / "rgs_fusion.json"
FIGURES_DIR = THESIS_DIR / "figures"


def main() -> Path:
    print("Generating Tables and Figures (Phase 9) from real artifacts...")
    if not RESULTS_PATH.is_file():
        raise FileNotFoundError(
            f"Missing {RESULTS_PATH}. Run thesis/src/run_model.py first."
        )

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    data = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    sel_curve = data.get("selective_coverage", {})
    if not sel_curve:
        raise ValueError(f"No 'selective_coverage' entries found in {RESULTS_PATH}")

    pairs = sorted(
        ((float(cov), float(acc)) for cov, acc in sel_curve.items() if acc is not None),
        key=lambda kv: kv[0],
        reverse=True,
    )
    coverages = [p[0] for p in pairs]
    accuracies = [p[1] for p in pairs]

    FIGURES_DIR.mkdir(parents=True, exist_ok=True)
    out_path = FIGURES_DIR / "coverage_precision.png"

    fig, ax = plt.subplots()
    ax.plot(coverages, accuracies, marker="o", label="RGS-Fusion (OOS test)")
    ax.axhline(0.5, linestyle="--", linewidth=1.0, label="Chance (50%)")
    ax.set_xlabel("Coverage")
    ax.set_ylabel("Directional Accuracy")
    ax.set_title("RGS-Fusion Coverage-Accuracy Curve (Verified OOS)")
    ax.invert_xaxis()
    ax.legend()
    fig.tight_layout()
    fig.savefig(out_path, dpi=150)
    plt.close(fig)
    print(f"Saved real coverage curve to {out_path}")
    return out_path


if __name__ == "__main__":
    main()
