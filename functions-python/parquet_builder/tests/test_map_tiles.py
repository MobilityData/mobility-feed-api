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
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

import map_tiles
from gtfs_garage_core.tiles import MapCancelled, find_tippecanoe

duckdb = pytest.importorskip("duckdb")

STOPS = (
    "stop_id,stop_name,stop_lat,stop_lon\nS1,One,45.50,-73.50\nS2,Two,45.51,-73.52\n"
)


def _parquet(directory: Path, table: str, csv: str) -> Path:
    source = directory / f"{table}.txt"
    source.write_text(csv)
    target = directory / f"{table}.parquet"
    con = duckdb.connect()
    con.execute(
        f"COPY (SELECT * FROM read_csv('{source}', all_varchar=true)) TO '{target}' (FORMAT PARQUET)"
    )
    con.close()
    return target


class TestBuildTiles(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    @unittest.skipUnless(find_tippecanoe(), "tippecanoe is not installed")
    def test_a_feed_without_trips_gets_stop_tiles_only(self):
        parquet = {"stops": _parquet(self.dir, "stops", STOPS)}

        result = map_tiles.build_tiles(parquet, self.dir / "out")

        self.assertIsNone(result.error)
        self.assertEqual(
            [path.name for path in result.files(self.dir / "out")],
            ["stops.pmtiles", "routes.json"],
        )
        self.assertTrue((self.dir / "out" / "stops.pmtiles").stat().st_size > 0)

    def test_a_feed_without_stops_is_not_mapped(self):
        result = map_tiles.build_tiles({}, self.dir / "out")

        self.assertEqual(result.error, "The feed has no stops table")
        self.assertEqual(result.files(self.dir / "out"), [])

    def test_a_build_past_its_time_limit_is_stopped(self):
        def slow(con, tables, destination, force, cancel):
            cancel.wait(5)
            raise MapCancelled("The map build was cancelled.")

        parquet = {"stops": _parquet(self.dir, "stops", STOPS)}
        with patch.object(map_tiles, "build_map", side_effect=slow):
            result = map_tiles.build_tiles(parquet, self.dir / "out", time_limit=0.05)

        self.assertEqual(result.error, "Stopped after 0s")
        self.assertEqual(result.as_metadata(), {"error": "Stopped after 0s"})

    def test_missing_tippecanoe_is_reported(self):
        parquet = {"stops": _parquet(self.dir, "stops", STOPS)}
        with patch("gtfs_garage_core.tiles.find_tippecanoe", return_value=None):
            result = map_tiles.build_tiles(parquet, self.dir / "out")

        self.assertIn("tippecanoe is not installed", result.error)


class TestTimeLeft(unittest.TestCase):
    def test_is_capped_by_the_tile_limit(self):
        self.assertEqual(
            map_tiles.time_left(100.0, now=100.0), map_tiles.TILES_TIME_LIMIT
        )

    def test_leaves_room_to_finish_before_the_function_times_out(self):
        late = map_tiles.FUNCTION_TIMEOUT - map_tiles.AFTER_TILES - 30
        self.assertEqual(map_tiles.time_left(0.0, now=late), 30)

    def test_a_late_build_gets_no_tiles(self):
        parquet = {"stops": Path("unused.parquet")}

        result = map_tiles.build_tiles(parquet, Path("unused"), time_limit=-5)

        self.assertEqual(result.error, "No time left for the tiles")
