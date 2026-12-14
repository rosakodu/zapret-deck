# zapret-deck

<p align="center">
  <a href="https://deckyloader.ru/">
    <img src="assets/plugin_store.png" alt="Decky Loader Россия" width="180">
    <br>
    <b>تم تطوير هذه الإضافة بدعم من Decky Loader Россия</b>
  </a>
</p>

[🇺🇸 English](README.md) | [🇷🇺 Русский](README.ru.md) | [🇺🇦 Українська](README.uk.md) | [🇨🇳 简体中文](README.zh-CN.md) | [🇹🇼 繁體中文](README.zh-TW.md) | [🇸🇦 العربية](README.ar.md) | [🇮🇷 فارسی](README.fa.md) | [🇹🇷 Türkçe](README.tr.md)

إضافة لـ Decky Loader على Steam Deck تتيح لك تجاوز فحص الحزم العميق DPI (مثل YouTube و Discord) باستخدام محرك `zapret2` (`nfqws2`) واستراتيجيات Lua، والاتصال بـ **Cloudflare WARP VPN** عبر `usque` بالتوجيه الشامل التلقائي.

![Screenshot](assets/screenshot.png)

## 📋 المميزات الرئيسية

- **محرك Zapret2 (`nfqws2`)**: يعتمد حصريًا على `zapret2` (`nfqws2`) وبيئة Lua مع 24 استراتيجية مدمجة من Flowseal `2.0.0` (مثل `general` و`general (ALT)` و`general (FAKE TLS AUTO)`).
- **الكشف التلقائي عن الاستراتيجية بنقرة واحدة**: يختبر TLS 1.2/1.3 وHTTP/3 (QUIC / `Alt-Svc`) عبر المقابس ويختار أنسب استراتيجية تلقائيًا.
- **تحديث القوائم والاستراتيجيات**: تنزيل أحدث قوائم النطاقات/IP واستراتيجيات `nfqws2` مباشرة من `Flowseal/zapret-discord-youtube`.
- **إصلاح بث Discord (OpenH264)**: تثبيت مكتبة `libopenh264` المتحقق منها عبر SHA-256 لعملاء Discord على Linux.
- **حماية GameFilter UDP**: استثناء منافذ ألعاب الشبكة (Steam وCS2 وRiot وBlizzard وغيرها) عبر `nftables`.
- **دمج Cloudflare WARP VPN**: تسجيل تلقائي لحساب WARP وتوجيه شامل للشبكة (تغيير IP وتجاوز جميع الحظر).
- **أيقونة شريط المهام لوضع سطح المكتب**: إدارة Zapret وWARP وتبديل الاستراتيجيات مباشرة من سطح مكتب KDE Plasma.
- **واجهة Decky Loader أصلية**: تصميم نظيف ومتناسق تمامًا مع قائمة Steam Deck.
- **التشغيل التلقائي واستعادة الحالة**: استعادة حالة الخدمة تلقائيًا بعد إعادة تشغيل الجهاز أو التنقل بين الأوضاع.
- **سرعة عالية واستهلاك منخفض**: يعمل على مستوى النواة عبر `nfqws2` و `nftables` بدون استهلاك للمؤشر أو البطارية.

## 📥 التثبيت

1. قم بتنزيل أحدث إصدار (`zapret-deck.zip`) من صفحة [Releases](https://github.com/rosakodu/zapret-deck/releases) أو قم بتجميعه يدويًا.
2. انسخ ملف ZIP إلى جهاز Steam Deck الخاص بك.
3. قم بتمكين **وضع المطور (Developer Mode)** في إعدادات Steam، ثم في إعدادات Decky Loader قم بتمكين **Developer mode** واختر "تثبيت الإضافة من ملف".

## 🚀 كيفية الاستخدام

1. اضغط على زر **`...` (الوصول السريع)** على جهاز Steam Deck وافتح تبويب **Decky Loader**.
2. حدد إضافة **Zapret Deck**.
3. انقر على **"الكشف التلقائي عن الاستراتيجية"**:
   - ستقوم الإضافة بفحص الاتصال واختيار الاستراتيجية المتاحة تلقائيًا (مثل `general` أو `general (ALT)`).
   - سيصبح مفتاح **Zapret** مفعلاً.
4. يمكنك الضغط على **"تحديث القوائم والاستراتيجيات"** للحصول على أحدث القوائم واستراتيجيات `nfqws2`، أو **"إصلاح بث Discord (OpenH264)"** عند الحاجة.
5. إذا كنت بحاجة إلى VPN كامل، قم بتشغيل مفتاح **WARP** — ستسجل الإضافة تلقائيًا وتوجه جميع بياناتك عبر شبكة Cloudflare WARP.

## ⚖️ الترخيص

BSD-3-Clause License.
