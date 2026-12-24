import csv
import tempfile
import unittest
from pathlib import Path

from wifi_analyzer import export, parse
from wifi_analyzer import synthetic as syn
from wifi_analyzer.monitor import ConnectionSample, History


def read(path):
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.reader(fh))


class CsvSafeTests(unittest.TestCase):
    def test_formula_prefixes_are_neutralised(self):
        for bad in ("=1+1", "+cmd", "-2+3", "@SUM(A1)", "\tx", "\rx", "\nx", "  =1+1"):
            out = export.csv_safe(bad)
            self.assertTrue(out.startswith("'"), repr(out))

    def test_plain_text_untouched(self):
        for ok in ("Guest", "a=b", "", "5 GHz"):
            self.assertEqual(export.csv_safe(ok), ok)


class ScanCsvTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "scan.csv"

    def test_roundtrip_with_hostile_ssid(self):
        items = [
            syn.SynthBss(ssid=b'=HYPERLINK("http://host.example","x"),"q', rssi=-55),
            syn.SynthBss(ssid=b"Caf\xc3\xa9", freq_khz=2437000, ies=syn.bss_load_ie(3, 128)),
            syn.SynthBss(ssid=b"-minus"),
        ]
        recs = parse.parse_bss_list(syn.build_bss_list(items)).records
        export.scan_to_csv(self.path, recs)
        rows = read(self.path)
        self.assertEqual(rows[0][:3], ["ssid", "bssid", "rssi_dbm"])
        self.assertEqual(len(rows), 4)
        self.assertTrue(rows[1][0].startswith("'="))
        self.assertEqual(rows[2][0], "Café")
        self.assertEqual(rows[1][2], "-55")  # numbers are not prefixed
        self.assertTrue(rows[3][0].startswith("'-"))
        for row in rows[1:]:
            self.assertEqual(len(row), len(rows[0]))

    def test_no_temp_files_left_and_overwrite(self):
        export.scan_to_csv(self.path, [])
        export.scan_to_csv(self.path, [])
        self.assertEqual([p.name for p in Path(self.dir.name).iterdir()], ["scan.csv"])

    def test_failure_leaves_no_partial_file(self):
        bad = Path(self.dir.name) / "missing" / "scan.csv"
        with self.assertRaises(OSError):
            export.scan_to_csv(bad, [])
        self.assertEqual(list(Path(self.dir.name).iterdir()), [])


class HistoryCsvTests(unittest.TestCase):
    def test_history_rows(self):
        h = History()
        h.add(
            ConnectionSample(
                time=0,
                connected=True,
                ssid="=evil",
                bssid="02:00:00:00:00:0a",
                rssi_dbm=-60,
                quality=80,
                channel=36,
                rx_kbps=300000,
                tx_kbps=200000,
            )
        )
        h.add(ConnectionSample(time=2, connected=False))
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "h.csv"
            export.history_to_csv(p, h.rows())
            rows = read(p)
        self.assertEqual(rows[0][0], "time_utc")
        self.assertIn("event", rows[0])
        self.assertEqual(rows[1][0], "1970-01-01T00:00:00Z")
        self.assertTrue(rows[1][rows[0].index("ssid")].startswith("'="))
        self.assertEqual(rows[2][rows[0].index("event")], "disconnect")
        self.assertIn("02:00:00:00:00:0a", rows[2][rows[0].index("event_detail")])
        self.assertEqual(rows[2][rows[0].index("state")], "disconnected")
        self.assertEqual(rows[1][rows[0].index("rssi_dbm")], "-60")


if __name__ == "__main__":
    unittest.main()
