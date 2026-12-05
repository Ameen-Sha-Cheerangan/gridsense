"""Read the shared tables into the frames the model needs."""
import pandas as pd

from app.model.ridge import frame


def load_frame(conn, feeder_id: str | None = None, days: int | None = None) -> pd.DataFrame:
    where, params = [], []
    if feeder_id:
        where.append("feeder_id = %s")
        params.append(feeder_id)
    if days:
        where.append("ts_start > (SELECT max(ts_start) FROM clean_load) - make_interval(days => %s)")
        params.append(days)
    sql = "SELECT feeder_id, ts_start, load_kw FROM clean_load" + (" WHERE " + " AND ".join(where) if where else "")
    load = pd.DataFrame(conn.execute(sql, params).fetchall())
    if load.empty:
        return load
    feeders = pd.DataFrame(conn.execute("SELECT feeder_id, zone FROM feeders").fetchall())
    zones = feeders[feeders.feeder_id.isin(load.feeder_id.unique())].zone.unique().tolist()
    weather = pd.DataFrame(conn.execute(
        "SELECT zone, ts_start, temp_c FROM weather WHERE zone = ANY(%s) AND ts_start >= %s",
        (zones, load.ts_start.min() - pd.Timedelta(days=2))).fetchall())
    if weather.empty:
        weather = pd.DataFrame(columns=["zone", "ts_start", "temp_c"])
    holidays = {r["day"] for r in conn.execute("SELECT day FROM holidays").fetchall()}
    for c in ("ts_start",):
        load[c] = pd.to_datetime(load[c], utc=True)
        weather[c] = pd.to_datetime(weather[c], utc=True)
    return frame(load, weather, holidays, feeders)
