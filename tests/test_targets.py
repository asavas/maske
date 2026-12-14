"""DESIGN.md success criteria (targets), checked automatically on synthetic data."""

import re
import statistics
import time
import unittest

from helpers import GatewayFixture

from maske import synthetic
from maske.recognizers import tckn_is_valid

MASK_ALL_POLICY = """
version = "mask-all"
[defaults]
external = "mask"
local = "allow"
[notice]
enabled = false
"""


def valid_tckns_in(text: str) -> list[str]:
    """Independent check: every 11-digit run with valid check digits, whatever surrounds it."""
    found = []
    digits_only = re.sub(r"(?<=\d) (?=\d)", "", text)  # also catch spaced forms
    for source in (text, digits_only):
        for m in re.finditer(r"\d{11,}", source):
            run = m.group(0)
            for i in range(len(run) - 10):
                if tckn_is_valid(run[i:i + 11]):
                    found.append(run[i:i + 11])
    return found


class NoTcknLeaksTest(unittest.TestCase):
    """Target: with masking on, no request sent to an external model contains a valid TCKN."""

    def test_no_valid_tckn_reaches_external_model(self):
        gw = GatewayFixture(policy_text=MASK_ALL_POLICY)
        try:
            samples = synthetic.scenarios(400, seed=11)
            for s in samples:
                status, _, _ = gw.chat(s.text)
                self.assertEqual(status, 200)
            self.assertEqual(len(gw.openai_received), len(samples))
            sent_text = "\n".join(str(r["body"]) for r in gw.openai_received)
            self.assertEqual(valid_tckns_in(sent_text), [])
            for s in samples:
                for etype, value in s.entities:
                    if etype == "TCKN":
                        self.assertNotIn(value, sent_text)
        finally:
            gw.close()


class LatencyTest(unittest.TestCase):
    """Target: median latency added by the gateway below 100 ms (model call excluded)."""

    def test_gateway_overhead_median(self):
        gw = GatewayFixture()
        try:
            samples = synthetic.scenarios(200, seed=12)
            for s in samples:
                gw.chat(s.text)
            gw.storage.flush()
            overhead = [r["latency_gateway_ms"] for r in gw.storage.rows()]
            median = statistics.median(overhead)
            print(f"\n  gateway overhead: median {median:.2f} ms, max {max(overhead):.2f} ms over {len(overhead)} requests")
            self.assertLess(median, 100)
        finally:
            gw.close()

    def test_policy_change_without_restart(self):
        gw = GatewayFixture()
        try:
            self.assertEqual(gw.chat("IBAN TR330006100519786457841326")[1]["X-Gateway-Decision"], "mask")
            with open(gw.policy_path, "a") as f:
                f.write('\n[rules.IBAN]\nexternal = "block"\n')
            import os
            os.utime(gw.policy_path, ns=(time.time_ns(), time.time_ns() + 1_000_000))
            self.assertEqual(gw.chat("IBAN TR330006100519786457841326")[0], 403)
        finally:
            gw.close()


if __name__ == "__main__":
    unittest.main()
