# zapret-deck

<p align="center">
  <a href="https://deckyloader.ru/">
    <img src="assets/plugin_store.png" alt="Decky Loader Россия" width="180">
    <br>
    <b>本插件由 Decky Loader Россия 支持制作</b>
  </a>
</p>

[🇺🇸 English](README.md) | [🇷🇺 Русский](README.ru.md) | [🇺🇦 Українська](README.uk.md) | [🇨🇳 简体中文](README.zh-CN.md) | [🇹🇼 繁體中文](README.zh-TW.md) | [🇸🇦 العربية](README.ar.md) | [🇮🇷 فارسی](README.fa.md) | [🇹🇷 Türkçe](README.tr.md)

一款适用于 Steam Deck 的 Decky Loader 插件，允许您使用 `zapret2` (`nfqws2`) Lua 策略绕过 DPI 封锁（YouTube、Discord 等），并通过 `usque` 自动全局路由连接至 **Cloudflare WARP VPN**。

![Screenshot](assets/screenshot.png)

## 📋 功能特点

- **Zapret2 (`nfqws2`) 引擎**：仅使用 `zapret2` (`nfqws2`) 与 Lua 运行时，内置来自 Flowseal `2.0.0` 的 24 种策略（如 `general`、`general (ALT)`、`general (FAKE TLS AUTO)` 等）。
- **一键自动检测最佳策略**：原生套接字探测 TLS 1.2/1.3 与 HTTP/3 (QUIC / `Alt-Svc`)，自动选择最有效的策略。
- **一键更新列表与策略**：直接从 `Flowseal/zapret-discord-youtube` 获取最新域名/IP 列表与 `nfqws2` 策略。
- **修复 Discord 直播 (OpenH264)**：为 Linux Discord 客户端（Flatpak、Snap、原生版）安装经 SHA-256 校验的 `libopenh264`。
- **GameFilter 游戏 UDP 保护**：通过 `nftables` 跳过游戏 UDP 端口（Steam、CS2、Riot、Blizzard 等），防止延迟波动和掉线。
- **集成 Cloudflare WARP VPN**：自动注册 WARP 账号并提供全流量 TUN 路由（更改 IP 并绕过所有网络封锁）。
- **桌面模式系统托盘图标**：KDE Plasma 原生托盘控件，无需打开 Steam 即可开关 Zapret/WARP、切换策略或自动检测。
- **原生 Decky Loader 界面**：简洁清爽，完美契合 Steam Deck 快捷菜单风格。
- **开机自启与状态保存**：重启设备或在游戏/桌面模式间切换后，自动恢复服务状态。
- **极速低耗**：通过 `nfqws2` 与 `nftables` 在内核层运行，几乎零 CPU 与电池消耗。

## 📥 安装说明

1. 从 [Releases](https://github.com/rosakodu/zapret-deck/releases) 页面下载最新版本（`zapret-deck.zip`）或手动构建。
2. 将 ZIP 文件复制到您的 Steam Deck。
3. 在 Steam 设置中启用 **开发者模式**，然后在 Decky Loader 设置中启用 **Developer mode** 并选择“从文件安装插件”。

## 🚀 使用方法

1. 按下 Steam Deck 上的 **`...`（快捷菜单）** 按钮并打开 **Decky Loader** 标签页。
2. 选择 **Zapret Deck**。
3. 点击 **“自动检测策略”**：
   - 插件将测试连接并自动选择可用的策略（如 `general` 或 `general (ALT)`）。
   - **Zapret** 开关将被激活。
4. 可按需点击 **“更新域名列表与策略”** 获取最新列表和 `nfqws2` 策略，或点击 **“修复 Discord 直播 (OpenH264)”** 修复直播画面缺失问题。
5. 如果需要完整 VPN，开启 **WARP** 开关 — 插件将自动注册并通过 Cloudflare WARP 路由您的流量。

## ⚖️ 开源协议

BSD-3-Clause License.
