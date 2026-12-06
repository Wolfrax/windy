"""
Stored Windy grids for the playback page (html/history.html): the past hours and the forecast hours.

windy_steps.update_history() calls append(...) once per hour for 'now' (html/wind_past.*) and write(...) for the
forecast hours after it (html/wind_fc.*). Each store is two files:

  wind_past.json   {"version": 1, "lo1": 5.0, "la1": 71.0, "dx": .., "dy": .., "nx": 120, "ny": 120,
                   "scale": {"u": 100, "v": 100, "msl": 10}, "times": ["2026-12-06T09:00:00", ...]}   oldest first
  wind_past.bin   int16, little endian, per time: u, v, msl, each ny * nx values, row 0 northernmost (as wind.json)
                  value = round(physical * scale), so u/v in cm/s and msl in 0.1 hPa

At 120 x 120 that is 86 kB per hour, 1 MB for 12 hours (JSON with the same numbers would be about 5 times larger).
"""

import json
import os

import numpy as np

MAX_FRAMES = 24
VERSION = 1
SCALE = {"u": 100, "v": 100, "msl": 10}
VARS = ("u", "v", "msl")


def _paths(base):
    return base + ".json", base + ".bin"


def load(base):
    """Returns (meta, array[frame, var, ny, nx] as physical float32), or (None, None)"""
    jpath, bpath = _paths(base)
    try:
        with open(jpath) as f:
            meta = json.load(f)
        raw = np.fromfile(bpath, dtype="<i2")
        n = len(meta["times"])
        arr = raw.reshape(n, len(VARS), meta["ny"], meta["nx"]).astype(np.float32)
        for k, v in enumerate(VARS):
            arr[:, k] /= meta["scale"][v]
        return meta, arr
    except (OSError, ValueError, KeyError):
        return None, None


def append(base, time, grid, u, v, msl, max_frames=MAX_FRAMES):
    """
    Add one hour. grid = dict(lo1, la1, dx, dy, nx, ny) as in wind.json's header, u/v/msl arrays of ny * nx values
    (row 0 northernmost). A grid that differs from the stored one starts a new history.
    """
    meta, arr = load(base)
    frame = np.stack([np.asarray(x, dtype=np.float32).reshape(grid["ny"], grid["nx"]) for x in (u, v, msl)])

    same_grid = meta is not None and all(abs(meta[k] - grid[k]) < 1e-9 for k in ("lo1", "la1", "dx", "dy", "nx", "ny"))
    if not same_grid:
        times, frames = [], []
    else:
        times, frames = list(meta["times"]), list(arr)

    if time in times:   # A rerun for the same hour replaces it
        i = times.index(time)
        del times[i], frames[i]
    times.append(time)
    frames.append(frame)
    order = sorted(range(len(times)), key=lambda i: times[i])[-max_frames:]
    return write(base, grid, [times[i] for i in order], [frames[i] for i in order])


def write(base, grid, times, frames):
    """Replace the stored hours with these (each frame: u, v, msl as arrays of ny x nx). Used for the forecast."""
    data = np.stack([np.stack([np.asarray(x, dtype=np.float32).reshape(grid["ny"], grid["nx"]) for x in f])
                     for f in frames])
    q = np.empty(data.shape, dtype="<i2")
    for k, var in enumerate(VARS):
        q[:, k] = np.clip(np.round(data[:, k] * SCALE[var]), -32768, 32767)

    meta = {"version": VERSION, **{k: grid[k] for k in ("lo1", "la1", "dx", "dy", "nx", "ny")},
            "scale": SCALE, "times": list(times)}
    jpath, bpath = _paths(base)
    # Binary first, then the JSON that describes it. A reader can still get an old JSON with a new binary, so it
    # checks that the sizes match (the page reads again if not)
    q.tofile(bpath + ".tmp")
    os.replace(bpath + ".tmp", bpath)
    with open(jpath + ".tmp", "w") as f:
        json.dump(meta, f)
    os.replace(jpath + ".tmp", jpath)
    return meta
