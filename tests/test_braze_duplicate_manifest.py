"""Test that the Braze manifest counts a duplicate event only when it is delivered, not when it is dropped after
the increment window. Run with: python -m unittest tests.test_braze_duplicate_manifest"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from retailgen.config import Config
from retailgen.manifest import Manifest
from retailgen.sources import braze

EVENT_DAY = pd.Timestamp("2026-09-10")


def _events() -> pd.DataFrame:
    """Two opens for one customer in history; the second is the duplicate we force past the window."""
    return pd.DataFrame({
        "customer_id": ["C1", "C1"],
        "campaign_id": ["CMP-01", "CMP-01"],
        "event_ts": [EVENT_DAY, EVENT_DAY + pd.Timedelta(days=1)],
        "event_type": ["open", "open"],
        "no_consent": [False, False],
        "after_unsubscribe": [False, False],
    })


def _profiles() -> pd.DataFrame:
    """One Braze profile for the customer, identified before the events."""
    return pd.DataFrame({"customer_id": ["C1"], "braze_id": ["b1"], "external_id": ["ext1"],
                         "identified_at": [pd.Timestamp("2026-01-01")]})


def _campaigns() -> pd.DataFrame:
    """One campaign with its Braze id and name."""
    return pd.DataFrame({"campaign_id": ["CMP-01"], "braze_campaign_id": ["bc1"], "name": ["welcome"]})


def _fake_make_late(cfg):
    """Stands in for make_late: nothing is late, except the second event, which is delivered one day after
    the increment window closes."""
    def fake(rng, deliver, frac, lo, hi):
        """Return the deliver days unchanged except row 1, and no late flags."""
        new_deliver = deliver.copy()
        new_deliver.iloc[1] = cfg.increment_end + pd.Timedelta(days=1)
        return new_deliver, np.zeros(len(deliver), dtype=bool)
    return fake


class BrazeDuplicateManifestTest(unittest.TestCase):
    def setUp(self):
        """Run event_rows on the tiny input with row 0 and the late row 1 forced as duplicates."""
        self.cfg = Config(scale=0.01)
        self.manifest = Manifest()
        truth = mock.Mock(engagement_events=_events())
        with mock.patch.object(braze, "make_late", side_effect=_fake_make_late(self.cfg)), \
                mock.patch.object(braze, "pick_rows", return_value=np.array([0, 1])):
            self.result = braze.event_rows(self.cfg, np.random.default_rng(1), truth, _profiles(), _campaigns(),
                                           self.manifest)
        self.late_event_id = self.result.loc[self.result["deliver_day"] > self.cfg.increment_end, "event_id"].iloc[0]

    def _manifest_entry(self) -> dict:
        """The manifest's JSON entry for braze.duplicate_events, read back from a written manifest."""
        with tempfile.TemporaryDirectory() as folder:
            self.manifest.write(Path(folder))
            with open(Path(folder) / "defects_manifest.json", encoding="utf-8") as f:
                entries = json.load(f)["defects"]
        return next(e for e in entries if e["defect_id"] == "braze.duplicate_events")

    def test_manifest_leaves_out_duplicate_dropped_after_window(self):
        """Only the duplicate delivered inside the window is counted, and its key is the only key listed."""
        entry = self._manifest_entry()
        self.assertEqual(entry["count"], 1)
        self.assertEqual(len(entry["keys"]), 1)
        self.assertNotIn(self.late_event_id, entry["keys"])

    def test_returned_rows_still_include_dropped_duplicate(self):
        """The full duplicate stays in the returned rows, so route() still sees it and drops it."""
        self.assertEqual(int((self.result["event_id"] == self.late_event_id).sum()), 2)


if __name__ == "__main__":
    unittest.main()
