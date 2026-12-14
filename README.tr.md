# zapret-deck

<p align="center">
  <a href="https://deckyloader.ru/">
    <img src="assets/plugin_store.png" alt="Decky Loader Россия" width="180">
    <br>
    <b>Bu eklenti Decky Loader Россия desteğiyle yapılmıştır</b>
  </a>
</p>

[🇺🇸 English](README.md) | [🇷🇺 Русский](README.ru.md) | [🇺🇦 Українська](README.uk.md) | [🇨🇳 简体中文](README.zh-CN.md) | [🇹🇼 繁體中文](README.zh-TW.md) | [🇸🇦 العربية](README.ar.md) | [🇮🇷 فارسی](README.fa.md) | [🇹🇷 Türkçe](README.tr.md)

Steam Deck için `zapret2` (`nfqws2`) Lua stratejilerini kullanarak DPI engellerini (YouTube, Discord vb.) aşmanızı ve otomatik sistem genelinde yönlendirme ile `usque` kullanarak **Cloudflare WARP VPN**'e bağlanmanızı sağlayan bir Decky Loader eklentisi.

![Screenshot](assets/screenshot.png)

## 📋 Özellikler

- **Zapret2 (`nfqws2`) Motoru**: Yalnızca `zapret2` (`nfqws2`) ve Lua çalışma zamanını kullanır; Flowseal `2.0.0` kaynaklı 24 yerleşik strateji (`general`, `general (ALT)`, `general (FAKE TLS AUTO)` vb.) içerir.
- **Tek Tıkla Otomatik Strateji Algılama**: Engellenen hedeflerde TLS 1.2/1.3 ve HTTP/3 (QUIC / `Alt-Svc`) bağlantılarını yerel soketlerle test edip çalışan en iyi stratejiyi seçer.
- **Listeleri ve Stratejileri Güncelleme**: Güncel alan adı/IP listelerini ve `nfqws2` stratejilerini doğrudan `Flowseal/zapret-discord-youtube` üzerinden indirir.
- **Discord Yayın Düzeltmesi (OpenH264)**: Linux Discord istemcileri (Flatpak, Snap, yerel) için SHA-256 doğrulamalı `libopenh264` kütüphanesini kurar.
- **GameFilter UDP Koruması**: Çevrimiçi oyun UDP portlarını (Steam, CS2, Riot, Blizzard vb.) `nftables` üzerinden desync dışında tutar.
- **Entegre Cloudflare WARP VPN**: Otomatik WARP hesabı kaydı ve tam tünel yönlendirmesi (IP adresinizi değiştirir ve tüm ağ engellerini aşar).
- **Masaüstü Modu Sistem Tepsisi**: Steam'i açmadan Zapret/WARP yönetimi ve strateji seçimi için KDE Plasma sistem tepsisi simgesi.
- **Yerel Decky Loader Arayüzü**: Steam Deck Hızlı Erişim Menüsü stiliyle mükemmel uyum sağlayan temiz arayüz.
- **Otomatik Başlatma ve Kalıcılık**: Konsol yeniden başlatıldığında veya oyun/masaüstü modları arasında geçiş yapıldığında hizmet durumunu otomatik olarak geri yükler.
- **Yüksek Hız ve Düşük Kaynak Kullanımı**: `nfqws2` ve `nftables` aracılığıyla çekirdek seviyesinde çalışır, işlemci veya pil ömrüne neredeyse sıfır yük bindirir.

## 📥 Kurulum

1. En son sürümü (`zapret-deck.zip`) [Releases](https://github.com/rosakodu/zapret-deck/releases) sayfasından indirin veya manuel olarak derleyin.
2. ZIP dosyasını Steam Deck cihazınıza kopyalayın.
3. Steam Ayarlarında **Geliştirici Modunu** etkinleştirin, ardından Decky Loader ayarlarında **Developer mode**'u açın ve "Dosyadan eklenti yükle"yi seçin.

## 🚀 Kullanım

1. Steam Deck cihazınızdaki **`...` (Hızlı Erişim)** düğmesine basın ve **Decky Loader** sekmesini açın.
2. **Zapret Deck** eklentisini seçin.
3. **"Stratejiyi Otomatik Algıla"** düğmesine tıklayın:
   - Eklenti bağlantıları test eder ve çalışan bir stratejiyi (ör. `general` veya `general (ALT)`) otomatik olarak seçer.
   - **Zapret** anahtarı aktif hale gelir.
4. Güncel listeler ve `nfqws2` stratejileri için **"Listeleri ve Stratejileri Güncelle"** düğmesini, Discord yayın videosu görünmüyorsa **"Discord Yayınlarını Düzelt (OpenH264)"** düğmesini kullanın.
5. Tam bir VPN'e ihtiyacınız varsa **WARP** anahtarını açın — eklenti otomatik olarak kaydolacak ve trafiğinizi Cloudflare WARP üzerinden yönlendirecektir.

## ⚖️ Lisans

BSD-3-Clause License.
