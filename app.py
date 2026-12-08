from pathlib import Path
import argparse
import subprocess
import sys
import threading
import time
from typing import Any
import pandas as pd

try:
    from fastapi import FastAPI, Query
    from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
OUT_DIR = BASE_DIR / "outputs"

METERS_PATH = DATA_DIR / "meters.csv"
DEFAULT_PREDICTIONS_PATH = OUT_DIR / "test_anomaly_predictions.csv"
LINKED_INSPECTIONS_PATH = OUT_DIR / "flagged_inspected_anomalies.csv"
DEFAULT_FINAL_REPORT_PATH = OUT_DIR / "meter_anomalies_report.csv"

PIPELINE_STEPS = [
    ("Step 1/9: Raw Readings Ingestion & Aggregation", "part1.py", []),
    ("Step 2/9: Context & Metadata Merge", "part2.py", []),
    ("Step 3/9: Pre-Sanitization Assembly", "part3.py", []),
    ("Step 4/9: Data Sanitization & Range Validation", "sanitize_data.py", []),
    ("Step 5/9: Anomaly Feature Engineering", "part4.py", []),
    ("Step 6/9: Rule-Based Anomaly Classification", "part5.py", []),
    ("Step 7/9: ML Model Training & Evaluation", "ml_model.py", []),
    ("Step 8/9: Post-Prediction Inspection Linkage", "link_inspections.py", []),
    ("Step 9/9: Feeder & Weather Cause Diagnostics", "feeder_weather_causes.py", []),
]

_REFRESH_LOCK = threading.Lock()
_REFRESH_STATE: dict[str, Any] = {
    "status": "idle",  # idle | running | completed | failed
    "message": "Ready",
    "last_started": None,
    "last_finished": None,
}


def run_step(label: str, script_name: str, extra_args: list[str]) -> None:
    script_path = BASE_DIR / script_name
    if not script_path.exists():
        raise FileNotFoundError(f"Pipeline script not found: {script_path}")

    print("\n" + "=" * 72)
    print(f"{label} -> {script_name}")
    print("=" * 72)

    t0 = time.perf_counter()
    cmd = [sys.executable, str(script_path), *extra_args]
    subprocess.run(cmd, cwd=str(BASE_DIR), check=True)
    elapsed = time.perf_counter() - t0
    print(f"Completed {script_name} in {elapsed:.1f}s")


def find_label_col(df: pd.DataFrame) -> str:
    for col in ["predicted_anomaly_reason", "anomaly_reason", "predicted_label", "prediction"]:
        if col in df.columns:
            return col
    raise KeyError(f"No anomaly label column found in {list(df.columns)}")


def match_col_case_insensitive(df: pd.DataFrame, candidates: list[str]) -> str | None:
    lower_map = {c.lower(): c for c in df.columns}
    for cand in candidates:
        if cand.lower() in lower_map:
            return lower_map[cand.lower()]
    return None


def load_meter_metadata(pred_df: pd.DataFrame) -> pd.DataFrame:
    meta_frames = []

    if METERS_PATH.exists():
        meters = pd.read_csv(METERS_PATH)
        if "meter_id" in meters.columns:
            meters["meter_id"] = meters["meter_id"].astype("string").str.strip().str.upper()
            area_col = match_col_case_insensitive(
                meters, ["area", "area_name", "locality", "substation"]
            )
            zone_col = match_col_case_insensitive(meters, ["zone", "zone_id"])
            feeder_col = match_col_case_insensitive(meters, ["feeder_id", "feeder"])

            m_sub = pd.DataFrame({"meter_id": meters["meter_id"]})
            m_sub["area"] = meters[area_col].astype("string").str.strip() if area_col else pd.NA
            m_sub["zone"] = meters[zone_col].astype("string").str.strip() if zone_col else pd.NA
            m_sub["feeder_id"] = meters[feeder_col].astype("string").str.strip() if feeder_col else pd.NA
            meta_frames.append(m_sub.drop_duplicates(subset=["meter_id"]))

    p_sub = pd.DataFrame({"meter_id": pred_df["meter_id"].drop_duplicates()})
    for target, cands in [
        ("area", ["area", "area_name", "locality", "substation"]),
        ("zone", ["zone", "zone_id"]),
        ("feeder_id", ["feeder_id", "feeder"]),
    ]:
        col = match_col_case_insensitive(pred_df, cands)
        if col:
            lookup = (
                pred_df[["meter_id", col]]
                .dropna(subset=[col])
                .drop_duplicates(subset=["meter_id"])
                .set_index("meter_id")[col]
            )
            p_sub[target] = p_sub["meter_id"].map(lookup)
        else:
            p_sub[target] = pd.NA

    if meta_frames:
        base_meta = meta_frames[0].merge(p_sub, on="meter_id", how="outer", suffixes=("", "_pred"))
        for col in ["area", "zone", "feeder_id"]:
            base_meta[col] = base_meta[col].fillna(base_meta[f"{col}_pred"]).fillna("Unknown")
        return base_meta[["meter_id", "area", "zone", "feeder_id"]].drop_duplicates(subset=["meter_id"])

    for col in ["area", "zone", "feeder_id"]:
        p_sub[col] = p_sub[col].fillna("Unknown")
    return p_sub[["meter_id", "area", "zone", "feeder_id"]].drop_duplicates(subset=["meter_id"])


