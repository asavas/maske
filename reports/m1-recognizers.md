# Tanıyıcı ölçüm raporu (M1)

Sentetik veri, tohum 42, 2000 senaryo metni, 2000 negatif metin; eşik 0.5. Üretmek için: `python3 -m maske evaluate --n 2000 --seed 42`.

Bu sonuçlar yalnız bu sentetik sete aittir; gerçek metinlerdeki başarıyı göstermez. Tanıyıcılar ve sentetik set aynı ekip tarafından yazıldı: set, tanıyıcıların bilerek desteklediği biçimleri içerir. Bağımsız ya da gerçek bir sette sonuçlar daha düşük çıkabilir.

## Yakalama ve yanlış alarm (senaryolar)

| Tür | Beklenen | Yakalanan | Yakalama oranı | Hedef | Senaryolarda fazladan bulunan |
| --- | ---: | ---: | ---: | --- | ---: |
| TCKN | 1000 | 1000 | 100.00% | ≥ %99 (hedef) | 0 |
| VKN | 750 | 750 | 100.00% | ≥ %99 (hedef) | 0 |
| IBAN | 750 | 750 | 100.00% | ≥ %99 (hedef) | 0 |
| PHONE | 1000 | 1000 | 100.00% | — | 0 |
| EMAIL | 750 | 750 | 100.00% | — | 0 |
| PLATE | 500 | 500 | 100.00% | — | 0 |
| PERSON | 1750 | 1750 | 100.00% | — | 0 |

## Zor durumlar

| Durum | Örnek | Eşik 0,5'te yakalanan | Not |
| --- | ---: | ---: | --- |
| Etiketsiz VKN (yanında "vergi", "VKN" yok) | 200 | 0 (0.00%) | Eşik 0,4'te 173 (86.50%); rastgele 10 haneli sayıların yaklaşık onda biri de geçerli VKN'dir |
| Sabit hat (0 ile başlayan) | 200 | 200 (100.00%) | Öneksiz sabit hat bilerek yakalanmaz |

## Negatif metinler

Kişisel veri içermeyen 2000 metnin 3 tanesinde (0.15%) eşik 0.5'te en az bir alarm oluştu.

| Tür | Alarm veren negatif metin (eşik 0,5) | Eşik 0,4 |
| --- | ---: | ---: |
| TCKN | 2 | 2 |
| VKN | 0 | 16 |
| IBAN | 1 | 1 |
| PHONE | 0 | 18 |
| EMAIL | 0 | 0 |
| PLATE | 0 | 0 |
| PERSON | 0 | 0 |

Negatif sette rastgele 11 haneli takip numaraları (yaklaşık %1'i TCKN kontrol hanesini tutar), rastgele 10 haneli ürün kodları ve rastgele TR + 24 haneli referanslar (yaklaşık %1'i IBAN kontrolünü tutar) bilerek vardır: bunlar kontrol hanesiyle ayırt edilemez.

## Hız

Ortalama metin uzunluğu 156 karakter; tanıma süresi metin başına 0.036 ms (bu makinede, tek iş parçacığı).
