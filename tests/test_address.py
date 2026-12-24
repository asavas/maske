import unittest

from maske.recognizers import ADDRESS, detect


def addresses(text, min_score=0.5):
    return [(e.start, e.end, e.text, e.score) for e in detect(text, types=(ADDRESS,), min_score=min_score)]


class AddressPositiveTest(unittest.TestCase):
    def test_mahalle_cadde_no_district_province(self):
        text = "Moda Mah. Bahariye Cd. No: 12 Kadıköy/İstanbul"
        found = addresses(text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], "Moda Mah. Bahariye Cd. No: 12 Kadıköy/İstanbul")
        self.assertEqual(found[0][3], 0.8)  # two street parts + number

    def test_mahalle_sokak_no_daire(self):
        text = "Cumhuriyet Mahallesi 1453. Sokak No:5 D:3"
        found = addresses(text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], "Cumhuriyet Mahallesi 1453. Sokak No:5 D:3")
        self.assertEqual(found[0][3], 0.8)

    def test_bulvar_no_slash_district_province(self):
        text = "Atatürk Blv. No 112/A Çankaya, Ankara"
        found = addresses(text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], "Atatürk Blv. No 112/A Çankaya, Ankara")
        self.assertEqual(found[0][3], 0.7)

    def test_circumflex_letters_and_roman_numerals(self):
        for text in ("Oğuz Mahallesi Zaferân Caddesi No: 20 Çayırova/Kocaeli",
                     "Fatma Mahallesi II. Beyazıt Caddesi No: 3 Etimesgut/Ankara"):
            with self.subTest(text=text):
                self.assertEqual([a[2] for a in addresses(text)], [text])

    def test_sok_no_postal(self):
        text = "Gül Sk. No.7 34710"
        found = addresses(text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], "Gül Sk. No.7")
        self.assertEqual(found[0][3], 0.7)

    def test_street_part_postal_code(self):
        text = "Bahçelievler Mah. 72. Sokak 06420 Çankaya Ankara"
        found = addresses(text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], "Bahçelievler Mah. 72. Sokak 06420 Çankaya Ankara")
        self.assertEqual(found[0][3], 0.8)

    def test_kat_daire(self):
        text = "Ziya Gökalp Cad. No:45 Kat:2 Daire:7"
        found = addresses(text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], "Ziya Gökalp Cad. No:45 Kat:2 Daire:7")

    def test_meydani(self):
        text = "Taksim Meydanı No:1 Beyoğlu İstanbul"
        found = addresses(text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], "Taksim Meydanı No:1 Beyoğlu İstanbul")

    def test_sitesi(self):
        text = "Güneş Sitesi No:8 Kat 3"
        found = addresses(text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], "Güneş Sitesi No:8 Kat 3")

    def test_apartmani(self):
        text = "Yıldız Apartmanı No. 22 D.5 Beşiktaş"
        found = addresses(text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], "Yıldız Apartmanı No. 22 D.5")

    def test_lowercase_marker(self):
        text = "Atatürk caddesi no: 10"
        found = addresses(text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], "Atatürk caddesi no: 10")

    def test_inside_longer_sentence(self):
        text = "Kargo adresi Moda Mah. Bahariye Cd. No: 12 Kadıköy/İstanbul olarak güncellendi."
        found = addresses(text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], "Moda Mah. Bahariye Cd. No: 12 Kadıköy/İstanbul")

    def test_two_addresses_in_one_text(self):
        text = "birincisi Gül Sk. No.7 34710, ikincisi Atatürk Blv. No 112/A."
        found = addresses(text)
        self.assertEqual(len(found), 2)
        self.assertEqual(found[0][2], "Gül Sk. No.7")  # postal code after a number is not part of the span
        self.assertEqual(found[1][2], "Atatürk Blv. No 112/A")

    def test_phone_after_address_not_in_span(self):
        text = "Moda Mah. Bahariye Cd. No: 12 Kadıköy/İstanbul tel 0532 123 45 67"
        found = addresses(text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], "Moda Mah. Bahariye Cd. No: 12 Kadıköy/İstanbul")
        self.assertNotIn("0532", found[0][2])

    def test_no_space_number(self):
        text = "İstiklal Cad. No:1234"
        found = addresses(text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], "İstiklal Cad. No:1234")

    def test_three_word_street(self):
        text = "Küçüksu Çarşı Sokağı No:3 Kadıköy"
        found = addresses(text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], "Küçüksu Çarşı Sokağı No:3")


class AddressNegativeTest(unittest.TestCase):
    def test_no_number_no_address(self):
        self.assertEqual(addresses("Atatürk Caddesi'nde bir kafe"), [])

    def test_street_name_alone(self):
        self.assertEqual(addresses("Atatürk Caddesi"), [])

    def test_city_name_alone(self):
        self.assertEqual(addresses("İstanbul"), [])

    def test_no_not_followed_by_digits(self):
        self.assertEqual(addresses("Moda Mah. Bahariye Cd. No:"), [])

    def test_product_code_too_long(self):
        self.assertEqual(addresses("Ürün kodu No: 12345678901"), [])

    def test_number_without_street(self):
        self.assertEqual(addresses("No: 12 Kadıköy"), [])

    def test_postal_code_without_street(self):
        self.assertEqual(addresses("34710"), [])

    def test_lowercase_street_no_marker(self):
        self.assertEqual(addresses("bahariye caddesi no: 12"), [])

    def test_postal_code_out_of_range(self):
        # 94710 is out of the 01000-81999 range, so it is not taken as a postal code.
        self.assertEqual(addresses("Gül Sk. 94710"), [])

    def test_plain_sentence(self):
        self.assertEqual(addresses("Bugün hava çok güzel ve güneşli."), [])



class AddressPerformanceTest(unittest.TestCase):
    def test_long_marker_only_text_is_linear(self):
        import time
        text = "Abc Def Mah. " * 3200  # about 40k characters, no number part
        start = time.perf_counter()
        addresses(text)
        self.assertLess(time.perf_counter() - start, 1.0)

    def test_long_roman_numeral_text_is_linear(self):
        import time
        text = "II. III. Mah. " * 3000
        start = time.perf_counter()
        addresses(text)
        self.assertLess(time.perf_counter() - start, 1.0)

if __name__ == "__main__":
    unittest.main()