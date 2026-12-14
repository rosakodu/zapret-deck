# zapret-deck

<p align="center">
  <a href="https://deckyloader.ru/">
    <img src="assets/plugin_store.png" alt="Decky Loader Россия" width="180">
    <br>
    <b>این پلاگین با پشتیبانی Decky Loader Россия ساخته شده است</b>
  </a>
</p>

[🇺🇸 English](README.md) | [🇷🇺 Русский](README.ru.md) | [🇺🇦 Українська](README.uk.md) | [🇨🇳 简体中文](README.zh-CN.md) | [🇹🇼 繁體中文](README.zh-TW.md) | [🇸🇦 العربية](README.ar.md) | [🇮🇷 فارسی](README.fa.md) | [🇹🇷 Türkçe](README.tr.md)

یک پلاگین برای Decky Loader در Steam Deck که به شما امکان دور زدن فیلترینگ DPI (یوتیوب، دیسکورد و غیره) با موتور `zapret2` (`nfqws2`) و استراتژی‌های Lua و اتصال به **Cloudflare WARP VPN** با `usque` و مسیریابی کامل شبکه را می‌دهد.

![Screenshot](assets/screenshot.png)

## 📋 ویژگی‌های اصلی

- **موتور Zapret2 (`nfqws2`)**: به‌طور انحصاری از `zapret2` (`nfqws2`) و محیط Lua با ۲۴ استراتژی آماده از Flowseal `2.0.0` (مانند `general`، `general (ALT)`، `general (FAKE TLS AUTO)`) استفاده می‌کند.
- **تشخیص خودکار استراتژی با یک کلیک**: تست بومی سوکت برای TLS 1.2/1.3 و HTTP/3 (QUIC / `Alt-Svc`) جهت انتخاب خودکار بهترین استراتژی.
- **بروزرسانی لیست‌ها و استراتژی‌ها**: دریافت آخرین لیست دامنه‌ها/IP و استراتژی‌های `nfqws2` مستقیماً از `Flowseal/zapret-discord-youtube`.
- **رفع مشکل استریم Discord (OpenH264)**: نصب کتابخانه تاییدشده با SHA-256 (`libopenh264`) برای کلاینت‌های Discord در لینوکس.
- **محافظت GameFilter UDP**: مستثنی کردن پورت‌های UDP بازی‌های آنلاین (Steam، CS2، Riot، Blizzard و غیره) از طریق `nftables`.
- **VPN داخلی Cloudflare WARP**: ساخت خودکار اکانت WARP و مسیریابی کامل ترافیک (تغییر IP و دور زدن تمامی محدودیت‌ها).
- **آیکون سیستم تری (حالت دسکتاپ)**: مدیریت Zapret و WARP مستقیماً از دسکتاپ KDE Plasma بدون نیاز به باز کردن Steam.
- **رابط کاربری بومی Decky Loader**: طراحی زیبا و کاملاً هماهنگ با منوی دسترسی سریع Steam Deck.
- **شروع خودکار و حفظ تنظیمات**: بازیابی خودکار وضعیت سرویس پس از ریستارت یا تغییر حالت بازی/دسکتاپ.
- **سرعت بالا و مصرف بهینه**: اجرا در سطح هسته از طریق `nfqws2` و `nftables` بدون فشار بر پردازنده و باتری.

## 📥 نصب

1. آخرین نسخه (`zapret-deck.zip`) را از صفحه [Releases](https://github.com/rosakodu/zapret-deck/releases) دانلود کنید یا آن را به صورت دستی بسازید.
2. فایل ZIP را به Steam Deck خود منتقل کنید.
3. **حالت توسعه‌دهنده (Developer Mode)** را در تنظیمات Steam فعال کنید، سپس در تنظیمات Decky Loader گزینه **Developer mode** را فعال کرده و "Install plugin from file" را انتخاب کنید.

## 🚀 نحوه استفاده

1. دکمه **`...` (دسترسی سریع)** را در Steam Deck فشار داده و زبانه **Decky Loader** را باز کنید.
2. پلاگین **Zapret Deck** را انتخاب کنید.
3. روی **"تشخیص خودکار استراتژی"** کلیک کنید:
   - پلاگین اتصال را بررسی کرده و استراتژی فعال را انتخاب می‌کند (مانند `general` یا `general (ALT)`).
   - کلید **Zapret** فعال خواهد شد.
4. در صورت نیاز، روی **"بروزرسانی لیست‌ها و استراتژی‌ها"** یا **"رفع مشکل استریم Discord (OpenH264)"** کلیک کنید.
5. اگر به VPN کامل نیاز دارید، کلید **WARP** را روشن کنید — پلاگین به طور خودکار اکانت را ثبت کرده و ترافیک را از شبکه Cloudflare WARP عبور می‌دهد.

## ⚖️ مجوز

BSD-3-Clause License.
