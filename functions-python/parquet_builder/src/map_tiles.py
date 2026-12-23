#
#   MobilityData 2026
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#        http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
"""Map tiles for a Garage upload, built from its Parquet by `gtfs-garage-core`.

The tiles are the core's, so the Garage viewer finds the route and stop properties it
highlights and filters on. They are optional: a feed the map cannot be built for is
still a dataset, so every failure here is reported, never raised.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional

from gtfs_garage_core.convert import sql_ident, sql_path
from gtfs_garage_core.tiles import MapTiles, build_map, record_map

from converter import open_connection

# The tables `build_map` reads. Their Parquet is kept until the tiles are built.
MAP_TABLES = frozenset({"agency", "routes", "shapes", "stop_times", "stops", "trips"})
# Where the tiles go, beside the Parquet: {base_url}/pmtiles/routes.pmtiles.
TILES_DIR = "pmtiles"
# Reported under the `convert` phase, which the viewer words as "Converting map tiles".
TILES_DETAIL = "map tiles"
# A large feed's tiles can take longer than its conversion; past this the dataset is
# published without them rather than risking the function's own timeout.
TILES_TIME_LIMIT = float(os.getenv("PARQUET_TILES_TIME_LIMIT", "600"))
# The function's own timeout (function_config.json), less what the manifest, the
# file records and the tracker need once the tiles are done.
FUNCTION_TIMEOUT = 1680
AFTER_TILES = 120


def time_left(started: float, now: Optional[float] = None) -> float:
    """Seconds the tiles may take in a request that started at `started` (monotonic)."""
    now = time.monotonic() if now is None else now
    return min(TILES_TIME_LIMIT, FUNCTION_TIMEOUT - AFTER_TILES - (now - started))


@dataclass
class TilesResult:
    """What a tile build left in its destination, or why it left nothing."""

    tiles: Optional[MapTiles] = None
    error: Optional[str] = None

    def files(self, destination: Path) -> list[Path]:
        if self.tiles is None:
            return []
        names = (self.tiles.routes, self.tiles.stops, self.tiles.routes_json)
        return [destination / name for name in names if name]

    def as_metadata(self) -> dict:
        if self.tiles is None:
            return {"error": self.error}
        return {
            "routes": self.tiles.routes,
            "stops": self.tiles.stops,
            "route_features": self.tiles.route_features,
            "stop_features": self.tiles.stop_features,
            "seconds": self.tiles.seconds,
        }


def build_tiles(
    parquet: Mapping[str, Path],
    destination: Path,
    temp_dir: Optional[Path] = None,
    memory_limit: Optional[str] = None,
    time_limit: float = TILES_TIME_LIMIT,
    logger: Optional[logging.Logger] = None,
) -> TilesResult:
    """Build `routes.pmtiles` and `stops.pmtiles` from a feed's converted tables."""
    logger = logger or logging.getLogger(__name__)
    if "stops" not in parquet:
        return TilesResult(error="The feed has no stops table")
    if time_limit <= 0:
        return TilesResult(error="No time left for the tiles")
    con = open_connection(temp_dir=temp_dir, memory_limit=memory_limit)
    cancel = threading.Event()

    def stop():
        cancel.set()
        con.interrupt()

    timer = threading.Timer(time_limit, stop)
    timer.daemon = True
    timer.start()
    try:
        tables = {}
        for table, path in sorted(parquet.items()):
            con.execute(
                f"CREATE VIEW {sql_ident(table)} AS"
                f" SELECT * FROM read_parquet({sql_path(path)})"
            )
            tables[table] = [
                row[0] for row in con.execute(f"DESCRIBE {sql_ident(table)}").fetchall()
            ]
        tiles = build_map(con, tables, destination, force=True, cancel=cancel)
    except Exception as error:
        reason = (
            f"Stopped after {time_limit:.0f}s"
            if cancel.is_set()
            else f"{type(error).__name__}: {error}"
        )
        logger.warning("Map tiles not built: %s", reason)
        return TilesResult(error=reason)
    finally:
        timer.cancel()
        con.close()
    if not (tiles.routes or tiles.stops):
        return TilesResult(error="The feed has no stop or route positions to draw")
    logger.info(
        "Built map tiles: %s routes, %s stops in %.1fs",
        tiles.route_features,
        tiles.stop_features,
        tiles.seconds,
    )
    return TilesResult(tiles=tiles)


def record_tiles(dataset: Path, result: TilesResult) -> None:
    """Name the tiles in the dataset's manifest, as the Garage app's own exports do."""
    if result.tiles is not None:
        record_map(dataset, result.tiles, folder=TILES_DIR)
