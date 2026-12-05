# AWG Router Extended

[English](README.md) · [Русский](README.ru.md) · [中文](README.zh.md) · فارسی

AWG Router Extended پنل خودمیزبان AmneziaWG برای چند گروه مدیریتی است. این پروژه را [ipanagushin](https://github.com/ipanagushin) نگهداری می‌کند و بر پایهٔ [AWG Router نسخهٔ 1.24.0 از r-slashslash](https://github.com/r-slashslash/AWG-Router/releases/tag/v1.24.0) ساخته شده است.

- مدیر سیستم نصب و مجموعهٔ خروجی‌های مشترک را مدیریت می‌کند. مدیر هر گروه به کلاینت‌ها و خروجی‌های همان گروه دسترسی دارد.
- کلاینت‌ها ابتدا از خروجی‌های گروه خود استفاده می‌کنند و طبق تنظیمات می‌توانند از مجموعهٔ مشترک استفاده کنند. آمار ترافیک، اوج سرعت و گزارش جابه‌جایی خروجی در پنل در دسترس است.
- مدیر گروه می‌تواند خروجی واگذارشده را مدیریت کند و در بخش «امنیت» با تأیید گذرواژهٔ فعلی، گذرواژهٔ خود را تغییر دهد.
- فهرست کلاینت‌ها به‌طور پیش‌فرض بر اساس نام مرتب می‌شود. مرتب‌سازی بر اساس فعالیت، خروجی و ترافیک ماهانه نیز در دسترس است. پنل در تلفن همراه منوی مرتب‌سازی و نوار پیمایش پایین دارد و از فارسی، انگلیسی، روسی و چینی پشتیبانی می‌کند.

![نمای کلی گروه](docs/screenshots/overview.png)

پس از انتشار نخستین نسخهٔ Extended می‌توانید آن را روی Ubuntu یا Debian نصب کنید.

```bash
curl -fsSL https://raw.githubusercontent.com/ipanagushin/AWG-Router-extended/main/install.sh -o install.sh
sudo bash install.sh
```

برای نصب یک نسخهٔ مشخص، برچسب انتشار مانند `v2.1.1` را انتخاب کنید. [نصب با برچسب نسخه](README.md#install-a-specific-release) · [یادداشت‌های انتشار ۲٫۱٫۱ (انگلیسی)](release-notes/v2.1.1.md#en)

برای اجرای آزمایشی، دستور `python3 -m app.demo --port 8080` را اجرا کنید و [نسخهٔ نمایشی](http://127.0.0.1:8080/) را باز کنید. حساب مدیر سیستم `admin` / `demo` است. با `demo-admin` / `demo-admin` می‌توانید خروجی واگذارشدهٔ Amsterdam را ببینید. حساب مالک آن `demo-partner` / `demo-partner` است. داده‌های نمایشی در `demo/showcase/` ذخیره می‌شوند و عملیات VPN شبیه‌سازی می‌شود.

راهنمای کامل نصب و به‌روزرسانی به [انگلیسی](README.md) و [روسی](README.ru.md) منتشر می‌شود. [انتشارها](https://github.com/ipanagushin/AWG-Router-extended/releases)، [تاریخچهٔ تغییرات](CHANGELOG.md) و [مجوز MIT](LICENSE) را هم ببینید.
