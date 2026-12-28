# Akıllı Su Simülasyonu

Su kaçağını bulan ve pompayı durduran sistemin tarayıcıda çalışan simülasyonu. Pompa, depo, musluk, kaçak musluğu
ve sensörler sanaldır; gerçek kart olmadan sistem denenebilir.

![Simülasyon ekranı](ekran.png)

**In English:** a browser simulation of a system that detects water leaks and stops the pump. Install Python 3.10 or
newer, choose **Code > Download ZIP**, unpack it and double-click `Baslat.bat` (Windows) or `Baslat.command` (Mac).
The page has an **English** button.

## Neler yapar?

- Musluğu ve kaçağı açıp kapatır, akış, basınç ve depo ağırlığını canlı gösterir.
- Kaçağı eksik sudan bulur: pompanın bastığı su ile sensörlerin ölçtüğü suyu karşılaştırır. Büyük kaçakta pompayı durdurur.
- Sensör arızalarını dener: basınç sensörü, terazi, pompa.
- Kaçak bulma ve yanlış alarm oranını otomatik testle ölçer.
- İstenirse verileri web sitesine gönderir; pompa siteden de durdurulabilir.
- Türkçe ve İngilizce.

## Çalıştırma

1. Bilgisayarda [Python](https://www.python.org/downloads/) 3.10 veya üstü olsun.
2. Bu sayfada yeşil **Code** düğmesi, sonra **Download ZIP**. İnen dosyayı aç.
3. **Windows:** `Baslat.bat` dosyasına çift tıkla. **Mac:** `Baslat.command` dosyasına çift tıkla.

İlk açılışta gerekli paketler kurulur (internet gerekir). Tarayıcı kendiliğinden açılır; açılmazsa
http://localhost:5070/duzenek adresine git. Hesap veya şifre gerekmez.

Çift tıklama çalışmazsa klasörde bir terminal aç:

```bash
# Mac / Linux
python3 -m venv .venv
./.venv/bin/pip install -r sunucu/requirements.txt
./.venv/bin/python demo.py
```

```bat
:: Windows
py -3 -m venv .venv
.venv\Scripts\python -m pip install -r sunucu\requirements.txt
.venv\Scripts\python demo.py
```

## Kısa gösteri

1. **Hazırla ve başlat**, 10 saniye bekle: su dolaşır.
2. Musluk **Yarım**, sonra **Kapalı**: normal kullanım, uyarı gelmez.
3. Kaçak **Büyük**: 5-15 saniyede kaçak bulunur, pompa durur.

## Verileri web sitesinde görmek

Sayfadaki "Sitede kendi hesabında gör" kutusundan [sitedeki](https://smart-water-conservation-system.onrender.com)
hesabınla bağlan. Şifre kaydedilmez. Sanal cihazın anahtarı yalnızca bilgisayarındaki `.site_baglantisi.json`
dosyasında durur; bu dosyayı paylaşma.

## Dosyalar

| Dosya | Ne işe yarar |
|---|---|
| `demo.py` | Simülasyonu çalıştırır |
| `duzenek.html` | Ekran |
| `siteye_bagla.py` | Web sitesi bağlantısı |
| `new_rules.py` | Yanlış alarmları azaltan alarm kuralları |
| `kpi_test.py` | Otomatik testler (`--extra`: zor durumlar) |
| `sunucu/` | Sunucu kodu ve ESP32 fizik modeli |

## Test sonuçları

Simülasyon sonuçlarıdır, gerçek düzeneğin ölçümü değildir.

| | Doğru karar | Yanlış alarm |
|---|---|---|
| Normal durumlar | %100 | %0 |
| Zor durumlar | yaklaşık %90 | yaklaşık %12-16 |

Bilinen sınır: musluk uzun süre çok az açık kalırsa sensör akışı ölçemez ve sistem bunu kaçak sanabilir.

## Emeği geçenler

Simülasyon: Teoman Dakoğlu. `sunucu/` klasörü, İstanbul Okan Üniversitesi P04 Smart Water Conservation System
ekibinin ortak kodudur (sürüm b431d68) ve değiştirilmeden kullanılır.
