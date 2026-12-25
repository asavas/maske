# Maske: MVP tasarımı

Durum: MVP; sentetik veriyle sınandı · Kurulum: [README.tr.md](../README.tr.md)

## Hedef

Uygulamalar AI modellerine yalnızca Gateway üzerinden erişir. Gateway kişisel veriyi maskeler, isteği politikaya
göre doğru modele yönlendirir ya da engeller ve her isteği kaydeder. MVP sentetik veriyle çalışır.

## Akış

```text
 Uygulama ──(OpenAI uyumlu istek, uygulama anahtarı)──▶ Gateway
   1. Kimlik: uygulama anahtarı → uygulama, kullanıcı, politika
   2. Tespit: Türkçe kişisel veri tanıyıcıları → bulunan varlıklar ve veri sınıfı
   3. Politika: veri sınıfı + hedef model → izin ver / maskele / yerel modele yönlendir / engelle
   4. Maskeleme: varlıklar yer tutucuya çevrilir (<TCKN_1>), eşleşme tablosu bellekte tutulur
   5. Yönlendirme: yerel model ya da dış model
   6. Geri çevirme: yanıttaki yer tutucular gerçek değerlere döner (politika izin veriyorsa)
   7. Kayıt: istek, yanıt (maskeli), karar, model, süre, token sayısı
 Gateway ──(yanıt)──▶ Uygulama
```

Kodda karşılığı: `maske/core.py` (akış), `recognizers.py` (2), `policy.py` (3), `masking.py` (4, 6),
`providers.py` (5), `storage.py` (7), `server.py` (HTTP, panel).

İsteğe bağlı uzantılar, TOML'de sıralı modüller olarak yüklenir; `authenticate` uygulamayı bulabilir, `before_request` sağlayıcıya gidecek isteği yalnızca içerik taşımayan bağlamla reddedebilir, `after_request` saklanan kaydı gözlemleyebilir ve `close` kaynakları kapatabilir. Kimlik doğrulama ve istek öncesi kancalardaki hatalar isteği kapalı biçimde reddeder; diğer kanca hataları yanıtı etkilemez.

## MVP bileşenleri

| Bileşen | MVP'de ne var? | Durum |
| --- | --- | --- |
| API | OpenAI uyumlu `/v1/chat/completions` ve `/v1/embeddings`; akışlı yanıt | Var |
| Kimlik | Uygulama başına anahtar (yapılandırmada yalnız SHA-256 özeti); kullanıcı kimliği `X-Gateway-User` başlığıyla | Var |
| Tanıyıcılar | TCKN (11 hane, kontrol haneleri), VKN (10 hane, kontrol hanesi), TR IBAN (MOD-97), telefon (+90, 0090, 0 ve öneksiz cep biçimleri), e-posta, araç plakası, ad-soyad | Var; ad-soyad sözlük tabanlı ve düşük güvenli (model tabanlı değil) |
| Politika | Veri sınıfı × model konumu → karar; uygulamaya özel kurallar; yeniden başlatmadan yükleme | Var; dosya biçimi YAML yerine TOML (bkz. Kararlar) |
| Maskeleme | Geri çevrilebilir yer tutucular; aynı değer aynı yer tutucu; eşleşme tablosu istek bitince silinir; akışta bölünen yer tutucular da geri çevrilir | Var |
| Yönlendirme | Yerel model (Ollama, OpenAI uyumlu API) ve dış sağlayıcı (Claude, resmi SDK ile; ya da OpenAI uyumlu herhangi bir servis) | Var |
| Kayıt | İlişkisel veritabanı; maskeli içerik; saklama süresi; CSV dışa aktarım | Var; varsayılan SQLite, isteğe bağlı PostgreSQL |
| md. 50 | Sohbet penceresi için "AI asistanı" etiketi ve ilk mesaj metni (TR, EN); politikada açıksa ilk yanıta bildirim | Var; metinler hukukçu kontrolü bekliyor |
| Panel | İstek sayısı, engellenen istek, model dağılımı, bulunan kişisel veri türleri, uygulamalar, gecikme | Var (`/admin`) |

