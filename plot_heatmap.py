from pathlib import Path
import matplotlib.pyplot as plt
import pandas as pd

DATA_PATH = Path("outputs/readings_anomaly_classified.csv")
OUT_PLOT = Path("outputs/plots/heatmap_600_meters_9m.png")


def main() -> None:
    if not DATA_PATH.exists():
        raise FileNotFoundError(f"Missing {DATA_PATH}.")

    df = pd.read_csv(DATA_PATH)
    df["ts_hour"] = pd.to_datetime(df["ts_hour"], errors="coerce")
    df = df.dropna(subset=["ts_hour", "meter_id", "value_kwh"])

    df["week"] = df["ts_hour"].dt.to_period("W").dt.start_time

    weekly_pivot = df.pivot_table(
        index="meter_id",
        columns="week",
        values="value_kwh",
        aggfunc="mean",
    )

    meter_order = weekly_pivot.mean(axis=1).sort_values(ascending=False).index
    weekly_pivot = weekly_pivot.loc[meter_order]

    OUT_PLOT.parent.mkdir(parents=True, exist_ok=True)

    fig, ax = plt.subplots(figsize=(13, 8))
    im = ax.imshow(weekly_pivot.values, aspect="auto", cmap="viridis")

    ax.set_title(
        f"9-Month Weekly Mean Consumption Across {len(weekly_pivot)} Meters "
        f"({weekly_pivot.shape[1]} Weeks)"
    )
    ax.set_xlabel("Week Start Date")
    ax.set_ylabel("Meters (sorted by average kWh, top = highest)")

    n_weeks = len(weekly_pivot.columns)
    step = max(1, n_weeks // 8)
    tick_idx = list(range(0, n_weeks, step))
    ax.set_xticks(tick_idx)
    ax.set_xticklabels(
        [weekly_pivot.columns[i].strftime("%Y-%m-%d") for i in tick_idx],
        rotation=25,
        ha="right",
    )
    ax.set_yticks([])

    cbar = fig.colorbar(im, ax=ax, label="Weekly Mean Consumption (kWh)")
    cbar.ax.tick_params(labelsize=9)

    plt.tight_layout()
    plt.savefig(OUT_PLOT, dpi=200)
    print(f"Saved heatmap -> {OUT_PLOT} (shape: {weekly_pivot.shape})")
    plt.show()


if __name__ == "__main__":
    main()