def build_final_meter_report(
    predictions_path: Path = DEFAULT_PREDICTIONS_PATH,
    linked_inspections_path: Path = LINKED_INSPECTIONS_PATH,
    output_path: Path = DEFAULT_FINAL_REPORT_PATH,
    only_anomalous: bool = False,
) -> pd.DataFrame:
    if not predictions_path.exists():
        raise FileNotFoundError(f"Predictions file not found: {predictions_path}")

    pred = pd.read_csv(predictions_path)
    pred["meter_id"] = pred["meter_id"].astype("string").str.strip().str.upper()

    label_col = find_label_col(pred)
    pred[label_col] = pred[label_col].astype("string").str.strip()

    if "ts_hour" in pred.columns:
        ts_ist = pd.to_datetime(
            pred["ts_hour"], format="mixed", utc=True, errors="coerce"
        ).dt.tz_convert("Asia/Kolkata")
        pred["ts_ist_str"] = ts_ist.dt.strftime("%Y-%m-%d %H:%M:%S%z")
    else:
        pred["ts_ist_str"] = pd.NA

    meter_meta = load_meter_metadata(pred)

    is_anom = pred[label_col].notna() & (pred[label_col].str.lower() != "normal")
    anom_df = pred[is_anom].copy()

    if not anom_df.empty:
        summary_rows = []
        has_conf = "prediction_confidence" in anom_df.columns

        for meter_id, grp in anom_df.groupby("meter_id", sort=False):
            counts = grp[label_col].value_counts()
            anomaly_types = ", ".join(sorted(counts.index.tolist()))
            anomaly_breakdown = " | ".join(f"{reason}: {cnt}" for reason, cnt in counts.items())
            primary_reason = str(counts.index[0])

            valid_ts = grp["ts_ist_str"].dropna().sort_values()
            first_ts = valid_ts.iloc[0] if not valid_ts.empty else pd.NA
            last_ts = valid_ts.iloc[-1] if not valid_ts.empty else pd.NA
            avg_conf = round(float(grp["prediction_confidence"].mean()), 4) if has_conf else pd.NA

            summary_rows.append(
                {
                    "meter_id": meter_id,
                    "total_anomalies": int(len(grp)),
                    "primary_anomaly_reason": primary_reason,
                    "anomaly_types": anomaly_types,
                    "anomaly_breakdown": anomaly_breakdown,
                    "avg_prediction_confidence": avg_conf,
                    "first_anomaly_ts": first_ts,
                    "last_anomaly_ts": last_ts,
                }
            )
        anom_summary = pd.DataFrame(summary_rows)
    else:
        anom_summary = pd.DataFrame(
            columns=[
                "meter_id",
                "total_anomalies",
                "primary_anomaly_reason",
                "anomaly_types",
                "anomaly_breakdown",
                "avg_prediction_confidence",
                "first_anomaly_ts",
                "last_anomaly_ts",
            ]
        )

    report = meter_meta.merge(anom_summary, on="meter_id", how="left")
    report["total_anomalies"] = report["total_anomalies"].fillna(0).astype(int)
    report["primary_anomaly_reason"] = report["primary_anomaly_reason"].fillna("normal")
    report["anomaly_types"] = report["anomaly_types"].fillna("none")
    report["anomaly_breakdown"] = report["anomaly_breakdown"].fillna("none")

    if linked_inspections_path.exists():
        linked = pd.read_csv(linked_inspections_path)
        if not linked.empty and "meter_id" in linked.columns:
            linked["meter_id"] = linked["meter_id"].astype("string").str.strip().str.upper()
            insp_rows = []
            for meter_id, grp in linked.groupby("meter_id", sort=False):
                insp_ids = (
                    ", ".join(sorted(grp["inspection_id"].dropna().astype(str).unique()))
                    if "inspection_id" in grp.columns
                    else pd.NA
                )
                outcomes = (
                    ", ".join(sorted(grp["outcome"].dropna().astype(str).unique()))
                    if "outcome" in grp.columns
                    else pd.NA
                )
                insp_rows.append(
                    {
                        "meter_id": meter_id,
                        "linked_inspection_events": int(len(grp)),
                        "inspection_ids": insp_ids,
                        "inspection_outcomes": outcomes,
                    }
                )
            insp_summary = pd.DataFrame(insp_rows)
            report = report.merge(insp_summary, on="meter_id", how="left")

    if "linked_inspection_events" not in report.columns:
        report["linked_inspection_events"] = 0
        report["inspection_ids"] = pd.NA
        report["inspection_outcomes"] = pd.NA
    else:
        report["linked_inspection_events"] = report["linked_inspection_events"].fillna(0).astype(int)

    if only_anomalous:
        report = report[report["total_anomalies"] > 0].copy()

    report = report.sort_values(
        by=["total_anomalies", "meter_id"],
        ascending=[False, True],
    ).reset_index(drop=True)

    ordered_cols = [
        "meter_id",
        "area",
        "zone",
        "feeder_id",
        "total_anomalies",
        "primary_anomaly_reason",
        "anomaly_types",
        "anomaly_breakdown",
        "avg_prediction_confidence",
        "first_anomaly_ts",
        "last_anomaly_ts",
        "linked_inspection_events",
        "inspection_ids",
        "inspection_outcomes",
    ]
    report = report[[c for c in ordered_cols if c in report.columns]]

    output_path.parent.mkdir(parents=True, exist_ok=True)
    report.to_csv(output_path, index=False)
    return report