OpenAI uyumlu sağlayıcılarda isteğe bağlı iki tablo vardır: `headers` sabit başlık değerleri, `headers_env` ise başlık adı → ortam değişkeni adı eşlemesi (sırlar yalnız buradan gelir). Ortam değişkeni her istekte okunur; boşsa başlık gönderilmez. Ek başlıklar standart `Authorization` başlığından sonra eklenir ve onu geçersiz kılabilir. Portkey önünde kullanımda sağlayıcı anahtarı `api_key_env` ile, Portkey anahtarı `headers_env` içinde `x-portkey-api-key` ile verilir. `Content-Type`, `Content-Length`, `Host`, `Accept` ve `Transfer-Encoding` ayarlanamaz. Başlık değerleri log, istek kaydı ve panele yazılmaz; upstream hata metnindeki gizli değerler `[redacted]` ile değiştirilir.

### Model yeniden denemeleri ve yedekler

Model başına `retries` (0–5), `retry_backoff_ms` ve sıralı `fallbacks` tanımlanabilir. 429, sunucu ve bağlantı hataları
yeniden denenir; diğer 4xx hataları yeniden denenmez ve yedeğe geçiş başlatmaz. Her yedek kendi yeniden deneme sayısını
kullanır, fakat kendi yedek listesi zincire eklenmez. Yedek aynı `location` ve `kind` değerlerine sahip olmalıdır:
KVKK gereği verinin yerelde kalması kararı yedekle aşılamaz; maskeleme kararı da konuma göre verilir. Akışlı yanıtta
ilk parça gönderildikten sonra hata oluşursa istek başka modele taşınmaz.

## Teknik tercihler


| Konu | Önceki öneri | Karar | Gerekçe | Geri dönüş yolu |
| --- | --- | --- | --- | --- |
| Proxy çekirdeği | A: açık kaynak LLM proxy'si (ör. LiteLLM) | **B: kendi ince servisimiz**, Python standart kütüphanesiyle | MVP'de iki sağlayıcı türü yetiyor (OpenAI uyumlu ve Claude); üçüncü taraf çekirdek, bağımlılık zinciri ve tedarik zinciri riski getirir; bağımlılıksız çekirdek internetsiz kuruluma kolay taşınır | Sağlayıcılar `providers.py`'de tek arayüzün arkasında; bir proxy kütüphanesi bu arayüzün arkasına yeni bir sağlayıcı türü olarak eklenebilir |
| Kişisel veri tespiti | A: Presidio çatısı ve Türkçe tanıyıcılar | **B: yalnız kendi tanıyıcılarımız** | Presidio, ad ve adres için ağır bir NLP modeli ister; MVP'de ad-soyad zaten düşük güvenle işaretli. Türkçe kontrol haneli tanıyıcılar bizim farkımız ve Presidio'suz da çalışıyor | `recognizers.detect()` tek giriş noktası; model tabanlı ad/adres tanıyıcısı aynı `Entity` biçimiyle eklenir |
| Yerel model sunumu | MVP'de Ollama | **Ollama**, OpenAI uyumlu API üzerinden | Kod bağımlılığı yok: Gateway Ollama'yla HTTP üzerinden konuşur. Aynı sağlayıcı vLLM için de çalışır | — |
| Veritabanı | PostgreSQL | **Varsayılan SQLite, isteğe bağlı PostgreSQL** | SQLite kurulum adımı gerektirmez; PostgreSQL seçilirse sürücü yalnız o zaman yüklenir. İki backend ortak kayıt ve dışa aktarım davranışını kullanır | `storage.py` içindeki backend seçimi |
| Politika dosyası | YAML | **TOML** | Python 3.11+ TOML okuyucuyu standart kütüphanede taşıyor; YAML için ek paket gerekirdi | `policy.py` içindeki `load_policy` |
| HTTP sunucusu | (belirtilmemiş) | Standart kütüphane `ThreadingHTTPServer` | Bağımlılıksız; MVP yükü için yeterli | Üretimde TLS ters vekilinin arkasında çalışır; yük artarsa ASGI sunucusuna taşınır |

## Bağımlılıklar

