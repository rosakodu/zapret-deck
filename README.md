# zapret-deck

<p align="center">
  <a href="https://deckyloader.ru/">
    <img src="assets/plugin_store.png" alt="Decky Loader Россия" width="180">
    <br>
    <b>Плагин сделан при поддержке Decky Loader Россия</b>
  </a>
</p>

[🇺🇸 English](README.md) | [🇷🇺 Русский](README.ru.md) | [🇺🇦 Українська](README.uk.md) | [🇨🇳 简体中文](README.zh-CN.md) | [🇹🇼 繁體中文](README.zh-TW.md) | [🇸🇦 العربية](README.ar.md) | [🇮🇷 فارسی](README.fa.md) | [🇹🇷 Türkçe](README.tr.md)

A Decky Loader plugin for Steam Deck that allows you to bypass DPI blocks (YouTube, Discord, etc.) using `zapret2` (`nfqws2`) Lua desync strategies and connect to **Cloudflare WARP VPN** using `usque` with automatic system-wide routing.

![Screenshot](assets/screenshot.png)

## 📋 Features

- **Zapret2 (`nfqws2`) Engine**: Powered exclusively by `zapret2` (`nfqws2`) with Lua desync runtime and 24 built-in strategies (`general`, `general (ALT)`, `general (FAKE TLS AUTO)`, etc.) from Flowseal `2.0.0`.
- **1-Click Strategy Auto-Detection**: Native socket testing checks TLS 1.2/1.3 and HTTP/3 (QUIC / `Alt-Svc`) against blocked targets and automatically selects the best working strategy.
- **One-Click Lists & Strategies Update**: Downloads up-to-date domain/IP lists and `nfqws2` strategies directly from `Flowseal/zapret-discord-youtube`.
- **Discord Stream Fix (OpenH264)**: Installs SHA-256 verified `libopenh264` for Linux Discord clients (Flatpak, Snap, native) to restore stream video playback.
- **GameFilter UDP Bypass**: Excludes online game UDP ports (Steam, CS2, Riot, Blizzard, etc.) from desync via `nftables` to prevent ping spikes and disconnects.
- **Integrated Cloudflare WARP VPN**: Automatic WARP account registration and full-tunnel routing (changes your IP and bypasses all network blocks).
- **Desktop Mode System Tray Companion**: Native KDE Plasma system tray widget (StatusNotifierItem & DBusMenu) supporting 1-click toggling of Zapret & WARP, strategy selection, and auto-tuning directly on Desktop Mode without launching Steam.
- **Native Decky Loader UI**: Clean, responsive layout seamlessly matching the Steam Deck Quick Access Menu style.
- **Auto-Start & Persistence**: Automatically restores service state after console reboot or switching between Gaming and Desktop modes.
- **High Speed & Low Overhead**: Runs at kernel level via `nfqws2` and `nftables`, placing almost zero load on CPU or battery life.

## 📥 Installation

1. Download the latest release (`zapret-deck.zip`) from [Releases](https://github.com/rosakodu/zapret-deck/releases) or build it manually.
2. Copy the ZIP file to your Steam Deck.
3. Enable **Developer Mode** in Steam Settings, then in Decky Loader settings, enable **Developer mode** and choose "Install plugin from file".

## 🚀 How to Use

1. Press the **`...` (Quick Access)** button on your Steam Deck and open the **Decky Loader** tab.
2. Select **Zapret Deck**.
3. Click **"Auto-detect Strategy"**:
   - The plugin tests connections and automatically selects a working strategy (e.g. `general` or `general (ALT)`).
   - The **Zapret** toggle will activate.
4. Click **"Update Lists & Strategies"** to fetch the latest domain lists and `nfqws2` strategies, or **"Fix Discord Streams (OpenH264)"** if Discord stream video is missing.
5. If you need a full VPN, turn on the **WARP** toggle — the plugin will automatically register and route your traffic through Cloudflare WARP.

## ⚖️ License

BSD-3-Clause License.