def run_pipeline(
    from_step: str | None = None,
    predictions_path: Path = DEFAULT_PREDICTIONS_PATH,
    output_path: Path = DEFAULT_FINAL_REPORT_PATH,
    only_anomalous: bool = False,
) -> pd.DataFrame:
    pipeline_start = time.perf_counter()
    steps_to_run = PIPELINE_STEPS

    if from_step:
        script_names = [s[1] for s in PIPELINE_STEPS]
        if from_step not in script_names:
            raise ValueError(
                f"Unknown --from-step '{from_step}'. Valid options: {script_names}"
            )
        start_idx = script_names.index(from_step)
        steps_to_run = PIPELINE_STEPS[start_idx:]

    for label, script_name, extra_args in steps_to_run:
        step_args = list(extra_args)
        if script_name == "link_inspections.py" and predictions_path != DEFAULT_PREDICTIONS_PATH:
            step_args.extend(["--predictions", str(predictions_path)])
        run_step(label, script_name, step_args)

    print("\n" + "=" * 72)
    print("Final Step: Generating Per-Meter Anomaly CSV Report")
    print("=" * 72)
    report = build_final_meter_report(
        predictions_path=predictions_path,
        linked_inspections_path=LINKED_INSPECTIONS_PATH,
        output_path=output_path,
        only_anomalous=only_anomalous,
    )

    total_elapsed = time.perf_counter() - pipeline_start
    anomalous_meters = int((report["total_anomalies"] > 0).sum())
    print(f"Saved final report -> {output_path}")
    print(f"Total meters in report: {len(report)} | Meters with anomalies: {anomalous_meters}")
    print(f"Full pipeline finished in {total_elapsed:.1f}s")
    return report