| Bağımlılık | Zorunlu mu? | Lisans | Neden | Alternatifler |
| --- | --- | --- | --- | --- |
| Python ≥ 3.11 | Evet | PSF | `tomllib` 3.11'de geldi; testler 3.11, 3.13 ve 3.14'te geçti | — |
| `anthropic` (resmi Python SDK) | Yalnız Claude sağlayıcısı tanımlıysa; kod onu yalnız o zaman yükler | Apache-2.0 (paket üst verisi, 2.12.0 sürümünde kontrol edildi) | Claude API'si için Anthropic'in resmi istemcisi; yeniden deneme, hata türleri ve akış ayrıştırmasını o sağlar | Ham HTTP (urllib): bağımlılık olmazdı ama API değişikliklerini elle izlemek gerekirdi |
| `pg8000` | Yalnız `[storage] backend = "postgres"` ise; `pip install pg8000` | BSD-3-Clause; bağımlılıkları: `scramp` (MIT-0), `asn1crypto` (MIT), `python-dateutil` (BSD-3-Clause), `tzdata` (Apache-2.0) | Saf Python PostgreSQL sürücüsü; SQLite varsayılanında kurulmaz | SQLite |
| Ollama (harici sunucu, kod bağımlılığı değil) | Yerel model için önerilen | MIT (Arch paketi 0.40.7 lisans dosyası) | Kolay kurulum | vLLM (internetsiz kurulum için önerilen), llama.cpp sunucusu |

PostgreSQL için DSN, `[storage].dsn_env` ile belirtilen ortam değişkeninden okunur; DSN yapılandırma dosyasına
yazılmaz. `sslmode` yoksa veya `disable` ise TLS kullanılmaz; `require` sertifikayı doğrulamadan TLS kullanır;
`verify-full` sertifikayı ve sunucu adını doğrular. Testler ve örnek istemci yalnız standart kütüphaneyi kullanır.

## Kapsam dışı (MVP)

SSO, ayrıntılı rol yönetimi, çok kiracılı SaaS, ajan iş akışları, bütçe ve kota yönetimi, yüksek erişilebilirlik.
Ek olarak MVP'de: model tabanlı adres tespiti (kurala dayalı `ADDRESS` 0.2.0'da eklendi), Claude sağlayıcısında araç çağrısı (tools), görsel ve dosya içeriğinin taranması
(bunlar `UNSCANNED` sınıfına girer ve varsayılan politikada dış modele gönderilmez).

## Test verisi

- Sentetik Türkçe kişisel veri üreteci (`synthetic.py`): kontrol hanesi geçerli sahte TCKN, VKN ve IBAN; telefon, plaka,
  ad-soyad, e-posta
- Sentetik senaryolar: müşteri hizmetleri sohbeti, İK yazışması, sipariş e-postası, sözleşme özeti
- Negatif örnekler: kontrol hanesi tutmayan 11 haneli sayılar, rastgele 11 ve 10 haneli takip ve ürün kodları, seri
  numaraları, tarih ve tutar biçimleri, rastgele TR + 24 hane referanslar
- Zor durumlar ayrı raporlanır: etiketsiz VKN, sabit hat telefonu

## Başarı ölçütleri (hedef) ve sonuçlar

Sonuçlar sentetik veridir (2026-11-21, bu geliştirme makinesi). Tanıyıcılar ve sentetik set aynı ekip tarafından
yazıldı; gerçek metinlerdeki başarıyı göstermez.

| Hedef | Sonuç | Nasıl ölçüldü |
| --- | --- | --- |
| TCKN, VKN ve IBAN yakalama oranı sentetik sette en az %99; yanlış alarm oranı ölçülür ve raporlanır | 2000 senaryoda üçü de %100. Etiketsiz VKN eşik 0,5'te yakalanmaz (bilerek; eşik 0,4'te %86,5). 2000 negatif metnin 3'ünde alarm (%0,15) | [reports/m1-recognizers.md](../reports/m1-recognizers.md); otomatik test `test_recognizers.SyntheticRecallTest` |
| Maskeleme açıkken dış modele giden hiçbir istekte geçerli TCKN bulunmaz | 400 senaryo isteğinde dış modele giden gövdelerde geçerli TCKN yok | `test_targets.NoTcknLeaksTest`: tanıyıcıdan bağımsız, her 11 haneli diziyi kontrol hanesiyle tarar |
| Gateway'in eklediği gecikme medyanda 100 ms altında (model çağrısı hariç) | Medyan 0,4 ms, en çok 0,7 ms (200 istek, sahte model) | `test_targets.LatencyTest` |
| Politika değişikliği yeniden başlatmadan uygulanır | Geçti; bozuk dosyada önceki politika geçerli kalır | `test_targets.LatencyTest.test_policy_change_without_restart`, `test_masking_policy.HotReloadTest` |

