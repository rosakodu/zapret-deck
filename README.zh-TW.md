# zapret-deck

<p align="center">
  <a href="https://deckyloader.ru/">
    <img src="assets/plugin_store.png" alt="Decky Loader Россия" width="180">
    <br>
    <b>本外掛由 Decky Loader Россия 支援製作</b>
  </a>
</p>

[🇺🇸 English](README.md) | [🇷🇺 Русский](README.ru.md) | [🇺🇦 Українська](README.uk.md) | [🇨🇳 简体中文](README.zh-CN.md) | [🇹🇼 繁體中文](README.zh-TW.md) | [🇸🇦 العربية](README.ar.md) | [🇮🇷 فارسی](README.fa.md) | [🇹🇷 Türkçe](README.tr.md)

一款適用於 Steam Deck 的 Decky Loader 外掛程式，允許您使用 `zapret2` (`nfqws2`) Lua 策略繞過 DPI 封鎖（YouTube、Discord 等），並透過 `usque` 自動全域路由連接至 **Cloudflare WARP VPN**。

![Screenshot](assets/screenshot.png)

## 📋 功能特點

- **Zapret2 (`nfqws2`) 引擎**：僅使用 `zapret2` (`nfqws2`) 與 Lua 執行環境，內建來自 Flowseal `2.0.0` 的 24 種策略（如 `general`、`general (ALT)`、`general (FAKE TLS AUTO)` 等）。
- **一鍵自動檢測最佳策略**：原生 Socket 探測 TLS 1.2/1.3 與 HTTP/3 (QUIC / `Alt-Svc`)，自動選擇最有效的策略。
- **一鍵更新列表與策略**：直接從 `Flowseal/zapret-discord-youtube` 取得最新網域/IP 列表與 `nfqws2` 策略。
- **修復 Discord 直播 (OpenH264)**：為 Linux Discord 客戶端（Flatpak、Snap、原生版）安裝經 SHA-256 校驗的 `libopenh264`。
- **GameFilter 遊戲 UDP 保護**：透過 `nftables` 略過遊戲 UDP 連接埠（Steam、CS2、Riot、Blizzard 等），避免延遲波動與斷線。
- **整合 Cloudflare WARP VPN**：自動註冊 WARP 帳號並提供全流量 TUN 路由（更改 IP 並繞過所有網路封鎖）。
- **桌面模式系統匣圖示**：KDE Plasma 原生系統匣元件，無需開啟 Steam 即可管理 Zapret/WARP、切換策略或自動檢測。
- **原生 Decky Loader 介面**：簡潔清爽，完美契合 Steam Deck 快捷選單風格。
- **開機自啟與狀態儲存**：重啟裝置或在遊戲/桌面模式間切換後，自動恢復服務狀態。
- **極速低耗**：透過 `nfqws2` 與 `nftables` 在核心層運行，幾乎零 CPU 與電池消耗。

## 📥 安裝說明

1. 從 [Releases](https://github.com/rosakodu/zapret-deck/releases) 頁面下載最新版本（`zapret-deck.zip`）或手動建置。
2. 將 ZIP 檔案複製到您的 Steam Deck。
3. 在 Steam 設定中啟用 **開發者模式**，然後在 Decky Loader 設定中啟用 **Developer mode** 並選擇「從檔案安裝外掛程式」。

## 🚀 使用方法

1. 按下 Steam Deck 上的 **`...`（快捷選單）** 按鈕並打開 **Decky Loader** 標籤頁。
2. 選擇 **Zapret Deck**。
3. 點擊 **「自動檢測策略」**：
   - 外掛程式將測試連接並自動選擇可用的策略（如 `general` 或 `general (ALT)`）。
   - **Zapret** 開關將被啟用。
4. 可依需求點擊 **「更新網域名稱列表與策略」** 取得最新列表與 `nfqws2` 策略，或點擊 **「修復 Discord 直播 (OpenH264)」** 修復直播畫面問題。
5. 如果需要完整 VPN，開啟 **WARP** 開關 — 外掛程式將自動註冊並透過 Cloudflare WARP 路由您的流量。

## ⚖️ 開源協定

BSD-3-Clause License.
