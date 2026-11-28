"""Test that the Braze manifest counts an event only when route() delivers it, not when it is dropped after the
increment window: duplicates, late deliveries, and sends without consent or after unsubscribe.
Run with: python -m unittest tests.test_braze_duplicate_manifest"""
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
IN_WINDOW_ROW = 0
PAST_WINDOW_ROW = 1


def _events(event_types=("open", "open"), no_consent=(False, False), after_unsubscribe=(False, False)) -> pd.DataFrame:
    """Two events for one customer in history: row 0 on EVENT_DAY, row 1 the day after."""
    return pd.DataFrame({
        "customer_id": ["C1", "C1"],
        "campaign_id": ["CMP-01", "CMP-01"],
        "event_ts": [EVENT_DAY, EVENT_DAY + pd.Timedelta(days=1)],
        "event_type": list(event_types),
        "no_consent": list(no_consent),
        "after_unsubscribe": list(after_unsubscribe),
    })


def _profiles() -> pd.DataFrame:
    """One Braze profile for the customer, identified before the events."""
    return pd.DataFrame({"customer_id": ["C1"], "braze_id": ["b1"], "external_id": ["ext1"],
                         "identified_at": [pd.Timestamp("2026-01-01")]})


def _campaigns() -> pd.DataFrame:
    """One campaign with its Braze id and name."""
    return pd.DataFrame({"campaign_id": ["CMP-01"], "braze_campaign_id": ["bc1"], "name": ["welcome"]})


def _run(cfg, events, past_window=(), late=(), duplicates=()):
    """Run event_rows on the tiny input. make_late is faked: rows in `late` are flagged late, rows in
    `past_window` are delivered one day after the increment window closes. pick_rows picks `duplicates`.
    Returns the manifest and the returned rows."""
    manifest = Manifest()
    truth = mock.Mock(engagement_events=events)

    def fake_make_late(rng, deliver, frac, lo, hi):
        """Stands in for make_late: returns the forced delivery days and the late flags."""
        new_deliver = deliver.copy()
        flags = np.zeros(len(deliver), dtype=bool)
        for row in late:
            flags[row] = True
        for row in past_window:
            new_deliver.iloc[row] = cfg.increment_end + pd.Timedelta(days=1)
        return new_deliver, flags

    with mock.patch.object(braze, "make_late", side_effect=fake_make_late), \
            mock.patch.object(braze, "pick_rows", return_value=np.array(duplicates, dtype=int)):
        result = braze.event_rows(cfg, np.random.default_rng(1), truth, _profiles(), _campaigns(), manifest)
    return manifest, result


def _entry(manifest: Manifest, defect_id: str) -> dict:
    """The manifest's JSON entry for one defect id, read back from a written manifest."""
    with tempfile.TemporaryDirectory() as folder:
        manifest.write(Path(folder))
        with open(Path(folder) / "defects_manifest.json", encoding="utf-8") as f:
            entries = json.load(f)["defects"]
    return next(e for e in entries if e["defect_id"] == defect_id)


def _event_id(result: pd.DataFrame, event_ts: pd.Timestamp) -> str:
    """The event id of the row at one event time."""
    return result.loc[result["event_ts"] == event_ts, "event_id"].iloc[0]


class BrazeDuplicateManifestTest(unittest.TestCase):
    def setUp(self):
        """Forced duplicate: row 0 and the past-window row 1 are both picked as duplicates."""
        self.cfg = Config(scale=0.01)
        self.manifest, self.result = _run(self.cfg, _events(), past_window=(PAST_WINDOW_ROW,),
                                          duplicates=(IN_WINDOW_ROW, PAST_WINDOW_ROW))
        self.late_event_id = _event_id(self.result, EVENT_DAY + pd.Timedelta(days=1))

    def test_manifest_leaves_out_duplicate_dropped_after_window(self):
        """Only the duplicate delivered inside the window is counted, and its key is the only key listed."""
        entry = _entry(self.manifest, "braze.duplicate_events")
        self.assertEqual(entry["count"], 1)
        self.assertEqual(len(entry["keys"]), 1)
        self.assertNotIn(self.late_event_id, entry["keys"])

    def test_returned_rows_still_include_dropped_duplicate(self):
        """The full duplicate stays in the returned rows, so route() still sees it and drops it."""
        self.assertEqual(int((self.result["event_id"] == self.late_event_id).sum()), 2)


class BrazeLateEventsManifestTest(unittest.TestCase):
    def test_manifest_leaves_out_late_row_dropped_after_window(self):
        """A late row delivered inside the window is counted; the late row delivered after it is not."""
        cfg = Config(scale=0.01)
        manifest, result = _run(cfg, _events(), past_window=(PAST_WINDOW_ROW,), late=(IN_WINDOW_ROW, PAST_WINDOW_ROW))
        entry = _entry(manifest, "braze.late_events")
        self.assertEqual(entry["count"], 1)
        self.assertEqual(entry["keys"], [_event_id(result, EVENT_DAY)])


class BrazeSendsWithoutConsentManifestTest(unittest.TestCase):
    def test_manifest_leaves_out_send_no_consent_dropped_after_window(self):
        """Of two sends without consent, only the one delivered inside the window is counted."""
        cfg = Config(scale=0.01)
        events = _events(event_types=("send", "send"), no_consent=(True, True))
        manifest, _ = _run(cfg, events, past_window=(PAST_WINDOW_ROW,))
        self.assertEqual(_entry(manifest, "braze.sends_without_consent")["count"], 1)


class BrazeSendsAfterUnsubscribeManifestTest(unittest.TestCase):
    def test_manifest_leaves_out_send_unsubscribed_dropped_after_window(self):
        """Of two sends after unsubscribe, only the one delivered inside the window is counted."""
        cfg = Config(scale=0.01)
        events = _events(event_types=("send", "send"), after_unsubscribe=(True, True))
        manifest, _ = _run(cfg, events, past_window=(PAST_WINDOW_ROW,))
        self.assertEqual(_entry(manifest, "braze.sends_after_unsubscribe")["count"], 1)


if __name__ == "__main__":
    unittest.main()
