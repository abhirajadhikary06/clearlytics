from __future__ import annotations

import re
from typing import Dict, List

import numpy as np
import plotly.graph_objects as go
import polars as pl

FONT_STACK = "Arial, Helvetica, sans-serif"
PALETTE = ["#2563eb", "#60a5fa", "#93c5fd", "#1e40af", "#64748b", "#94a3b8", "#7c3aed", "#0891b2"]

MAX_HISTOGRAMS = 3
CORR_SAMPLE = 50_000
HISTOGRAM_SAMPLE = 25_000
MAX_BOX_COLUMNS = 5
PIE_MAX_UNIQUE = 8
BAR_MAX_UNIQUE = 30
SCATTER_SAMPLE = 5_000
SCATTER3D_SAMPLE = 2_000
SCATTER3D_MAX_ROWS = 200_000


def _layout(title: str, scene: dict | None = None) -> dict:
    layout = dict(
        title=title,
        hoverlabel=dict(
            bgcolor="#FFFFFF",
            bordercolor="#d8dee4",
            font_size=12,
            font_family=FONT_STACK,
            font_color="#1f2328",
        ),
        font_family=FONT_STACK,
        paper_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=40, r=20, b=40, t=40),
    )
    if scene is not None:
        layout["scene"] = scene
    else:
        layout["plot_bgcolor"] = "rgba(0,0,0,0)"
        layout["xaxis"] = dict(gridcolor="#e5e7eb", zeroline=False)
        layout["yaxis"] = dict(gridcolor="#e5e7eb", zeroline=False)
    return layout


def _slug(*parts: str) -> str:
    text = "_".join(p for p in parts if p)
    slug = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_").lower()
    return slug or "chart"


class _Profile:
    """Structural facts about the dataset that drive chart selection."""

    def __init__(self, df: pl.DataFrame):
        self.df = df
        self.rows = df.height
        self.numeric_cols: List[str] = []
        self.temporal_cols: List[str] = []
        self.string_cols: List[str] = []
        self.cardinality: Dict[str, int] = {}
        self._corr_cache: Dict[tuple, np.ndarray | None] = {}

        for name, dtype in df.schema.items():
            if dtype.is_numeric():
                self.numeric_cols.append(name)
            elif dtype in (pl.Date, pl.Datetime):
                self.temporal_cols.append(name)
            elif dtype == pl.String or dtype in (pl.Categorical, pl.Enum):
                self.string_cols.append(name)

        for col in self.string_cols:
            self.cardinality[col] = df.get_column(col).n_unique()

    def low_card_categoricals(self, limit: int) -> List[str]:
        return [
            c for c in self.string_cols
            if 1 < self.cardinality.get(c, 0) <= limit
        ]

    def corr_matrix(self, cols: List[str]) -> np.ndarray | None:
        """Cached pairwise correlation matrix for the given columns."""
        key = tuple(cols)
        if key not in self._corr_cache:
            self._corr_cache[key] = _corr_matrix(self.df, cols)
        return self._corr_cache[key]


def _corr_matrix(df: pl.DataFrame, cols: List[str]) -> np.ndarray | None:
    """Vectorized Pearson correlation; large frames use a deterministic sample."""
    sub = df.select(cols).drop_nulls()
    if sub.height < 3:
        return None
    if sub.height > CORR_SAMPLE:
        sub = sub.sample(n=CORR_SAMPLE, seed=7)
    try:
        corr = np.corrcoef(sub.to_numpy().T)
    except ValueError:
        return None
    return np.nan_to_num(corr, nan=0.0)


def _best_pair(corr: np.ndarray, cols: List[str]):
    """Highest |correlation| pair (excluding self-pairs)."""
    best = None
    for i in range(len(cols)):
        for j in range(i + 1, len(cols)):
            strength = abs(corr[i, j])
            if best is None or strength > best[0]:
                best = (strength, cols[i], cols[j], corr[i, j])
    return best


def _sample_numpy(arr: np.ndarray, cap: int, seed: int = 0) -> np.ndarray:
    if len(arr) <= cap:
        return arr
    rng = np.random.default_rng(seed)
    return arr[rng.choice(len(arr), cap, replace=False)]


# --- Individual chart builders (each returns (key, title, figure) or None) ---

