"""Score visualisations for the exported reports (PNG via matplotlib)."""
from __future__ import annotations

import io

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

INK, MUTED, RULE, ACCENT = "#14233b", "#6b7686", "#d9dde3", "#1f5f6b"
BAND_COLOURS = [(85, "#1f6b54"), (70, "#1f5f6b"), (50, "#a8741a"), (0, "#9b3a32")]


def colour_for(score) -> str:
    if score is None:
        return "#b8bec8"
    return next(c for cut, c in BAND_COLOURS if score >= cut)


def _png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return buf.getvalue()


def _style(ax):
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(RULE)
    ax.tick_params(colors=MUTED, length=0, labelsize=8)


def section_scores_png(score_rows: list) -> bytes:
    rows = score_rows[::-1]
    fig, ax = plt.subplots(figsize=(7.2, 0.36 * len(rows) + 0.7))
    for i, r in enumerate(rows):
        if r["applicable"] and r["score"] is not None:
            ax.barh(i, 100, color="#f1f3f5", height=0.56)
            ax.barh(i, r["score"], color=colour_for(r["score"]), height=0.56)
            ax.text(min(r["score"] + 1.5, 93), i, f"{r['score']:g}", va="center", fontsize=8, color=INK)
        else:
            ax.barh(i, 100, color="white", height=0.56, edgecolor=RULE, hatch="////", linewidth=0.5)
            ax.text(2, i, "Not applicable" if not r["applicable"] else "Not scored", va="center",
                    fontsize=7.5, color=MUTED, style="italic")
    ax.set_yticks(range(len(rows)))
    ax.set_yticklabels([r["label"] for r in rows], fontsize=8.5, color=INK)
    ax.set_xlim(0, 100)
    ax.set_xlabel("Section quality score (0–100)", fontsize=8, color=MUTED)
    _style(ax)
    return _png(fig)


def contribution_png(overall: dict) -> bytes:
    rows = [r for r in overall.get("rows", []) if r.get("contribution") is not None][::-1]
    fig, ax = plt.subplots(figsize=(7.2, 0.36 * max(len(rows), 1) + 0.7))
    for i, r in enumerate(rows):
        ax.barh(i, r["normalised_weight"], color="#e6eaee", height=0.56)
        ax.barh(i, r["contribution"], color=ACCENT, height=0.56)
        ax.text(r["normalised_weight"] + 0.4, i, f"{r['contribution']:.1f} of {r['normalised_weight']:.1f}",
                va="center", fontsize=7.5, color=INK)
    ax.set_yticks(range(len(rows)))
    ax.set_yticklabels([r["label"] for r in rows], fontsize=8.5, color=INK)
    ax.set_xlim(0, max([r["normalised_weight"] for r in rows] + [10]) * 1.28)
    ax.set_xlabel("Points contributed to the overall score (dark) of the points available (light)",
                  fontsize=8, color=MUTED)
    _style(ax)
    return _png(fig)


def gauge_png(score, band: str) -> bytes:
    fig, ax = plt.subplots(figsize=(2.6, 2.6), subplot_kw={"aspect": "equal"})
    value = 0 if score is None else score
    ax.pie([value, 100 - value], startangle=90, counterclock=False, colors=[colour_for(score), "#edf0f3"],
           wedgeprops={"width": 0.16, "edgecolor": "white"})
    ax.text(0, 0.08, "–" if score is None else f"{score:g}", ha="center", va="center", fontsize=26,
            color=INK, family="serif")
    ax.text(0, -0.3, "out of 100", ha="center", va="center", fontsize=8, color=MUTED)
    if band:
        ax.text(0, -0.52, band.upper(), ha="center", va="center", fontsize=7.5, color=colour_for(score))
    return _png(fig)
