import os
import tempfile
import time
import unittest

from maske.masking import Masker, StreamUnmasker, mask_for_log
from maske.policy import (
    ALLOW, BLOCK, MASK, ROUTE_LOCAL, PolicyError, PolicyStore, parse_policy,
)
from maske.recognizers import ADDRESS, PERSON, Entity, detect

TEXT = "TC 10000000146 ve IBAN TR330006100519786457841326; tekrar: 10000000146"


class MaskerTest(unittest.TestCase):
    def test_round_trip_and_same_value_same_placeholder(self):
        m = Masker(TEXT)
        masked = m.mask(TEXT, detect(TEXT))
        self.assertEqual(masked, "TC <TCKN_1> ve IBAN <IBAN_1>; tekrar: <TCKN_1>")
        self.assertEqual(m.unmask(masked), TEXT)

    def test_tolerant_unmask(self):
        m = Masker(TEXT)
        m.mask(TEXT, detect(TEXT))
        self.assertEqual(m.unmask("[TCKN_1] / TCKN_1 / < TCKN_1 >"), "10000000146 / 10000000146 / 10000000146")
        self.assertEqual(m.unmask("<TCKN_9>"), "<TCKN_9>")  # unknown placeholder stays

    def test_existing_placeholder_text_is_not_reused(self):
        text = "Şablonda <TCKN_1> yazıyor, gerçek numara 10000000146"
        m = Masker(text)
        masked = m.mask(text, detect(text))
        self.assertIn("<TCKN_2>", masked)
        self.assertEqual(m.unmask("<TCKN_1>"), "<TCKN_1>")

    def test_stream_unmask_with_split_placeholders(self):
        m = Masker(TEXT)
        masked = m.mask(TEXT, detect(TEXT))
        for size in (1, 2, 3, 5, 7):
            un = StreamUnmasker(m)
            out = "".join(un.feed(masked[i:i + size]) for i in range(0, len(masked), size)) + un.flush()
            self.assertEqual(out, TEXT, size)

    def test_unmask_ignores_letter_case_in_brackets(self):
        text = "Ad: Ayşe Yılmaz"
        m = Masker(text)
        masked = m.mask(text, [Entity(PERSON, 4, 15, "Ayşe Yılmaz", 1.0)])
        self.assertEqual(masked, "Ad: <PERSON_1>")
        self.assertEqual(m.unmask("<Person_1> / [person_1] / < person_1 >"), "Ayşe Yılmaz / Ayşe Yılmaz / Ayşe Yılmaz")
        self.assertEqual(m.unmask("person_1"), "person_1")  # bare lower case is ordinary text

    def test_user_written_placeholder_in_any_spelling_is_reserved(self):
        text = "Şablonda <tckn_1> ve [TCKN_2] yazıyor, gerçek numara 10000000146"
        m = Masker(text)
        masked = m.mask(text, detect(text))
        self.assertIn("<TCKN_3>", masked)
        self.assertEqual(m.unmask("<tckn_1> [TCKN_2]"), "<tckn_1> [TCKN_2]")

    def test_stream_unmask_with_split_address_placeholder(self):
        text = "Adres: Atatürk Caddesi No:12 Kadıköy/İstanbul"
        m = Masker(text)
        masked = m.mask(text, [Entity(ADDRESS, 7, len(text), text[7:], 1.0)]) + " ve <Address_1 >"
        expected = text + " ve " + text[7:]
        for size in (1, 2, 3, 5, 7, 8):
            un = StreamUnmasker(m)
            out = "".join(un.feed(masked[i:i + size]) for i in range(0, len(masked), size)) + un.flush()
            self.assertEqual(out, expected, size)

    def test_mask_for_log(self):
        self.assertNotIn("10000000146", mask_for_log(TEXT))


POLICY = {
    "local_fallback_model": "local",
    "defaults": {"external": "mask", "local": "allow"},
    "rules": {"TCKN": {"external": "route_local"}, "EMAIL": {"external": "allow"}},
    "apps": {"hr": {"rules": {"TCKN": {"external": "block"}}}},
}
LOCATIONS = {"local": "local", "external": "external"}


class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.policy = parse_policy(POLICY, LOCATIONS)

    def test_no_entities_allows(self):
        d = self.policy.evaluate("app", {}, "external", LOCATIONS)
        self.assertEqual((d.action, d.target_model), (ALLOW, "external"))

    def test_mask_default(self):
        d = self.policy.evaluate("app", {"IBAN": 1, "EMAIL": 2}, "external", LOCATIONS)
        self.assertEqual(d.action, MASK)
        self.assertEqual(d.mask_types, {"IBAN"})

    def test_tckn_routes_local_and_local_rules_apply(self):
        d = self.policy.evaluate("app", {"TCKN": 1, "IBAN": 1}, "external", LOCATIONS)
        self.assertEqual((d.action, d.target_model, d.location), (ROUTE_LOCAL, "local", "local"))
        self.assertEqual(d.mask_types, set())

    def test_app_override_blocks(self):
        d = self.policy.evaluate("hr", {"TCKN": 1}, "external", LOCATIONS)
        self.assertEqual(d.action, BLOCK)

    def test_local_request_is_not_rerouted(self):
        d = self.policy.evaluate("app", {"TCKN": 1}, "local", LOCATIONS)
        self.assertEqual((d.action, d.target_model), (ALLOW, "local"))

    def test_unscanned_blocked_externally_by_default(self):
        d = self.policy.evaluate("app", {"UNSCANNED": 1}, "external", LOCATIONS)
        self.assertEqual(d.action, BLOCK)

    def test_route_local_without_fallback_blocks(self):
        p = parse_policy({"rules": {"TCKN": {"external": "route_local"}}}, LOCATIONS)
        self.assertEqual(p.evaluate("app", {"TCKN": 1}, "external", LOCATIONS).action, BLOCK)

    def test_invalid_policies(self):
        for raw in ({"rules": {"XYZ": {"external": "mask"}}},
                    {"rules": {"TCKN": {"external": "drop"}}},
                    {"rules": {"TCKN": {"local": "route_local"}}},
                    {"defaults": {"cloud": "mask"}},
                    {"local_fallback_model": "external"},
                    {"min_confidence": 2},
                    {"unknown_key": 1}):
            with self.assertRaises(PolicyError, msg=raw):
                parse_policy(raw, LOCATIONS)


class HotReloadTest(unittest.TestCase):
    def test_reload_and_bad_file_keeps_previous(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "p.toml")
            with open(path, "w") as f:
                f.write('version = "a"\n[rules.IBAN]\nexternal = "mask"\n')
            store = PolicyStore(path, LOCATIONS)
            self.assertEqual(store.get().version, "a")

            time.sleep(0.01)
            with open(path, "w") as f:
                f.write('version = "b"\n[rules.IBAN]\nexternal = "block"\n')
            os.utime(path, ns=(time.time_ns(), time.time_ns() + 1_000_000))
            self.assertEqual(store.get().version, "b")
            self.assertEqual(store.get().evaluate("x", {"IBAN": 1}, "external", LOCATIONS).action, BLOCK)

            with open(path, "w") as f:
                f.write("this is not toml = = =")
            os.utime(path, ns=(time.time_ns(), time.time_ns() + 2_000_000))
            self.assertEqual(store.get().version, "b")
            self.assertIsNotNone(store.last_error)


if __name__ == "__main__":
    unittest.main()