def _chart_histograms(p: _Profile):
    out = []
    for col in p.numeric_cols[:MAX_HISTOGRAMS]:
        values = p.df.get_column(col).drop_nulls()
        if values.is_empty():
            continue
        values_np = values.to_numpy()
        title_suffix = ""
        if len(values_np) > HISTOGRAM_SAMPLE:
            # Cap serialization cost: deterministic sample, bins are approximate
            values_np = _sample_numpy(values_np, HISTOGRAM_SAMPLE)
            title_suffix = f" (approximate bins, {HISTOGRAM_SAMPLE // 1000}k sample)"
        fig = go.Figure()
        fig.add_trace(go.Histogram(
            x=values_np,
            marker=dict(color=PALETTE[0], line=dict(color="#FFFFFF", width=0.5)),
            opacity=0.9,
            name=col,
        ))
        fig.update_layout(**_layout(f"Distribution of {col}{title_suffix}"))
        fig.update_xaxes(title_text=col)
        fig.update_yaxes(title_text="count")
        out.append((_slug("hist", col), f"Distribution of {col}{title_suffix}", fig))
    return out


def _chart_box(p: _Profile):
    cols = p.numeric_cols[:MAX_BOX_COLUMNS]
    if not cols:
        return None
    fig = go.Figure()
    for i, col in enumerate(cols):
        col_values = p.df.get_column(col).drop_nulls().to_numpy()
        col_values = _sample_numpy(col_values, 10_000, seed=i)
        fig.add_trace(go.Box(
            y=col_values,
            name=col,
            marker=dict(color=PALETTE[i % len(PALETTE)]),
            boxmean=True,
        ))
    fig.update_layout(**_layout("Box plot of numeric columns"))
    return [(_slug("box", "numeric"), "Box plot of numeric columns", fig)]


def _chart_correlation_heatmap(p: _Profile):
    cols = p.numeric_cols
    if len(cols) < 2:
        return None
    corr = p.corr_matrix(cols)
    if corr is None:
        return None
    fig = go.Figure()
    fig.add_trace(go.Heatmap(
        z=corr.tolist(),
        x=cols,
        y=cols,
        colorscale="Blues",
        zmin=-1, zmax=1,
        colorbar=dict(title="corr"),
        text=[[f"{corr[i, j]:.2f}" for j in range(len(cols))] for i in range(len(cols))],
        texttemplate="%{text}",
    ))
    fig.update_layout(**_layout("Correlation heatmap (50k sample)" if p.rows > CORR_SAMPLE else "Correlation heatmap"))
    return [(_slug("corr", "heatmap"), "Correlation heatmap", fig)]

def _chart_scatter_pair(p: _Profile):
    cols = p.numeric_cols
    if len(cols) < 2:
        return None
    corr = p.corr_matrix(cols)
    if corr is None:
        return None
    best = _best_pair(corr, cols)
    if best is None:
        return None
    _, x_col, y_col, r = best
    xs = p.df.get_column(x_col).drop_nulls()
    ys = p.df.get_column(y_col).drop_nulls()
    sub = p.df.select([x_col, y_col]).drop_nulls()
    xs = _sample_numpy(sub.get_column(x_col).to_numpy(), SCATTER_SAMPLE)
    ys = _sample_numpy(sub.get_column(y_col).to_numpy(), SCATTER_SAMPLE)
    fig = go.Figure()
    fig.add_trace(go.Scattergl(
        x=xs.tolist(), y=ys.tolist(),
        mode="markers",
        marker=dict(size=5, color=PALETTE[1], opacity=0.65),
        name=f"{y_col} vs {x_col}",
        hovertemplate=f"<b>{x_col}:</b> %{{x}}<br><b>{y_col}:</b> %{{y}}<extra></extra>",
    ))
    fig.update_layout(**_layout(f"Scatter: {y_col} vs {x_col} (r = {r:+.2f})"))
    fig.update_xaxes(title_text=x_col)
    fig.update_yaxes(title_text=y_col)
    return [(_slug("scatter", x_col, y_col), f"Scatter: {y_col} vs {x_col}", fig)]


def _chart_line_temporal(p: _Profile):
    if not p.temporal_cols or not p.numeric_cols:
        return None
    t_col = p.temporal_cols[0]
    y_col = p.numeric_cols[0]
    sub = p.df.sort(t_col)
    xs = sub.get_column(t_col).to_list()
    ys = sub.get_column(y_col).to_list()
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=xs, y=ys,
        mode="lines",
        line=dict(color=PALETTE[0], width=2),
        name=y_col,
        hovertemplate=f"<b>{t_col}:</b> %{{x}}<br><b>{y_col}:</b> %{{y}}<extra></extra>",
    ))
    fig.update_layout(**_layout(f"Trend of {y_col} over {t_col}"))
    fig.update_xaxes(title_text=t_col)
    fig.update_yaxes(title_text=y_col)
    return [(_slug("line", t_col, y_col), f"Trend of {y_col} over {t_col}", fig)]


