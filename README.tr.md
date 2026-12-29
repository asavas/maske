[English](README.md) · Türkçe

# Maske (MVP)

[![tests](https://github.com/asavas/maske/actions/workflows/tests.yml/badge.svg)](https://github.com/asavas/maske/actions/workflows/tests.yml)

OpenAI-compatible LLM gateway that masks Turkish personal data (TCKN, VKN, IBAN, phone, e-mail, plate, name, address),
routes requests by policy to local or external models and keeps a masked audit log. Python standard library only.
Documentation is in Turkish.

Durum: MVP, yalnız sentetik veriyle denendi · Tasarım: [DESIGN.md](docs/DESIGN.md) · Ölçüm:
[reports/m1-recognizers.md](reports/m1-recognizers.md)

Uygulamalar AI modellerine yalnız Gateway üzerinden erişir. Gateway her istekte:

1. Uygulamayı anahtarından tanır.
2. Türkçe kişisel veriyi bulur: TCKN, VKN, IBAN, telefon, e-posta, plaka, ad-soyad, adres.
3. Politikaya göre karar verir: olduğu gibi gönder, maskele, yerel modele yönlendir ya da engelle.
4. Maskelenen değerleri `<TCKN_1>` gibi yer tutuculara çevirir, yanıtta geri koyar.
5. İsteği kaydeder. Kayıtta içerik her zaman maskelidir ya da hiç tutulmaz.

API, OpenAI uyumludur (`/v1/chat/completions`, `/v1/embeddings`). OpenAI biçiminde konuşan bir uygulama yalnız adresi
ve anahtarı değiştirerek Gateway'e bağlanır.

## Gereksinimler

- Python 3.11 ya da üstü. Çekirdek yalnız standart kütüphaneyi kullanır; kurulacak paket yoktur.
- PostgreSQL kaydı isteğe bağlıdır: yalnız PostgreSQL seçildiğinde `pg8000` gerekir
  (`pip install ".[postgres]"`). Varsayılan SQLite yolu bu paketi yüklemez.
- Claude kullanılacaksa `anthropic` paketi (resmi SDK): `pip install anthropic`.
- OpenTelemetry dışa aktarımı isteğe bağlıdır: `pip install ".[otel]"`.
- Yerel model için Ollama ya da OpenAI uyumlu başka bir sunucu (vLLM gibi).

### OpenTelemetry

`OTEL_EXPORTER_OTLP_ENDPOINT` dışa aktarımı etkinleştirir; `MASKE_OTEL_EXPORTER` `auto`, `json` veya `sdk` olabilir.
Telemetri yalnız üst veri gönderir; istek ve yanıt içeriği göndermez.

## Kurulum

### pip

Depo kökünde çekirdeği kurun; PostgreSQL sürücüsü isteğe bağlıdır:

```bash
pip install .
pip install ".[postgres]"
```

### Docker

0.2.0'dan itibaren her sürümle `ghcr.io/asavas/maske:X.Y.Z` imajı yayımlanır
(linux/amd64; `postgres` ve `otel` ekleriyle). Kendiniz derlemek için Docker
imajını depo kökünde oluşturun. Çalıştırırken `/etc/maske/gateway.toml`
yoluna yapılandırma dosyası bağlayın; PostgreSQL'li hazır demo için Compose'u
kullanın.

```bash
docker build -t maske .
```

### Docker Compose

Mock sağlayıcılar ve PostgreSQL ile çalışan örnek için
[`deploy/compose/README.md`](deploy/compose/README.md) adımlarını izleyin.

### Helm

Kubernetes demo kurulumu:

```bash
helm install maske deploy/helm/maske
```

Üretimde PostgreSQL ve kalıcı depolama yapılandırın; ayrıntılar
[`deploy/helm/maske/README.md`](deploy/helm/maske/README.md) içindedir.

## Hızlı deneme (internetsiz, sahte modellerle)

`config/demo.toml` iki sahte model tanımlar: `yerel` ve `claude`. İkisi de gelen mesajı geri yansıtır, ağa çıkmaz.
Anahtarlar herkese açık demo değerleridir: `demo-app-key`, `demo-hr-key`, `demo-admin-key`.

```bash
python3 -m unittest discover -s tests                 # testler
python3 -m maske serve --config config/demo.toml
```

İkinci bir uçbirimde:

```bash
python3 examples/demo_client.py                       # üç örnek mesaj, iki model
python3 examples/demo_client.py --key demo-hr-key --models claude   # İK uygulaması: TCKN engellenir
```

- Panel: <http://127.0.0.1:8080/admin>. Kullanıcı adı herhangi bir şey, parola `demo-admin-key`.
- Örnek sohbet penceresi (md. 50 bildirimiyle): <http://127.0.0.1:8080/widget/>. Anahtar alanına `demo-app-key`
  yazın.
- Bir metinde ne bulunduğunu görmek için: `python3 -m maske scan "TC 10000000146"`.

## Gerçek kurulum

```bash
cp config/gateway.example.toml config/gateway.toml    # gateway.toml git'e girmez
python3 -m maske keygen                   # uygulama anahtarı: key_sha256'yı [apps.demo]'ya yazın
python3 -m maske keygen --prefix admin    # panel anahtarı: [admin] key_sha256
```

1. Yerel model: `ollama pull <model>` ve `config/gateway.toml` içinde `[models.yerel] upstream_model`. Model seçimi
   açık bir sorudur ([DESIGN.md](docs/DESIGN.md#açık-sorular)). OpenAI uyumlu sağlayıcılarda (`type = "openai_compatible"`) akışlı yanıtlarda token sayımı için `stream_include_usage` varsayılan olarak `true`'dur; eski bir sunucu `stream_options` alanını reddederse `false` yapın.
2. Claude: `pip install anthropic`, ardından `export ANTHROPIC_API_KEY=...`. Anahtar dosyaya yazılmaz.
3. Politika: `config/policy.example.toml` dosyasını kopyalayıp düzenleyin, `[policy] path` ile gösterin.
4. Kontrol ve başlatma:

```bash
python3 -m maske check --config config/gateway.toml
python3 -m maske serve --config config/gateway.toml
```

Sunucu düz HTTP konuşur ve varsayılan olarak yalnız `127.0.0.1`'i dinler. Başka makinelerden erişilecekse önüne TLS
sonlandıran bir ters vekil (nginx, Caddy) konur.

## Uygulamadan kullanım

```bash
curl http://127.0.0.1:8080/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_KEY" \
  -H "X-Gateway-User: ayse.k" \
  -H "Content-Type: application/json" \
  -d '{"model": "claude", "messages": [{"role": "user", "content": "Merhaba"}]}'
```

`model`, yapılandırmadaki model adıdır (`yerel`, `claude`…). Uygulamanın hangi modelleri kullanabileceği
`[apps.<ad>] allowed_models` ile sınırlanır. `X-Gateway-User` isteğe bağlıdır ve kayda yazılır.

Yanıt başlıkları:

| Başlık | Anlamı |
| --- | --- |
| `X-Gateway-Decision` | `allow`, `mask`, `route_local` ya da `block` |
| `X-Gateway-Model` | Yanıtı veren model (yönlendirme olduysa yerel model) |
| `X-Gateway-Entities` | Bulunan veri türleri ve sayıları, ör. `IBAN=1,TCKN=2` |
| `X-Gateway-Request-Id` | Kayıttaki satırın kimliği |
| `X-Gateway-AI-Notice` | `1`: yanıtın başına AI bildirimi eklendi |
| `X-Gateway-Fallback` | Yedek model yanıt verdiyse ilk hedef model |

Engellenen istek `403` ve `"type": "policy_blocked"` döner; model çağrılmaz.

### Model yeniden denemeleri ve yedekler

`[models.<ad>]` içinde `retries` aynı modeldeki ek deneme sayısını (0–5), `retry_backoff_ms` doğrusal beklemeyi,
`fallbacks` ise sırayla kullanılacak model adlarını belirler. 429, sunucu hataları ve bağlantı hataları yeniden denenir;
diğer 4xx hatalarında yedeğe geçilmez. Her yedek kendi `retries` değerini kullanır, ancak yedeklerin `fallbacks`
listeleri zincirlenmez. Yedek aynı `location` ve `kind` değerlerine sahip olmalıdır: KVKK kapsamında veri yerelde
kalacaksa yedek bunu dışarı çıkaramaz; maskeleme kararı da konuma bağlıdır. Akışlı yanıtta ilk parça gönderildikten sonra
hata olursa başka modele geçilmez.

## Politika

Politika TOML dosyasıdır ve dosya her değiştiğinde **yeniden başlatmadan** uygulanır. Bozuk bir dosya reddedilir,
önceki politika geçerli kalır; hata `/healthz` ve panelde görünür. Örnek ve açıklamalar:
[config/policy.example.toml](config/policy.example.toml).

| Kavram | Değerler |
| --- | --- |
| Veri sınıfı | `TCKN`, `VKN`, `IBAN`, `PHONE`, `EMAIL`, `PLATE`, `PERSON`, `ADDRESS`, `UNSCANNED` (görsel ve dosya gibi okunamayan içerik) |
| Model konumu | `local` (kurum içinde), `external` (kurum dışında) |
| Karar | `allow`, `mask`, `route_local` (yalnız dış model için), `block` |

Birden çok veri sınıfı bulunursa en sıkı karar geçerlidir: `block` > `route_local` > `mask` > `allow`. Uygulamaya
özel kurallar `[apps.<ad>.rules.<SINIF>]` ile yazılır.

## Kayıt, panel ve dışa aktarım

- Varsayılan kayıt SQLite dosyasındadır (`[storage] path`). İçerik, politikadan bağımsız olarak bulunan tüm kişisel veriler
  maskelenerek saklanır; `store_content = "none"` ile içerik hiç saklanmaz.
- Saklama süresi `retention_days`. Daha eski satırlar saatte bir ve `purge` komutuyla silinir.
- Panel `/admin`; CSV dışa aktarım `/admin/export.csv?since=2026-11-01` ya da
  `python3 -m maske export --config config/gateway.toml --out kayit.csv`.

PostgreSQL kullanmak için önce isteğe bağlı sürücüyü kurun:

```bash
pip install ".[postgres]"
export MASKE_POSTGRES_DSN='postgresql://user:password@host:5432/dbname?sslmode=verify-full'
```

Yapılandırmada backend'i ve DSN'i taşıyan ortam değişkeninin **adını** belirtin; DSN'i TOML dosyasına koymayın:

```toml
[storage]
backend = "postgres"
dsn_env = "MASKE_POSTGRES_DSN"
retention_days = 90
store_content = "masked"
```

`sslmode` yoksa veya `disable` ise TLS kullanılmaz; `require` sertifikayı doğrulamadan TLS kullanır;
`verify-full` sertifikayı ve sunucu adını doğrular. Kullanıcı adı/paroladaki URL özel karakterlerini yüzde kodlayın.
`pg8000` BSD-3-Clause lisanslıdır; isteğe bağlı bağımlılıkları `scramp` (MIT-0), `asn1crypto` (MIT),
`python-dateutil` (BSD-3-Clause) ve `tzdata` (Apache-2.0) lisanslıdır. SQLite varsayılanında hiçbiri kurulmaz.

## Komutlar

| Komut | Ne yapar? |
| --- | --- |
| `serve --config F` | Gateway'i başlatır |
| `check --config F` | Yapılandırmayı ve politikayı doğrular |
| `keygen [--prefix P]` | Yeni anahtar ve SHA-256 özeti üretir |
| `scan "metin"` | Metinde bulunan kişisel veriyi gösterir |
| `evaluate [--n N] [--seed S] [--out F]` | Sentetik veride yakalama ve yanlış alarm raporu (M1) |
| `export`, `stats`, `purge` | Kayıt dışa aktarımı, özet, eski kayıtların silinmesi |

Komutlar depo kök klasöründen `python3 -m maske <komut>` diye çalıştırılır.

## Başka bir gateway'in önünde

Maske'yi bir AI gateway'in önüne koyabilirsiniz: istemci → Maske (maskeleme) →
gateway → sağlayıcı. Portkey, LiteLLM proxy, agentgateway ve Bifrost için
bağlayıcı örnekleri `examples/connectors/<ad>/`, Maske tarafı örnekleri ise
`config/examples/<ad>.toml` altındadır. Uçtan uca testler konteyner çalışma
ortamı gerektirir:

```bash
MASKE_E2E=1 python3 -m unittest tests.test_connectors -v
```

Testlerde dış sistem olarak kullanılan imajlar Maske'ye dahil değildir:
Portkey MIT, LiteLLM çekirdeği MIT (`enterprise/` ayrı lisanslıdır ve
kullanılmaz), agentgateway ve Bifrost Apache-2.0 lisanslıdır.

## MVP sınırları

- Ad-soyad tespiti sözlüğe dayanır ve zayıftır (düşük güvenle işaretli). Adres tespiti kurala dayanır:
  yalnız cadde, sokak, mahalle gibi bir sözcük ile kapı numarası ya da posta kodu birlikte geçen adresler bulunur.
- Claude sağlayıcısında araç çağrısı (tools) desteklenmez; OpenAI uyumlu sağlayıcılarda araç çağrıları olduğu gibi
  geçer, argümanlardaki kişisel veri maskelenir.
- `temperature` ve `top_p` Claude'a iletilmez (güncel modeller bu parametreleri kabul etmiyor).
- Tek süreç, tek SQLite dosyası; yüksek erişilebilirlik, SSO ve rol yönetimi yoktur (DESIGN.md, kapsam dışı).
- Yer tutucuların model tarafından korunup korunmadığı seçilecek modellerle ölçülmelidir; Gateway `<X_1>`, `[X_1]` ve
  `X_1` biçimlerini geri çevirir.

## Katkı

Şimdilik dışarıdan kod katkısı (pull request) kabul edilmiyor. Hata ve öneriler için issue açabilirsiniz.

External code contributions are not accepted at this time; issues are welcome.

## Lisans

Apache License 2.0. Ayrıntı: [LICENSE](LICENSE).
Compose örneğindeki OpenTelemetry Collector imajı Apache-2.0 lisanslıdır; bu
dış bileşen yalnız Compose örneğinde kullanılır.
