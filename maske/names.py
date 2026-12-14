"""Common Turkish first names and surnames.

Compiled by hand for this project from general knowledge; no external list or dataset
was copied. Used by the PERSON recognizer (first names) and by the synthetic data
generator (both lists). Coverage is deliberately small: PERSON detection is a
low-confidence, dictionary-based placeholder until a model-based recognizer is chosen
(see DESIGN.md, open questions).
"""

FIRST_NAMES = frozenset(
    """
    Ahmet Mehmet Mustafa Ali Hüseyin Hasan İbrahim İsmail Osman Yusuf Murat Ömer Ramazan
    Halil Süleyman Abdullah Mahmut Recep Salih Fatih Kadir Emre Hakan Burak Serkan Kemal
    Orhan Erkan Cem Can Mert Deniz Onur Tolga Volkan Selim Kerem Kaan Barış Uğur Gökhan
    Tuncay Levent Sinan Yasin Furkan Enes Eren Emir Arda Berk Batuhan Oğuz Umut Cengiz
    Erdem Serdar Engin Tamer Taner Bülent Ercan Kenan Metin Nihat Rıza Sedat Tarık Yavuz
    Zeki Fikret Necati Selçuk Alper Anıl Bora Doruk Efe Ege Görkem İlker Koray Okan Ozan
    Fatma Ayşe Emine Hatice Zeynep Elif Meryem Şerife Sultan Zehra Hanife Merve Esra Özlem
    Yasemin Hülya Leyla Derya Ebru Gül Gülsüm Songül Sevgi Seda Selin Burcu Büşra Canan
    Ceren Dilek Duygu Ece Eda Ela Elçin Esin Feride Filiz Gamze Gizem Gonca Hande Hilal
    İrem Kübra Melek Melike Nazlı Nur Nurcan Pınar Rabia Sibel Sinem Tuba Tuğba Yeşim
    Aslı Aylin Ayten Belgin Berna Beyza Cansu Damla Demet Dilara Ezgi Funda İpek Lale
    Meltem Mine Nesrin Nilay Oya Özge Şule Tülay Ümran Yıldız Zerrin Sevim Nermin Asiye
    """.split()
)

SURNAMES = (
    """
    Yılmaz Kaya Demir Şahin Çelik Yıldız Yıldırım Öztürk Aydın Özdemir Arslan Doğan Kılıç
    Aslan Çetin Kara Koç Kurt Özkan Şimşek Polat Özcan Korkmaz Çakır Erdoğan Yavuz Can
    Acar Şen Aktaş Güler Yalçın Güneş Bozkurt Bulut Keskin Ünal Turan Gül Özer Işık Kaplan
    Avcı Sarı Tekin Taş Köse Yüksel Ateş Aksoy Uçar Kaymaz Karaca Duman Erdem Tunç Soylu
    Bayram Akın Altun Sönmez Toprak Eren Uysal Başaran Ekinci Coşkun Çiftçi Karakaya
    """.split()
)