## Kilometre taşları

| # | İçerik | Bitti sayılır | Durum (2026-11-21) |
| --- | --- | --- | --- |
| M1 | Türkçe tanıyıcılar ve sentetik veri üreteci; birim testleri | Yakalama ve yanlış alarm raporu üretilir | Bitti: `evaluate` komutu ve [rapor](../reports/m1-recognizers.md) |
| M2 | Proxy, kimlik, yönlendirme (bir yerel, bir dış model), kayıt | Örnek uygulama Gateway üzerinden iki modele de çalışır | Bitti, bir sınırla: `examples/demo_client.py` gerçek yerel modelle (Ollama, `qwen2.5:0.5b`, yalnız bağlantı denemesi için seçildi) ve akışlı yanıtla çalıştı. Claude sağlayıcısı resmi SDK'yla, Messages API'sini taklit eden yerel bir test sunucusuna karşı sınandı; **gerçek Claude API'sine istek atılmadı** (ücretli) |
| M3 | Politika ve maskeleme/geri çevirme; md. 50 bildirimi | Politika testleri geçer; TCKN dışarı çıkmaz | Bitti |
| M4 | Panel, dışa aktarım, kurulum belgesi | Temiz bir makinede belgedeki adımlarla kurulur | Bitti, bir sınırla: README adımları boş ortam değişkenleriyle, temiz bir kopyada ve Python 3.11'le uygulandı; ayrı bir makinede denenmedi |

Testler: `cd gateway && python3 -m unittest discover -s tests` (54 test; `anthropic` kurulu değilse 3 test atlanır).

## Açık sorular

- [x] Kayıtlarda kişisel veri: MVP'de **yalnız maskeli** içerik ya da hiç içerik (`store_content = "none"`). Kayıt
      maskelemesi politikadan bağımsızdır ve trafikten daha sıkıdır (eşik 0,4). Şifreli özgün içerik saklama bir
      müşteri ihtiyacı doğarsa ve hukukçu onaylarsa eklenir.
- [ ] Ad-soyad tespiti için hangi model; Türkçe ad listeleri ve lisansları. MVP'de elle derlenmiş küçük bir ad
      listesi kullanılıyor (`names.py`); yakalama oranı yalnız bu listedeki adlar için anlamlı.
- [ ] Hangi dış sağlayıcı ilk sırada; sağlayıcının veri saklama koşulları. Kod hem Claude'u (resmi SDK) hem OpenAI
      uyumlu servisleri destekliyor; örnek yapılandırmada `claude-opus-5-5` ve sunucu taraflı ret yedeği
      (`fallbacks = "default"`) açık.
- [ ] Yerel model seçimi: Türkçe kalitesi ve donanım. Denenen `qwen2.5:0.5b` yalnız bağlantı içindi; Türkçe yanıtları
      kullanılamaz düzeydeydi.
- [ ] Modeller yer tutucuları koruyor mu? Seçilecek yerel ve dış modellerle ölçülmeli (Gateway `<X_1>`, `[X_1]` ve
      `X_1` biçimlerini geri çeviriyor ve modele yer tutucuları koruması için sistem mesajı ekliyor).
- [ ] md. 50 bildirim metinleri ([notice.py](../maske/notice.py)) hukukçu kontrolü.
- [ ] Etiketsiz VKN ve öneksiz 10 haneli cep numarası ayırt edilemiyor; varsayılan eşikte maskelenmiyor. Müşteri
      verisine göre eşik seçilmeli.