def _chart_categorical_bar(p: _Profile):
    cats = p.low_card_categoricals(BAR_MAX_UNIQUE)
    if not cats or not p.numeric_cols:
        return None
    cat = cats[0]
    num = p.numeric_cols[0]
    agg = (
        p.df.group_by(cat)
        .agg(pl.col(num).mean().alias("avg"))
        .sort("avg", descending=True)
        .head(15)
    )
    labels = agg.get_column(cat).cast(pl.String).to_list()
    values = agg.get_column("avg").to_list()
    fig = go.Figure()
    fig.add_trace(go.Bar(
        x=labels, y=values,
        marker=dict(color=PALETTE[0]),
        name=f"avg {num}",
        hovertemplate=f"<b>{cat}:</b> %{{x}}<br><b>avg {num}:</b> %{{y:.2f}}<extra></extra>",
    ))
    fig.update_layout(**_layout(f"Average {num} by {cat}"))
    fig.update_xaxes(title_text=cat)
    fig.update_yaxes(title_text=f"avg {num}")
    return [(_slug("bar", cat, num), f"Average {num} by {cat}", fig)]


def _chart_categorical_pie(p: _Profile):
    cats = p.low_card_categoricals(PIE_MAX_UNIQUE)
    if not cats:
        return None
    cat = cats[0]
    comp = p.df.get_column(cat).value_counts(sort=True).head(PIE_MAX_UNIQUE)
    cat_name = comp.columns[0]
    labels = comp.get_column(cat_name).cast(pl.String).to_list()
    values = comp.get_column("count").to_list()
    fig = go.Figure()
    fig.add_trace(go.Pie(
        labels=labels, values=values,
        hole=0.55,
        marker=dict(colors=PALETTE[: len(labels)], line=dict(color="#FFFFFF", width=1)),
        textinfo="percent",
    ))
    fig.update_layout(**_layout(f"Composition of {cat}"))
    return [(_slug("donut", cat), f"Composition of {cat}", fig)]


def _chart_scatter3d(p: _Profile):
    cols = p.numeric_cols[:3]
    if len(cols) < 3 or p.rows > SCATTER3D_MAX_ROWS or p.rows < 10:
        return None
    sub = p.df.select(cols).drop_nulls()
    if sub.height < 10:
        return None
    if sub.height > SCATTER3D_SAMPLE:
        sub = sub.sample(n=SCATTER3D_SAMPLE, seed=42)
    xs = sub.get_column(cols[0]).to_list()
    ys = sub.get_column(cols[1]).to_list()
    zs = sub.get_column(cols[2]).to_list()
    fig = go.Figure()
    fig.add_trace(go.Scatter3d(
        x=xs, y=ys, z=zs,
        mode="markers",
        marker=dict(size=4, color=zs, colorscale="Blues", showscale=False,
                    line=dict(color="#FFFFFF", width=0.5)),
        name="points",
        hovertemplate=(
            f"<b>{cols[0]}:</b> %{{x}}<br><b>{cols[1]}:</b> %{{y}}<br>"
            f"<b>{cols[2]}:</b> %{{z}}<extra></extra>"
        ),
    ))
    fig.update_layout(**_layout(
        f"3D scatter: {cols[0]}, {cols[1]}, {cols[2]}",
        dict(
            xaxis_title=cols[0],
            yaxis_title=cols[1],
            zaxis_title=cols[2],
            bgcolor="rgba(0,0,0,0)",
            dragmode="orbit",
        ),
    ))
    return [(_slug("scatter3d", *cols), "3D scatter", fig)]


_BUILDERS = [
    _chart_correlation_heatmap,
    _chart_scatter_pair,
    _chart_histograms,
    _chart_box,
    _chart_line_temporal,
    _chart_categorical_bar,
    _chart_categorical_pie,
    _chart_scatter3d,
]

MAX_CHARTS = 9


def create_charts(df: pl.DataFrame, output_dir: str = None) -> List[Dict[str, str]]:
    """
    Adaptive chart engine.

    Profiles the dataset (numeric / temporal / low-cardinality string columns,
    row count, pairwise correlations) and picks chart types that fit:
      - correlation heatmap + scatter of the strongest numeric pair
      - histograms and box plots for numeric distributions
      - a time-series line when a date/datetime column exists
      - a mean bar chart and a donut when a low-cardinality category exists
      - a 3D scatter only when 3+ numeric columns and a reasonable row count
    Returns a list of {key, title, json} dicts (empty list if nothing fits).
    """
    profile = _Profile(df)

    charts: List[Dict[str, str]] = []
    seen_keys = set()

    for builder in _BUILDERS:
        built = builder(profile)
        if not built:
            continue
        for key, title, fig in built:
            if key in seen_keys or len(charts) >= MAX_CHARTS:
                continue
            seen_keys.add(key)
            charts.append({"key": key, "title": title, "json": fig.to_json()})

    return charts
