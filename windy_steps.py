"""
Grid several SMHI forecast hours cheaply, with the same result as windy.py's Windy.process(), for the playback page
html/history.html (past hours, now and the forecast). update_history() is called by windy.py every hour.

Windy.process() is made for one hour: it converts the 1 million coordinates, samples 15 000 points at random and
builds a new triangulation in each of its 9 griddata() calls (cubic, then linear and nearest as fallbacks, for u, v
and pressure). For many hours most of that is the same work again. Here it is done once per run:
  - coordinates fetched once (with-geo), every hour fetched without them (0.75 MB instead of 9.5 MB gzipped)
  - one fixed sample of points (seeded), so hours differ only by the weather, not by the sampling
  - one triangulation, used for the cubic interpolation of u, v and pressure of every hour
  - points outside the triangulation get the nearest value. windy.py's linear fallback never fills anything there:
    the linear and cubic interpolations cover exactly the same area
"""

import logging
import os
import time

import numpy as np
import requests
from scipy.interpolate import CloughTocher2DInterpolator
from scipy.ndimage import gaussian_filter
from scipy.spatial import Delaunay, cKDTree

import history

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://opendata-download-metfcst.smhi.se/api/category/snow1g/version/1"
LAT_MIN, LAT_MAX, LON_MIN, LON_MAX = 54.0, 71.0, 5.0, 31.0   # as windy.py


RETRY_WAITS = (30, 90, 180)   # seconds between attempts: SMHI now and then answers 503 for a few minutes


def get_json(url, params=None, timeout=30):
    """GET JSON, retrying server errors (5xx), timeouts and lost connections"""
    for attempt, wait in enumerate(RETRY_WAITS + (None,)):
        try:
            r = requests.get(url, params=params, timeout=timeout)
            if r.status_code < 500 or wait is None:
                r.raise_for_status()
                return r.json()
            reason = "HTTP {}".format(r.status_code)
        except (requests.ConnectionError, requests.Timeout) as e:
            if wait is None:
                raise
            reason = type(e).__name__
        _LOGGER.warning("%s from %s, retry %d in %d s", reason, url, attempt + 1, wait)
        time.sleep(wait)


class Steps:
    def __init__(self, grid_size=120, sample_size=15000, seed=0):
        self.grid_size = grid_size
        self.sample_size = sample_size
        self.seed = seed
        self.times = get_json(BASE_URL + "/times.json")["time"]
        self.params = {p["shortName"]: p["name"] for p in get_json(BASE_URL + "/parameter.json")["parameter"]}
        self.url = BASE_URL + "/geotype/multipoint/time/{t}/parameter/{p}/data.json"
        self._setup()

    @staticmethod
    def _vt(t):
        return t.replace("-", "").replace(":", "")

    def _setup(self):
        geo = get_json(self.url.format(t=self._vt(self.times[0]), p=self.params["ws"]), {"with-geo": True})
        coords = np.array(geo["geometry"]["coordinates"], dtype=np.float64)
        del geo
        lons, lats = coords[:, 0], coords[:, 1]
        idx = np.nonzero((lats >= LAT_MIN) & (lats <= LAT_MAX) & (lons >= LON_MIN) & (lons <= LON_MAX))[0]
        if self.sample_size and len(idx) > self.sample_size:
            idx = np.sort(np.random.RandomState(self.seed).choice(idx, self.sample_size, replace=False))
        self.idx = idx
        pts = coords[idx]

        n = self.grid_size
        lon_grid = np.linspace(LON_MIN, LON_MAX, n)
        lat_grid = np.linspace(LAT_MAX, LAT_MIN, n)    # row 0 northernmost, as leaflet-velocity wants
        gx, gy = np.meshgrid(lon_grid, lat_grid)
        self.targets = np.column_stack([gx.ravel(), gy.ravel()])

        self.tri = Delaunay(pts)
        # Grid points outside the triangulation, and the sample point nearest to each of them
        outside = self.tri.find_simplex(self.targets) < 0
        self.outside = outside
        self.nearest = cKDTree(pts).query(self.targets[outside])[1]

        self.header = dict(lo1=LON_MIN, la1=LAT_MAX, nx=n, ny=n,
                           dx=(LON_MAX - LON_MIN) / (n - 1), dy=(LAT_MAX - LAT_MIN) / (n - 1))

    def _grid(self, values, sigma):
        g = CloughTocher2DInterpolator(self.tri, values)(self.targets)
        g[self.outside] = values[self.nearest]
        g = g.reshape(self.grid_size, self.grid_size)
        return gaussian_filter(g, sigma=sigma) if sigma else g

    def step(self, t):
        """One forecast hour: (u, v, msl) as grid_size x grid_size arrays, row 0 northernmost"""
        vals = {}
        for k in ("wd", "ws", "pres"):
            d = get_json(self.url.format(t=self._vt(t), p=self.params[k]), {"with-geo": False})
            vals[k] = np.asarray(d["timeSeries"][0]["data"][self.params[k]], dtype=np.float64)[self.idx]
        theta = np.radians(270 - vals["wd"])
        u = vals["ws"] * np.cos(theta)
        v = vals["ws"] * np.sin(theta)
        return self._grid(u, 0.6), self._grid(v, 0.6), self._grid(vals["pres"], 1.0)


def update_history(html_dir="./html", past=12, forecast=12, grid_size=120):
    """
    Store 'now' (SMHI's first forecast hour) in the past hours, keeping the last `past`, and replace the forecast
    with the `forecast` hours after now. On a Pi 3: about 16 s setup plus 8 s per hour, peak about 210 MB.
    """
    t0 = time.time()
    s = Steps(grid_size=grid_size)
    now = s.times[0]
    u, v, msl = s.step(now)
    history.append(os.path.join(html_dir, "wind_past"), now.replace("Z", ""), s.header, u, v, msl,
                   max_frames=past)
    fc_times, fc_frames = [], []
    for t in s.times[1:1 + forecast]:
        fc_times.append(t.replace("Z", ""))
        fc_frames.append(s.step(t))
    history.write(os.path.join(html_dir, "wind_fc"), s.header, fc_times, fc_frames)
    _LOGGER.info("History: now %s, %d forecast hours, %.0f s", now, len(fc_times), time.time() - t0)
