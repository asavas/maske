"""DESIGN.md success criteria (targets), checked automatically on synthetic data."""

import statistics
import time
import unittest

from helpers import GatewayFixture, valid_tckns_in

from maske import synthetic

MASK_ALL_POLICY = """
version = "mask-all"
[defaults]
external = "mask"
local = "allow"
[notice]
enabled = false
"""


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
