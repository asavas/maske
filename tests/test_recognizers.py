import random
import unittest

from maske import synthetic
from maske.recognizers import (
    EMAIL, IBAN, PERSON, PHONE, PLATE, TCKN, VKN, detect, iban_is_valid, tckn_is_valid, vkn_is_valid,
)


def types(text, min_score=0.5):
    return [(e.type, e.text) for e in detect(text, min_score=min_score)]


class ChecksumTest(unittest.TestCase):
    def test_tckn(self):
        self.assertTrue(tckn_is_valid("10000000146"))
        self.assertFalse(tckn_is_valid("10000000147"))
        self.assertFalse(tckn_is_valid("00000000146"))  # cannot start with 0
        self.assertFalse(tckn_is_valid("1000000014"))

    def test_iban(self):
        self.assertTrue(iban_is_valid("TR33 0006 1005 1978 6457 8413 26"))
        self.assertTrue(iban_is_valid("tr330006100519786457841326"))
        self.assertFalse(iban_is_valid("TR34 0006 1005 1978 6457 8413 26"))
        self.assertFalse(iban_is_valid("DE89370400440532013000"))

    def test_generators_produce_valid_values(self):
        rng = random.Random(1)
        for _ in range(500):
            self.assertTrue(tckn_is_valid(synthetic.tckn(rng)))
            self.assertTrue(vkn_is_valid(synthetic.vkn(rng)))
            self.assertTrue(iban_is_valid(synthetic.iban(rng, spaced=True)))

    def test_vkn_single_digit_change_is_caught(self):
        rng = random.Random(2)
        for _ in range(200):
            value = synthetic.vkn(rng)
            wrong = value[:9] + str((int(value[9]) + 1) % 10)
            self.assertFalse(vkn_is_valid(wrong))


class DetectTest(unittest.TestCase):
    def test_all_types_in_one_text(self):
        text = ("Ben Ayşe Yılmaz, T.C. kimlik no 10000000146. IBAN TR33 0006 1005 1978 6457 8413 26, "
                "tel 0532 123 45 67, e-posta ayse.yilmaz@ornek.com.tr, aracım 34 ABC 123. Firma VKN 1234567890.")
        found = dict(types(text))
        self.assertEqual(found[TCKN], "10000000146")
        self.assertEqual(found[IBAN], "TR33 0006 1005 1978 6457 8413 26")
        self.assertEqual(found[PHONE], "0532 123 45 67")
        self.assertEqual(found[EMAIL], "ayse.yilmaz@ornek.com.tr")
        self.assertEqual(found[PLATE], "34 ABC 123")
        self.assertEqual(found[PERSON], "Ayşe Yılmaz")
        self.assertEqual(found[VKN], "1234567890")

    def test_invalid_tckn_is_not_detected(self):
        self.assertEqual(types("Numara 10000000147 kayıtlı."), [])

    def test_tckn_inside_longer_number_is_not_detected(self):
        self.assertEqual([t for t in types("Kod 9910000000146 ve 1000000014699") if t[0] == TCKN], [])

    def test_unlabeled_vkn_is_below_default_threshold(self):
        self.assertEqual([t for t in types("Ürün 1234567890 stokta") if t[0] == VKN], [])
        self.assertIn((VKN, "1234567890"), types("Ürün 1234567890 stokta", min_score=0.4))

    def test_phone_formats(self):
        for text in ("+90 532 123 45 67", "0532 123 4567", "(532) 123 45 67", "05321234567", "+905321234567",
                     "0212 555 12 34"):
            self.assertEqual(types(f"Telefon: {text}"), [(PHONE, text)], text)

    def test_serial_number_is_not_a_phone(self):
        self.assertEqual(types("Seri no SN-56426900-88"), [])

    def test_plate_shapes(self):
        self.assertEqual(types("plaka 06 A 1234"), [(PLATE, "06 A 1234")])
        self.assertEqual(types("plaka 34 AB 123"), [(PLATE, "34 AB 123")])
        self.assertEqual(types("plaka 99 AB 123"), [])  # no province 99
        self.assertEqual(types("plaka 06 A 12"), [])  # one letter needs four digits

    def test_person_after_capitalized_word(self):
        self.assertIn((PERSON, "Serkan Korkmaz"), types("Kiracı Serkan Korkmaz (TCKN yok)"))

    def test_person_with_suffix(self):
        self.assertIn((PERSON, "Ayşe Yılmaz"), types("Ayşe Yılmaz'ın dosyası"))

    def test_organization_or_place_is_not_a_person(self):
        for text in ("Deniz Holding'in müdürü", "Mert Grubu ile toplantı", "Deniz Sanayi ve Ticaret Limited Şirketi",
                     "Lale Mahallesi'ndeki şube", "Sayın Mert Holding yetkilisi"):
            with self.subTest(text=text):
                self.assertNotIn(PERSON, [t for t, _ in types(text)])

    def test_full_name_before_organization_word_is_still_masked(self):
        self.assertEqual(types("Ayşe Yılmaz Holding"), [(PERSON, "Ayşe Yılmaz")])
        self.assertEqual(types("Sayın Ayşe Yılmaz Vakfı"), [(PERSON, "Ayşe Yılmaz")])
        self.assertEqual(types("Koray Holding Ayşe Yılmaz"), [(PERSON, "Ayşe Yılmaz")])

    def test_turkish_uppercase_context(self):
        self.assertEqual(detect("KİMLİK NO: 10000000146")[0].score, 0.99)


class SyntheticRecallTest(unittest.TestCase):
    """DESIGN.md success criterion (target): TCKN, VKN, IBAN recall >= 99% on the synthetic set."""

    def test_recall_target(self):
        from maske.evaluate import run

        r = run(n=1000, seed=7)
        for t in ("TCKN", "VKN", "IBAN"):
            self.assertGreaterEqual(r["found"][t] / r["expected"][t], 0.99, t)


if __name__ == "__main__":
    unittest.main()
