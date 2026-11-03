"""Default vw_read query rows: smaller on the wire, same information."""
import json
import unittest

from vectorworks_mcp.tools import read as R

DOOR = {"uuid": "D1", "type": "door", "layer": "Design Layer-1", "x1": 1500.0, "y1": 0.0, "wall_uuid": "W1",
        "wall": "W1", "width": 900.0, "height": 2100.0, "flip": False, "sill_height": 0.5,
        "parameters": {"Width": 900.0, "Height": 2100.0, "SideLights": False},
        "bounds": {"x1": 1050.0, "y1": -100.0, "x2": 1950.0, "y2": 100.0}}


class QueryRows(unittest.TestCase):
    def test_host_wall_is_reported_once(self):
        row = R._compact_row(dict(DOOR))
        self.assertEqual(row["wall"], "W1")
        self.assertNotIn("wall_uuid", row)

    def test_different_wall_uuid_is_kept(self):
        row = R._compact_row(dict(DOOR, wall_uuid="W2"))
        self.assertEqual((row["wall"], row["wall_uuid"]), ("W1", "W2"))

    def test_whole_numbers_lose_the_trailing_zero_and_nothing_else(self):
        row = R._compact_row(dict(DOOR))
        text = json.dumps(row)
        self.assertNotIn("900.0", text)
        self.assertNotIn("2100.0", text)
        self.assertEqual(row["sill_height"], 0.5)
        self.assertEqual(row["parameters"], DOOR["parameters"])
        self.assertIs(row["flip"], False)


if __name__ == "__main__":
    unittest.main()
