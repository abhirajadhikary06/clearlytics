from __future__ import annotations

import numpy as np
import plotly.graph_objects as go
import polars as pl
from typing import Dict

FONT_STACK = "Arial, Helvetica, sans-serif"


def _layout(title: str, scene: dict) -> dict:
    return dict(
        title=title,
        scene=scene,
        hoverlabel=dict(
            bgcolor="#FFFFFF",
            bordercolor="#d8dee4",
            font_size=12,
            font_family=FONT_STACK,
            font_color="#1f2328",
        ),
        font_family=FONT_STACK,
        paper_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=0, r=0, b=0, t=40),
    )


def _first_numeric_column(df: pl.DataFrame) -> str | None:
    for name, dtype in df.schema.items():
        if dtype.is_numeric():
            return name
    return None


def _first_categorical_column(df: pl.DataFrame, max_unique: int = 15) -> str | None:
    for name, dtype in df.schema.items():
        if dtype.is_numeric():
            continue
        if df.get_column(name).n_unique() <= max_unique:
            return name
    return None


def create_charts(df: pl.DataFrame, output_dir: str = None) -> Dict[str, str]:
    """
    Build the interactive 3D Plotly charts from a polars DataFrame.
    Returns a dict mapping chart name -> Plotly JSON string.
    """
    charts: Dict[str, str] = {}

    numeric_col = _first_numeric_column(df)
    categorical_col = _first_categorical_column(df)

    # 1. 3D Distribution (histogram stems in 3D space)
    if numeric_col:
        values = df.get_column(numeric_col).drop_nulls().to_numpy()
        counts, bins = np.histogram(values, bins=20)
        bin_centers = ((bins[:-1] + bins[1:]) / 2).tolist()
        counts_list = counts.tolist()

        fig = go.Figure()

        stem_x: list = []
        stem_y: list = []
        stem_z: list = []
        for i in range(len(counts_list)):
            stem_x.extend([bin_centers[i], bin_centers[i], None])
            stem_y.extend([0, counts_list[i], None])
            stem_z.extend([0, 0, None])

        fig.add_trace(go.Scatter3d(
            x=stem_x, y=stem_y, z=stem_z,
            mode="lines",
            line=dict(color="#94a3b8", width=6),
            showlegend=False,
            hoverinfo="skip",
        ))

        fig.add_trace(go.Scatter3d(
            x=bin_centers, y=counts_list, z=[0] * len(counts_list),
            mode="markers",
            marker=dict(size=8, color="#2563eb", symbol="diamond",
                        line=dict(color="#FFFFFF", width=1)),
            name="Frequency",
            hovertemplate="<b>Value Range:</b> %{x}<br><b>Count:</b> %{y}<extra></extra>",
        ))

        fig.update_layout(
            **_layout(
                f"3D Distribution of {numeric_col}",
                dict(
                    xaxis_title=numeric_col,
                    yaxis_title="Frequency",
                    zaxis_title="",
                    zaxis=dict(showticklabels=False, showgrid=False, zeroline=False),
                    bgcolor="rgba(0,0,0,0)",
                    dragmode="orbit",
                ),
            )
        )
        charts["distribution"] = fig.to_json()

    # 2. 3D Trend chart
    if numeric_col:
        plot_df = df
        if df.height > 1000:
            plot_df = df.sample(n=1000, seed=42)

        y_values = plot_df.get_column(numeric_col).to_numpy()
        x_values = list(range(len(y_values)))
        z_values = np.linspace(0, 10, len(y_values)).tolist()

        fig = go.Figure()
        fig.add_trace(go.Scatter3d(
            x=x_values, y=y_values.tolist(), z=z_values,
            mode="lines+markers",
            line=dict(color="#2563eb", width=4),
            marker=dict(size=4, color="#60a5fa", opacity=1,
                        line=dict(color="#FFFFFF", width=1)),
            name="Trend",
            hovertemplate="<b>Index:</b> %{x}<br><b>Value:</b> %{y}<br><b>Sequence:</b> %{z}<extra></extra>",
        ))

        fig.update_layout(
            **_layout(
                f"3D Trend Analysis: {numeric_col}",
                dict(
                    xaxis_title="Observation ID",
                    yaxis_title=numeric_col,
                    zaxis_title="Time Depth",
                    bgcolor="rgba(0,0,0,0)",
                    dragmode="orbit",
                ),
            )
        )
        charts["trend"] = fig.to_json()

    # 3. Categorical averages (3D bars)
    if categorical_col and numeric_col:
        agg = (
            df.group_by(categorical_col)
            .agg(pl.col(numeric_col).mean().alias("avg_value"))
            .sort("avg_value", descending=True)
            .head(10)
        )

        fig = go.Figure()
        colors = ["#2563eb", "#60a5fa", "#93c5fd", "#1e40af"]
        labels = agg.get_column(categorical_col).to_list()
        values = agg.get_column("avg_value").to_list()

        for i, (label, value) in enumerate(zip(labels, values)):
            fig.add_trace(go.Scatter3d(
                x=[label, label],
                y=[0, value],
                z=[i, i],
                mode="lines+markers",
                line=dict(color=colors[i % len(colors)], width=12),
                marker=dict(size=8, symbol="square", line=dict(color="#FFFFFF", width=1)),
                name=str(label),
                hovertemplate=(
                    f"<b>{categorical_col}:</b> {label}<br>"
                    f"<b>Avg {numeric_col}:</b> {value:.2f}<extra></extra>"
                ),
            ))

        fig.update_layout(
            **_layout(
                f"3D Average {numeric_col} by {categorical_col}",
                dict(
                    xaxis_title=categorical_col,
                    yaxis_title=f"Avg {numeric_col}",
                    zaxis_title="Category Index",
                    bgcolor="rgba(0,0,0,0)",
                    dragmode="orbit",
                ),
            )
        )
        charts["categorical"] = fig.to_json()

    # 4. Composition (volumetric pie-equivalent)
    if categorical_col:
        comp = (
            df.get_column(categorical_col)
            .value_counts(sort=True)
            .head(10)
        )
        cat_name = comp.columns[0]
        labels = comp.get_column(cat_name).to_list()
        radius = comp.get_column("count").to_numpy()

        theta = np.linspace(0, 2 * np.pi, len(radius), endpoint=False)

        fig = go.Figure()
        fig.add_trace(go.Scatter3d(
            x=(np.cos(theta) * 10).tolist(),
            y=(np.sin(theta) * 10).tolist(),
            z=radius.tolist(),
            mode="markers+text",
            marker=dict(
                size=(radius / radius.max() * 30).tolist() if len(radius) else [],
                color=radius,
                colorscale=[[0, "#93c5fd"], [1, "#2563eb"]],
                showscale=False,
                line=dict(color="#FFFFFF", width=1),
            ),
            text=labels,
            name="Composition",
            hovertemplate="<b>Category:</b> %{text}<br><b>Count:</b> %{z}<extra></extra>",
        ))

        fig.update_layout(
            **_layout(
                f"3D Composition of {categorical_col}",
                dict(
                    xaxis=dict(showticklabels=False, showgrid=False, zeroline=False, title=""),
                    yaxis=dict(showticklabels=False, showgrid=False, zeroline=False, title=""),
                    zaxis_title="Count",
                    bgcolor="rgba(0,0,0,0)",
                    dragmode="orbit",
                ),
            )
        )
        charts["composition"] = fig.to_json()

    return charts