def _background_refresh(from_step: str | None) -> None:
    with _REFRESH_LOCK:
        if _REFRESH_STATE["status"] == "running":
            return
        _REFRESH_STATE["status"] = "running"
        _REFRESH_STATE["message"] = f"Running pipeline (from_step={from_step or 'start'})..."
        _REFRESH_STATE["last_started"] = time.strftime("%Y-%m-%d %H:%M:%S")

    try:
        report = run_pipeline(from_step=from_step)
        with _REFRESH_LOCK:
            _REFRESH_STATE["status"] = "completed"
            _REFRESH_STATE["message"] = f"Completed ({len(report)} meters in report)."
            _REFRESH_STATE["last_finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    except Exception as exc:
        with _REFRESH_LOCK:
            _REFRESH_STATE["status"] = "failed"
            _REFRESH_STATE["message"] = str(exc)
            _REFRESH_STATE["last_finished"] = time.strftime("%Y-%m-%d %H:%M:%S")


def _filter_report(
    df: pd.DataFrame,
    zone: str | None = None,
    area: str | None = None,
    anomaly_type: str | None = None,
    only_anomalous: bool = True,
    proper_only: bool = True,
    min_confidence: float = 0.50,
    min_anomalies: int = 3,
    exclude_false_positive: bool = True,
) -> pd.DataFrame:
    out = df.copy()

    if only_anomalous and "total_anomalies" in out.columns:
        out = out[out["total_anomalies"] > 0]

    if proper_only:
        if "total_anomalies" in out.columns and min_anomalies > 1:
            out = out[out["total_anomalies"] >= min_anomalies]

        if "avg_prediction_confidence" in out.columns:
            conf = pd.to_numeric(out["avg_prediction_confidence"], errors="coerce")
            out = out[conf.isna() | (conf >= min_confidence)]

        if exclude_false_positive and "inspection_outcomes" in out.columns:
            outcomes = out["inspection_outcomes"].fillna("").astype(str).str.strip().str.lower()
            out = out[outcomes != "false_positive"]

    if zone and zone != "ALL" and "zone" in out.columns:
        out = out[out["zone"].astype(str).str.lower() == zone.strip().lower()]

    if area and area != "ALL" and "area" in out.columns:
        out = out[out["area"].astype(str).str.lower() == area.strip().lower()]

    if anomaly_type and anomaly_type != "ALL":
        needle = anomaly_type.strip().lower()
        cols_to_check = [c for c in ["primary_anomaly_reason", "anomaly_types"] if c in out.columns]
        if cols_to_check:
            mask = pd.Series(False, index=out.index)
            for c in cols_to_check:
                mask = mask | out[c].astype(str).str.lower().str.contains(needle, regex=False)
            out = out[mask]

    return out.reset_index(drop=True)


if HAS_FASTAPI:
    app = FastAPI(title="Meter Anomaly Detection")

    @app.get("/services/anomaly", response_class=HTMLResponse)
    def anomaly_service_page(
        zone: str = Query(default="ALL"),
        area: str = Query(default="ALL"),
        anomaly_type: str = Query(default="ALL"),
        only_anomalous: bool = Query(default=True),
        proper_only: bool = Query(default=True),
        min_confidence: float = Query(default=0.50),
        min_anomalies: int = Query(default=3),
        exclude_false_positive: bool = Query(default=True),
    ) -> str:
        if not DEFAULT_FINAL_REPORT_PATH.exists():
            return f"""
            <!doctype html>
            <html>
              <head><meta charset="utf-8" /><title>Meter Anomaly Service</title></head>
              <body style="font-family: system-ui, sans-serif; margin: 2rem;">
                <h2>Report Not Generated Yet</h2>
                <p>Expected report at <code>{DEFAULT_FINAL_REPORT_PATH}</code>.</p>
                <p>Run <code>python app.py</code> in your terminal or trigger a refresh below:</p>
                <form method="post" action="/services/anomaly/refresh">
                  <button type="submit">Start Pipeline Refresh</button>
                </form>
              </body>
            </html>
            """

        full_df = pd.read_csv(DEFAULT_FINAL_REPORT_PATH)
        filtered = _filter_report(
            full_df,
            zone=zone,
            area=area,
            anomaly_type=anomaly_type,
            only_anomalous=only_anomalous,
            proper_only=proper_only,
            min_confidence=min_confidence,
            min_anomalies=min_anomalies,
            exclude_false_positive=exclude_false_positive,
        )

        zones = ["ALL"] + sorted(full_df["zone"].dropna().astype(str).unique().tolist()) if "zone" in full_df.columns else ["ALL"]
        areas = ["ALL"] + sorted(full_df["area"].dropna().astype(str).unique().tolist()) if "area" in full_df.columns else ["ALL"]

        reasons_set: set[str] = set()
        if "anomaly_types" in full_df.columns:
            for val in full_df["anomaly_types"].dropna().astype(str):
                for part in val.split(","):
                    cleaned = part.strip()
                    if cleaned and cleaned.lower() != "none":
                        reasons_set.add(cleaned)
        anomaly_types = ["ALL"] + sorted(reasons_set)

        zone_opts = "".join(
            f'<option value="{z}" {"selected" if z.lower() == zone.lower() else ""}>{z}</option>'
            for z in zones
        )
        area_opts = "".join(
            f'<option value="{a}" {"selected" if a.lower() == area.lower() else ""}>{a}</option>'
            for a in areas
        )
        type_opts = "".join(
            f'<option value="{t}" {"selected" if t.lower() == anomaly_type.lower() else ""}>{t}</option>'
            for t in anomaly_types
        )

        total_anomaly_events = int(filtered["total_anomalies"].sum()) if "total_anomalies" in filtered.columns else 0
        inspected_meters = (
            int((filtered["linked_inspection_events"] > 0).sum())
            if "linked_inspection_events" in filtered.columns
            else 0
        )

        table_html = filtered.to_html(index=False, classes="grid", border=0)
        state_msg = f"{_REFRESH_STATE['status']} — {_REFRESH_STATE['message']}"

        return f"""
        <!doctype html>
        <html>
          <head>
            <meta charset="utf-8" />
            <title>Meter Anomalies — /services/anomaly</title>
            <style>
              body {{ font-family: system-ui, -apple-system, sans-serif; margin: 2rem; color: #1f2937; }}
              .cards {{ display: flex; gap: 1rem; margin: 1rem 0 1.5rem; flex-wrap: wrap; }}
              .card {{ border: 1px solid #e5e7eb; border-radius: 8px; padding: 0.9rem 1.2rem; background: #f9fafb; min-width: 170px; }}
              .card .num {{ font-size: 1.5rem; font-weight: 700; margin-top: 0.25rem; }}
              .filters {{ display: flex; gap: 0.75rem; align-items: end; flex-wrap: wrap; margin-bottom: 1.25rem; }}
              .filters label {{ display: flex; flex-direction: column; font-size: 0.85rem; gap: 0.25rem; }}
              select, input[type="number"], button, a.btn {{ padding: 0.45rem 0.75rem; border-radius: 6px; border: 1px solid #d1d5db; font-size: 0.9rem; text-decoration: none; }}
              input[type="number"] {{ width: 95px; }}
              button {{ background: #111827; color: #fff; border-color: #111827; cursor: pointer; }}
              a.btn {{ background: #fff; color: #111827; }}
              .table-wrap {{ overflow-x: auto; }}
              table.grid {{ border-collapse: collapse; width: 100%; font-size: 0.88rem; }}
              table.grid th, table.grid td {{ border: 1px solid #e5e7eb; padding: 7px 10px; text-align: left; white-space: nowrap; }}
              table.grid th {{ background: #f3f4f6; position: sticky; top: 0; }}
              table.grid tr:nth-child(even) {{ background: #fafafa; }}
              .status {{ font-size: 0.85rem; color: #4b5563; margin-bottom: 1rem; }}
            </style>
          </head>
          <body>
            <h1>Meter Anomalies</h1>
            <div class="status">Endpoint: <code>/services/anomaly</code> | Pipeline status: <strong>{state_msg}</strong></div>

            <div class="cards">
              <div class="card"><div>Meters Shown</div><div class="num">{len(filtered)}</div></div>
              <div class="card"><div>Total Anomaly Events</div><div class="num">{total_anomaly_events}</div></div>
              <div class="card"><div>Meters w/ Linked Inspections</div><div class="num">{inspected_meters}</div></div>
            </div>

            <form method="get" action="/services/anomaly" class="filters">
              <label>Zone
                <select name="zone">{zone_opts}</select>
              </label>
              <label>Area
                <select name="area">{area_opts}</select>
              </label>
              <label>Anomaly Type
                <select name="anomaly_type">{type_opts}</select>
              </label>
              <label>Min Anomalies
                <input type="number" name="min_anomalies" min="1" step="1" value="{min_anomalies}" />
              </label>
              <label>Min Confidence
                <input type="number" name="min_confidence" min="0" max="1" step="0.05" value="{min_confidence}" />
              </label>
              <label style="flex-direction: row; align-items: center; gap: 0.4rem; padding-bottom: 0.4rem;">
                <input type="hidden" name="proper_only" value="false" />
                <input type="checkbox" name="proper_only" value="true" {"checked" if proper_only else ""} />
                Proper anomalies only
              </label>
              <label style="flex-direction: row; align-items: center; gap: 0.4rem; padding-bottom: 0.4rem;">
                <input type="hidden" name="exclude_false_positive" value="false" />
                <input type="checkbox" name="exclude_false_positive" value="true" {"checked" if exclude_false_positive else ""} />
                Exclude false positives
              </label>
              <label style="flex-direction: row; align-items: center; gap: 0.4rem; padding-bottom: 0.4rem;">
                <input type="hidden" name="only_anomalous" value="false" />
                <input type="checkbox" name="only_anomalous" value="true" {"checked" if only_anomalous else ""} />
                Only anomalous meters
              </label>
              <button type="submit">Apply Filters</button>
              <a class="btn" href="/services/anomaly/download">Download CSV</a>
            </form>

            <form method="post" action="/services/anomaly/refresh?from_step=link_inspections.py" style="margin-bottom: 1.25rem;">
              <button type="submit" style="background: #374151; border-color: #374151;">
                Refresh Report &amp; Inspections (Background)
              </button>
            </form>

            <div class="table-wrap">
              {table_html}
            </div>
          </body>
        </html>
        """

    @app.get("/services/anomaly/data")
    def anomaly_service_data(
        zone: str = Query(default="ALL"),
        area: str = Query(default="ALL"),
        anomaly_type: str = Query(default="ALL"),
        only_anomalous: bool = Query(default=True),
        proper_only: bool = Query(default=True),
        min_confidence: float = Query(default=0.50),
        min_anomalies: int = Query(default=3),
        exclude_false_positive: bool = Query(default=True),
    ) -> JSONResponse:
        if not DEFAULT_FINAL_REPORT_PATH.exists():
            return JSONResponse({"error": "Report not found"}, status_code=404)
        df = pd.read_csv(DEFAULT_FINAL_REPORT_PATH)
        filtered = _filter_report(
            df,
            zone=zone,
            area=area,
            anomaly_type=anomaly_type,
            only_anomalous=only_anomalous,
            proper_only=proper_only,
            min_confidence=min_confidence,
            min_anomalies=min_anomalies,
            exclude_false_positive=exclude_false_positive,
        )
        return JSONResponse(filtered.fillna("").to_dict(orient="records"))

    @app.get("/services/anomaly/download")
    def anomaly_service_download() -> FileResponse:
        if not DEFAULT_FINAL_REPORT_PATH.exists():
            raise FileNotFoundError(f"Report not found: {DEFAULT_FINAL_REPORT_PATH}")
        return FileResponse(
            path=str(DEFAULT_FINAL_REPORT_PATH),
            filename=DEFAULT_FINAL_REPORT_PATH.name,
            media_type="text/csv",
        )

    @app.post("/services/anomaly/refresh")
    def anomaly_service_refresh(from_step: str | None = Query(default="link_inspections.py")) -> JSONResponse:
        with _REFRESH_LOCK:
            if _REFRESH_STATE["status"] == "running":
                return JSONResponse({"status": "running", "message": _REFRESH_STATE["message"]})
        worker = threading.Thread(target=_background_refresh, args=(from_step,), daemon=True)
        worker.start()
        return JSONResponse({"status": "started", "from_step": from_step})


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the sequential anomaly pipeline and generate the per-meter CSV report."
    )
    parser.add_argument(
        "--from-step",
        type=str,
        default=None,
        help="Optional script filename to start from (e.g., ml_model.py or link_inspections.py).",
    )
    parser.add_argument(
        "--predictions",
        type=Path,
        default=DEFAULT_PREDICTIONS_PATH,
        help="Prediction CSV path (default: outputs/test_anomaly_predictions.csv).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_FINAL_REPORT_PATH,
        help="Final per-meter report CSV path (default: outputs/meter_anomalies_report.csv).",
    )
    parser.add_argument(
        "--only-anomalous",
        action="store_true",
        help="Include only meters with at least 1 detected anomaly in the final CSV.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    report = run_pipeline(
        from_step=args.from_step,
        predictions_path=args.predictions,
        output_path=args.output,
        only_anomalous=args.only_anomalous,
    )

    if not report.empty:
        preview_cols = [
            "meter_id",
            "area",
            "zone",
            "total_anomalies",
            "primary_anomaly_reason",
            "anomaly_types",
            "inspection_outcomes",
        ]
        print("\n=== Top 15 Meters in Final Report ===")
        print(report[[c for c in preview_cols if c in report.columns]].head(15).to_string(index=False))


if __name__ == "__main__":
    main()
    