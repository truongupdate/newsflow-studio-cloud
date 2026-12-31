"""Apple iOS / iPadOS HIG Web UI for NewsFlow Studio Cloud & Local Auto-Publisher.

Features:
  - Apple HIG two-layer Liquid Glass chrome (translucent Sidebar / Topbar / Sheets / Bottom Tab Bar)
    over crisp opaque systemGroupedBackground & inset grouped cards (Light + OLED Dark).
  - Full Desktop Auto Video Publisher parity (Overview 4 KPIs, Activity Log, Jobs Queue, 6-tab Settings Sheet).
  - Multi-Video Parallel Batch Creator (multi-select Radar articles OR auto Top-N viral queue + live progress).
  - Unified Social Hub (YouTube · Facebook · TikTok): live verification, 1-click FB Multi-Page sync,
    YouTube OAuth import, TikTok Cookie/OAuth connect, Auto-Publish toggles, and Direct Publish sheet per video.
"""

from __future__ import annotations

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="vi" data-theme="dark">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>NewsFlow Studio — Tự Làm Nhiều Video &amp; Đăng MXH</title>
  <style>
    :root, [data-theme="light"] {
      --bg-grouped: #F2F2F7;
      --bg-card: #FFFFFF;
      --bg-card-elevated: #FFFFFF;
      --bg-fill: rgba(120, 120, 128, 0.12);
      --bg-fill-secondary: rgba(120, 120, 128, 0.08);
      --bg-fill-strong: rgba(120, 120, 128, 0.18);
      --separator: rgba(60, 60, 67, 0.16);
      --separator-opaque: #E5E5EA;
      --label-primary: #000000;
      --label-secondary: rgba(60, 60, 67, 0.68);
      --label-tertiary: rgba(60, 60, 67, 0.42);
      --glass-bg: rgba(255, 255, 255, 0.74);
      --glass-bg-strong: rgba(255, 255, 255, 0.86);
      --glass-border: rgba(255, 255, 255, 0.72);
      --glass-shadow: 0 8px 30px rgba(0, 0, 0, 0.06), 0 1px 2px rgba(0, 0, 0, 0.04);
      --blue: #007AFF;
      --blue-hover: #0066D6;
      --blue-tint: rgba(0, 122, 255, 0.12);
      --green: #34C759;
      --green-tint: rgba(52, 199, 89, 0.14);
      --orange: #FF9500;
      --orange-tint: rgba(255, 149, 0, 0.14);
      --red: #FF3B30;
      --red-tint: rgba(255, 59, 48, 0.13);
      --indigo: #5856D6;
      --indigo-tint: rgba(88, 86, 214, 0.13);
      --sheet-backdrop: rgba(0, 0, 0, 0.34);
      --console-bg: #F7F7FA;
      --console-text: #1C1C1E;
    }

    [data-theme="dark"] {
      --bg-grouped: #000000;
      --bg-card: #1C1C1E;
      --bg-card-elevated: #2C2C2E;
      --bg-fill: rgba(120, 120, 128, 0.28);
      --bg-fill-secondary: rgba(120, 120, 128, 0.18);
      --bg-fill-strong: rgba(120, 120, 128, 0.38);
      --separator: rgba(84, 84, 88, 0.62);
      --separator-opaque: #38383A;
      --label-primary: #FFFFFF;
      --label-secondary: rgba(235, 235, 245, 0.68);
      --label-tertiary: rgba(235, 235, 245, 0.40);
      --glass-bg: rgba(28, 28, 30, 0.74);
      --glass-bg-strong: rgba(36, 36, 38, 0.88);
      --glass-border: rgba(255, 255, 255, 0.12);
      --glass-shadow: 0 12px 36px rgba(0, 0, 0, 0.48), 0 1px 2px rgba(0, 0, 0, 0.35);
      --blue: #0A84FF;
      --blue-hover: #409CFF;
      --blue-tint: rgba(10, 132, 255, 0.18);
      --green: #30D158;
      --green-tint: rgba(48, 209, 88, 0.18);
      --orange: #FF9F0A;
      --orange-tint: rgba(255, 159, 10, 0.18);
      --red: #FF453A;
      --red-tint: rgba(255, 69, 58, 0.18);
      --indigo: #5E5CE6;
      --indigo-tint: rgba(94, 92, 230, 0.20);
      --sheet-backdrop: rgba(0, 0, 0, 0.64);
      --console-bg: #141416;
      --console-text: #E5E5EA;
    }

    * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
    html, body {
      margin: 0; padding: 0; height: 100%;
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", "Helvetica Neue", system-ui, sans-serif;
      background: var(--bg-grouped); color: var(--label-primary);
      font-size: 15px; line-height: 1.45; -webkit-font-smoothing: antialiased;
    }

    .app-shell { display: flex; min-height: 100vh; }

    aside.sidebar {
      position: sticky; top: 0; height: 100vh; width: 260px; flex-shrink: 0;
      padding: 18px 14px 16px;
      background: var(--glass-bg);
      -webkit-backdrop-filter: blur(28px) saturate(1.45); backdrop-filter: blur(28px) saturate(1.45);
      border-right: 0.5px solid var(--separator);
      display: flex; flex-direction: column; gap: 16px; z-index: 30;
    }
    .app-brand { display: flex; align-items: center; gap: 11px; padding: 6px 8px; }
    .app-icon {
      width: 38px; height: 38px; border-radius: 10px;
      background: linear-gradient(145deg, #FF3B30 0%, #C02746 100%);
      display: grid; place-items: center; color: #fff;
      box-shadow: 0 4px 12px rgba(192, 39, 70, 0.30), inset 0 1px 0 rgba(255,255,255,0.32);
      flex-shrink: 0;
    }
    .app-brand-title { font-size: 16px; font-weight: 700; letter-spacing: -0.2px; }
    .app-brand-sub { font-size: 12px; color: var(--label-secondary); display: flex; align-items: center; gap: 5px; }
    .dot-live { width: 7px; height: 7px; border-radius: 50%; background: var(--green); box-shadow: 0 0 0 3px var(--green-tint); }

    .nav-section-label {
      font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.6px;
      color: var(--label-secondary); padding: 0 10px; margin-bottom: 4px;
    }
    .nav-list { display: flex; flex-direction: column; gap: 3px; }
    .nav-item {
      display: flex; align-items: center; gap: 10px; width: 100%;
      min-height: 40px; padding: 8px 12px; border: 0; border-radius: 11px;
      background: transparent; color: var(--label-primary);
      font-family: inherit; font-size: 14px; font-weight: 500; text-align: left;
      cursor: pointer; transition: background 0.16s ease, color 0.16s ease, transform 0.12s ease;
    }
    .nav-item svg { width: 19px; height: 19px; color: var(--blue); flex-shrink: 0; }
    .nav-item:hover { background: var(--bg-fill-secondary); }
    .nav-item:active { transform: scale(0.985); }
    .nav-item.active { background: var(--blue-tint); color: var(--blue); font-weight: 600; }
    .nav-badge {
      margin-left: auto; font-size: 12px; font-weight: 600; font-variant-numeric: tabular-nums;
      padding: 1px 7px; border-radius: 999px; background: var(--bg-fill); color: var(--label-secondary);
    }
    .nav-item.active .nav-badge { background: var(--blue); color: #fff; }

    .sidebar-footer {
      margin-top: auto; padding: 12px; border-radius: 14px;
      background: var(--bg-fill-secondary); border: 0.5px solid var(--separator);
      display: flex; flex-direction: column; gap: 6px;
    }
    .sidebar-meta { font-size: 12px; color: var(--label-secondary); font-variant-numeric: tabular-nums; }

    .main-col { flex: 1; min-width: 0; display: flex; flex-direction: column; }

    header.topbar {
      position: sticky; top: 0; z-index: 25;
      background: var(--glass-bg);
      -webkit-backdrop-filter: blur(26px) saturate(1.45); backdrop-filter: blur(26px) saturate(1.45);
      border-bottom: 0.5px solid var(--separator);
      padding: 14px 28px;
      display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap;
    }
    .page-heading h1 { margin: 0; font-size: 23px; font-weight: 700; letter-spacing: -0.45px; line-height: 1.15; }
    .page-heading .subtitle { margin-top: 3px; font-size: 13px; color: var(--label-secondary); }
    .topbar-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }

    .ios-btn {
      display: inline-flex; align-items: center; justify-content: center; gap: 7px;
      min-height: 38px; padding: 0 16px; border-radius: 999px; border: 0;
      font-family: inherit; font-size: 14px; font-weight: 600; cursor: pointer;
      transition: transform 0.14s cubic-bezier(.22,1,.36,1), background 0.16s ease, opacity 0.15s ease;
      text-decoration: none; white-space: nowrap;
    }
    .ios-btn svg { width: 16px; height: 16px; flex-shrink: 0; }
    .ios-btn:active { transform: scale(0.96); }
    .ios-btn:disabled { opacity: 0.45; cursor: not-allowed; }
    .ios-btn.primary { background: var(--blue); color: #fff; box-shadow: 0 2px 10px rgba(0,122,255,0.24); }
    .ios-btn.primary:hover { background: var(--blue-hover); }
    .ios-btn.danger { background: var(--red); color: #fff; }
    .ios-btn.success { background: var(--green); color: #fff; }
    .ios-btn.secondary { background: var(--bg-fill); color: var(--label-primary); }
    .ios-btn.secondary:hover { background: var(--bg-fill-strong); }
    .ios-btn.tinted { background: var(--blue-tint); color: var(--blue); }
    .ios-btn.sm { min-height: 32px; padding: 0 12px; font-size: 12.5px; }
    .ios-btn.icon-only { width: 38px; padding: 0; }

    .content-scroll { padding: 22px 28px 96px; max-width: 1240px; width: 100%; margin: 0 auto; }
    .view { display: none; animation: fadeIn 0.18s ease; }
    .view.active { display: block; }
    @keyframes fadeIn { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: translateY(0); } }

    .section-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin: 0 4px 10px; flex-wrap: wrap; }
    .section-title { font-size: 13px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.5px; color: var(--label-secondary); margin: 0; }

    .kpi-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; margin-bottom: 20px; }
    @media (max-width: 980px) { .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
    .kpi-card {
      background: var(--bg-card); border-radius: 18px; padding: 16px 18px;
      border: 0.5px solid var(--separator-opaque); display: flex; flex-direction: column; gap: 10px;
    }
    .kpi-top { display: flex; align-items: center; justify-content: space-between; }
    .kpi-icon { width: 34px; height: 34px; border-radius: 10px; display: grid; place-items: center; }
    .kpi-icon svg { width: 18px; height: 18px; }
    .kpi-value { font-size: 30px; font-weight: 700; letter-spacing: -0.6px; font-variant-numeric: tabular-nums; line-height: 1; }
    .kpi-label { font-size: 13px; font-weight: 500; color: var(--label-secondary); }

    .grouped-card { background: var(--bg-card); border-radius: 18px; border: 0.5px solid var(--separator-opaque); overflow: hidden; margin-bottom: 20px; }
    .card-pad { padding: 16px 18px; }
    .grouped-row {
      display: flex; align-items: center; justify-content: space-between; gap: 14px;
      padding: 13px 18px; min-height: 52px; border-bottom: 0.5px solid var(--separator); flex-wrap: wrap;
    }
    .grouped-row:last-child { border-bottom: 0; }
    .row-main { min-width: 200px; flex: 1; }
    .row-title { font-size: 15px; font-weight: 500; }
    .row-sub { font-size: 12.5px; color: var(--label-secondary); margin-top: 2px; }

    .ios-switch { position: relative; display: inline-block; width: 51px; height: 31px; flex-shrink: 0; }
    .ios-switch input { opacity: 0; width: 0; height: 0; }
    .ios-slider { position: absolute; inset: 0; border-radius: 31px; cursor: pointer; background: var(--bg-fill-strong); transition: background 0.22s ease; }
    .ios-slider::before {
      content: ""; position: absolute; width: 27px; height: 27px; left: 2px; top: 2px;
      border-radius: 50%; background: #fff; box-shadow: 0 3px 8px rgba(0,0,0,0.16);
      transition: transform 0.24s cubic-bezier(.22,1.15,.36,1);
    }
    .ios-switch input:checked + .ios-slider { background: var(--green); }
    .ios-switch input:checked + .ios-slider::before { transform: translateX(20px); }

    .ios-check { width: 20px; height: 20px; accent-color: var(--blue); cursor: pointer; flex-shrink: 0; }

    .ios-input, .ios-select, .ios-textarea {
      font-family: inherit; font-size: 14px; color: var(--label-primary);
      background: var(--bg-fill-secondary); border: 0.5px solid var(--separator);
      border-radius: 10px; padding: 8px 12px; min-height: 36px; outline: none;
    }
    .ios-textarea { min-height: 84px; resize: vertical; width: 100%; font-family: ui-monospace, Menlo, monospace; font-size: 12.5px; }
    .ios-input:focus, .ios-select:focus, .ios-textarea:focus { border-color: var(--blue); box-shadow: 0 0 0 3px var(--blue-tint); }

    .segmented { display: inline-flex; padding: 3px; border-radius: 10px; background: var(--bg-fill); gap: 2px; overflow-x: auto; max-width: 100%; }
    .seg-btn {
      border: 0; background: transparent; color: var(--label-secondary);
      font-family: inherit; font-size: 13px; font-weight: 600;
      padding: 6px 13px; border-radius: 8px; cursor: pointer; white-space: nowrap;
    }
    .seg-btn.active { background: var(--bg-card-elevated); color: var(--label-primary); box-shadow: 0 1px 4px rgba(0,0,0,0.12); }

    .pill { display: inline-flex; align-items: center; gap: 5px; padding: 3px 9px; border-radius: 999px; font-size: 12px; font-weight: 600; background: var(--bg-fill); color: var(--label-secondary); }
    .pill.blue { background: var(--blue-tint); color: var(--blue); }
    .pill.green { background: var(--green-tint); color: var(--green); }
    .pill.orange { background: var(--orange-tint); color: var(--orange); }
    .pill.red { background: var(--red-tint); color: var(--red); }
    .pill.indigo { background: var(--indigo-tint); color: var(--indigo); }

    .log-console {
      background: var(--console-bg); color: var(--console-text);
      border-radius: 12px; padding: 12px 14px; border: 0.5px solid var(--separator);
      font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace;
      font-size: 12.5px; line-height: 1.55; max-height: 220px; overflow-y: auto; white-space: pre-wrap; margin: 0;
    }

    .table-wrap { overflow-x: auto; }
    table.ios-table { width: 100%; border-collapse: collapse; font-size: 13.5px; }
    table.ios-table th {
      text-align: left; font-size: 11.5px; font-weight: 600; text-transform: uppercase;
      letter-spacing: 0.4px; color: var(--label-secondary);
      padding: 11px 16px; border-bottom: 0.5px solid var(--separator); background: var(--bg-fill-secondary);
    }
    table.ios-table td { padding: 12px 16px; border-bottom: 0.5px solid var(--separator); vertical-align: middle; }
    table.ios-table tr:last-child td { border-bottom: 0; }
    .progress-track { width: 92px; height: 6px; border-radius: 999px; background: var(--bg-fill); overflow: hidden; }
    .progress-fill { height: 100%; border-radius: 999px; background: var(--blue); transition: width 0.25s ease; }

    .radar-item {
      display: grid; grid-template-columns: 24px 112px 1fr auto; gap: 14px; align-items: center;
      padding: 14px 18px; border-bottom: 0.5px solid var(--separator);
    }
    .radar-item:last-child { border-bottom: 0; }
    .radar-thumb { width: 112px; height: 74px; border-radius: 12px; object-fit: cover; background: var(--bg-fill); border: 0.5px solid var(--separator); }
    .radar-title { font-size: 15px; font-weight: 600; line-height: 1.35; margin: 5px 0 4px; }
    .radar-summary { font-size: 13px; color: var(--label-secondary); display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
    .tag-row { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }

    .video-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 18px; }
    .video-card { background: var(--bg-card); border-radius: 20px; border: 0.5px solid var(--separator-opaque); overflow: hidden; display: flex; flex-direction: column; }
    .video-stage { background: #000; position: relative; aspect-ratio: 9 / 16; max-height: 440px; display: flex; align-items: center; justify-content: center; }
    .video-stage video { width: 100%; height: 100%; object-fit: contain; }
    .video-meta { padding: 14px 16px; display: flex; flex-direction: column; gap: 10px; }
    .script-preview { background: var(--console-bg); border: 0.5px solid var(--separator); border-radius: 12px; padding: 10px 12px; font-size: 12.5px; color: var(--label-secondary); max-height: 100px; overflow-y: auto; line-height: 1.5; }

    .social-cards-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; margin-bottom: 18px; }
    @media (max-width: 820px) { .social-cards-grid { grid-template-columns: 1fr; } }

    .swatches { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
    .swatch { width: 26px; height: 26px; border-radius: 50%; border: 2px solid transparent; cursor: pointer; }
    .swatch.selected { border-color: var(--label-primary); box-shadow: 0 0 0 2px var(--bg-card) inset; }

    .sheet-overlay {
      position: fixed; inset: 0; z-index: 60; background: var(--sheet-backdrop);
      -webkit-backdrop-filter: blur(6px); backdrop-filter: blur(6px);
      display: none; align-items: center; justify-content: center; padding: 20px;
    }
    .sheet-overlay.open { display: flex; }
    .ios-sheet {
      width: 100%; max-width: 780px; max-height: 88vh; background: var(--bg-grouped);
      border-radius: 24px; border: 0.5px solid var(--glass-border);
      box-shadow: 0 24px 70px rgba(0,0,0,0.34); display: flex; flex-direction: column; overflow: hidden;
      animation: sheetUp 0.22s cubic-bezier(.22,1,.36,1);
    }
    @keyframes sheetUp { from { opacity: 0; transform: translateY(20px) scale(0.98); } to { opacity: 1; transform: translateY(0) scale(1); } }
    .sheet-header {
      background: var(--glass-bg-strong); -webkit-backdrop-filter: blur(24px) saturate(1.4); backdrop-filter: blur(24px) saturate(1.4);
      border-bottom: 0.5px solid var(--separator); padding: 14px 18px;
      display: flex; align-items: center; justify-content: space-between; gap: 12px;
    }
    .sheet-title { font-size: 16px; font-weight: 700; }
    .sheet-tabs-bar { padding: 10px 18px; background: var(--glass-bg); border-bottom: 0.5px solid var(--separator); overflow-x: auto; }
    .sheet-body { padding: 18px; overflow-y: auto; flex: 1; }
    .stab-pane { display: none; }
    .stab-pane.active { display: block; }

    nav.bottom-tabbar {
      display: none; position: fixed; left: 10px; right: 10px; bottom: max(10px, env(safe-area-inset-bottom));
      z-index: 40; padding: 6px; border-radius: 28px;
      background: var(--glass-bg-strong); -webkit-backdrop-filter: blur(28px) saturate(1.5); backdrop-filter: blur(28px) saturate(1.5);
      border: 0.5px solid var(--glass-border); box-shadow: var(--glass-shadow);
      grid-template-columns: repeat(5, 1fr); gap: 2px;
    }
    .btab {
      display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 3px;
      min-height: 48px; border: 0; border-radius: 22px; background: transparent;
      color: var(--label-secondary); font-family: inherit; font-size: 10.5px; font-weight: 600; cursor: pointer;
    }
    .btab svg { width: 20px; height: 20px; }
    .btab.active { background: var(--blue-tint); color: var(--blue); }

    .ios-toast {
      position: fixed; top: 18px; left: 50%; transform: translateX(-50%) translateY(-16px);
      z-index: 80; opacity: 0; pointer-events: none;
      background: var(--glass-bg-strong); -webkit-backdrop-filter: blur(28px) saturate(1.5); backdrop-filter: blur(28px) saturate(1.5);
      border: 0.5px solid var(--glass-border); box-shadow: var(--glass-shadow);
      color: var(--label-primary); padding: 10px 18px; border-radius: 999px;
      font-size: 13.5px; font-weight: 600; transition: opacity 0.2s ease, transform 0.24s cubic-bezier(.22,1,.36,1);
      max-width: 92vw;
    }
    .ios-toast.show { opacity: 1; transform: translateX(-50%) translateY(0); }

    @media (max-width: 860px) {
      aside.sidebar { display: none; }
      nav.bottom-tabbar { display: grid; }
      header.topbar { padding: 12px 16px; }
      .page-heading h1 { font-size: 19px; }
      .content-scroll { padding: 16px 14px 104px; }
      .radar-item { grid-template-columns: 24px 1fr; }
      .radar-thumb { display: none; }
      .ios-btn { min-height: 44px; }
    }
    @media (prefers-reduced-transparency: reduce) {
      aside.sidebar, header.topbar, .sheet-header, nav.bottom-tabbar, .ios-toast {
        -webkit-backdrop-filter: none; backdrop-filter: none; background: var(--bg-card);
      }
    }
    @media (prefers-reduced-motion: reduce) {
      *, *::before, *::after { animation-duration: 0.01ms !important; transition-duration: 0.01ms !important; }
    }
  </style>
</head>
<body>
<div class="app-shell">
  <!-- ===== iPadOS / macOS Liquid Glass Sidebar ===== -->
  <aside class="sidebar" aria-label="Điều hướng chính">
    <div class="app-brand">
      <div class="app-icon">
        <svg viewBox="0 0 24 24" fill="currentColor" width="20" height="20"><polygon points="6 4 20 12 6 20 6 4"/></svg>
      </div>
      <div>
        <div class="app-brand-title">NewsFlow Studio</div>
        <div class="app-brand-sub"><span class="dot-live"></span><span id="sideStatus">Cloud 24/7 Online</span></div>
      </div>
    </div>

    <div>
      <div class="nav-section-label">Sản xuất hàng loạt</div>
      <div class="nav-list">
        <button class="nav-item active" data-view="overview">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="3" width="7" height="9" rx="2"/><rect x="14" y="3" width="7" height="5" rx="2"/><rect x="14" y="12" width="7" height="9" rx="2"/><rect x="3" y="16" width="7" height="5" rx="2"/></svg>
          Tổng quan
        </button>
        <button class="nav-item" data-view="radar">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4.9 19.1C1 15.2 1 8.8 4.9 4.9"/><circle cx="12" cy="12" r="2" fill="currentColor"/><path d="M19.1 4.9C23 8.8 23 15.2 19.1 19.1"/></svg>
          Tạo Nhiều Video
          <span class="nav-badge" id="badgeQueue">0</span>
        </button>
        <button class="nav-item" data-view="videos">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="4" width="18" height="16" rx="3"/><polygon points="10 9 15 12 10 15 10 9" fill="currentColor" stroke="none"/></svg>
          Kho Video
          <span class="nav-badge" id="badgeVideos">0</span>
        </button>
        <button class="nav-item" data-view="jobs">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r="1.2" fill="currentColor"/><circle cx="4.5" cy="12" r="1.2" fill="currentColor"/><circle cx="4.5" cy="18" r="1.2" fill="currentColor"/></svg>
          Danh sách Jobs
          <span class="nav-badge" id="badgeJobs">0</span>
        </button>
      </div>
    </div>

    <div>
      <div class="nav-section-label">Kênh &amp; Cloud</div>
      <div class="nav-list">
        <button class="nav-item" data-view="social">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>
          Kết nối MXH
          <span class="nav-badge" id="badgeSocial">0</span>
        </button>
        <button class="nav-item" onclick="openSettings()">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9c0 .7.4 1.3 1 1.5h.5a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z"/></svg>
          Cài đặt Pipeline
        </button>
        <button class="nav-item" data-view="cloud">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M17.5 19H9a7 7 0 1 1 6.7-9h1.8a4.5 4.5 0 1 1 0 9Z"/></svg>
          Deploy Cloud Free
        </button>
      </div>
    </div>

    <div class="sidebar-footer">
      <div class="sidebar-meta" id="sideNextRun">Lịch kế: --</div>
      <div class="sidebar-meta" id="sidePreset">Fast-Cut 2.4s · Sticky Banner · SFX</div>
    </div>
  </aside>

  <!-- ===== Main Column ===== -->
  <div class="main-col">
    <header class="topbar">
      <div class="page-heading">
        <h1>Đăng Video Tự Động</h1>
        <div class="subtitle">Crawl tin nóng → Kịch bản AI → Render Fast-Cut hàng loạt → Đăng YouTube · Facebook · TikTok</div>
      </div>
      <div class="topbar-actions">
        <button class="ios-btn secondary icon-only" onclick="toggleTheme()" aria-label="Đổi Sáng/Tối" title="Giao diện Sáng / Tối">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M2 12h2m16 0h2M6.3 17.7l-1.4 1.4M19.1 4.9l-1.4 1.4"/></svg>
        </button>
        <button class="ios-btn secondary" onclick="openSettings()">Cài đặt</button>
        <button class="ios-btn primary" id="btnPipelineToggle" onclick="togglePipeline()">
          <svg viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"/></svg>
          <span id="btnPipelineLabel">Khởi động Pipeline</span>
        </button>
      </div>
    </header>

    <div class="content-scroll">
      <!-- ===== VIEW 1: TỔNG QUAN ===== -->
      <section class="view active" id="view-overview">
        <div class="section-header">
          <h2 class="section-title">Tổng quan Pipeline</h2>
          <span class="pill blue" id="uptimePill">Uptime 0 phút</span>
        </div>

        <div class="kpi-grid">
          <div class="kpi-card">
            <div class="kpi-top"><div class="kpi-icon" style="background:var(--orange-tint);color:var(--orange)"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 11a9 9 0 0 1 9 9M4 4a16 16 0 0 1 16 16"/><circle cx="5" cy="19" r="1.5" fill="currentColor"/></svg></div><span class="pill orange">Crawl</span></div>
            <div><div class="kpi-value" id="statCrawled">0</div><div class="kpi-label">Đã crawl</div></div>
          </div>
          <div class="kpi-card">
            <div class="kpi-top"><div class="kpi-icon" style="background:var(--indigo-tint);color:var(--indigo)"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20h9M16.5 3.5a2.1 2.1 0 1 1 3 3L7 19l-4 1 1-4Z"/></svg></div><span class="pill indigo">AI Script</span></div>
            <div><div class="kpi-value" id="statScripted">0</div><div class="kpi-label">Đã tạo kịch bản</div></div>
          </div>
          <div class="kpi-card">
            <div class="kpi-top"><div class="kpi-icon" style="background:var(--red-tint);color:var(--red)"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="4" width="20" height="16" rx="3"/><polygon points="10 9 15 12 10 15 10 9" fill="currentColor" stroke="none"/></svg></div><span class="pill red">Render</span></div>
            <div><div class="kpi-value" id="statRendered">0</div><div class="kpi-label">Đã render</div></div>
          </div>
          <div class="kpi-card">
            <div class="kpi-top"><div class="kpi-icon" style="background:var(--green-tint);color:var(--green)"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 2 11 13M22 2l-7 20-4-9-9-4Z"/></svg></div><span class="pill green">Published</span></div>
            <div><div class="kpi-value" id="statPublished">0</div><div class="kpi-label">Đã đăng</div></div>
          </div>
        </div>

        <div class="section-header"><h2 class="section-title">Trạng thái kết nối MXH</h2><button class="ios-btn sm tinted" onclick="switchView('social')">Quản lý kênh MXH</button></div>
        <div class="social-cards-grid" id="overviewSocialGrid"></div>

        <div class="section-header"><h2 class="section-title">Điều khiển nhanh &amp; Sản xuất hàng loạt</h2></div>
        <div class="grouped-card">
          <div class="grouped-row">
            <div class="row-main">
              <div class="row-title">Tạo nhanh nhiều video chuẩn kênh lớn (Song song 2 luồng)</div>
              <div class="row-sub" id="renderBanner">Sẵn sàng — Fast-Cut 2.4s · Sticky Headline · SFX Whoosh · ~195 WPM</div>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap">
              <button class="ios-btn secondary" onclick="stopPipeline()">Tạm dừng</button>
              <button class="ios-btn tinted" onclick="enqueueAutoBatch(1)">Tạo 1 video TOP 1</button>
              <button class="ios-btn primary" onclick="enqueueAutoBatch(3)">Tạo hàng loạt 3 video</button>
            </div>
          </div>
        </div>

        <div class="section-header">
          <h2 class="section-title">Nhật ký hoạt động gần đây</h2>
          <button class="ios-btn sm secondary" onclick="clearFinishedJobs()">Dọn dẹp logs</button>
        </div>
        <div class="grouped-card card-pad">
          <pre class="log-console" id="activityLog">Đang tải nhật ký...</pre>
        </div>
      </section>

      <!-- ===== VIEW 2: TẠO NHIỀU VIDEO + RADAR TIN NÓNG ===== -->
      <section class="view" id="view-radar">
        <div class="section-header">
          <h2 class="section-title">Hàng đợi tạo nhiều video (Song song)</h2>
          <button class="ios-btn sm secondary" onclick="clearRenderQueue()">Dọn hàng đợi đã xong</button>
        </div>
        <div class="grouped-card" id="renderQueueCard">
          <div class="grouped-row"><div class="row-sub">Chưa có video nào trong hàng đợi render. Chọn bài báo bên dưới hoặc bấm "Tạo hàng loạt".</div></div>
        </div>

        <div class="section-header">
          <h2 class="section-title">Radar Săn Bài Kênh Lớn (Chọn nhiều bài để dựng hàng loạt)</h2>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
            <input class="ios-input" id="batchCountInp" type="number" min="1" max="10" value="3" style="width:66px" title="Số lượng video tạo tự động">
            <button class="ios-btn sm primary" onclick="enqueueAutoBatch(parseInt($('batchCountInp').value||'3',10))">Tự động tạo N video</button>
            <button class="ios-btn sm secondary" onclick="selectTopRadar(3)">Chọn Top 3</button>
            <button class="ios-btn sm secondary" onclick="selectTopRadar(5)">Chọn Top 5</button>
            <button class="ios-btn sm tinted" id="btnRenderSelected" onclick="renderSelectedArticles()">Tạo các bài đã chọn (0)</button>
            <button class="ios-btn sm secondary" id="btnScanRadar" onclick="loadRadar()">Quét lại 9 báo</button>
          </div>
        </div>

        <div class="grouped-card">
          <div class="grouped-row">
            <div class="row-main">
              <div class="row-title">Cấu hình dựng hàng loạt</div>
              <div class="row-sub">Mỗi video 1 sự kiện duy nhất · Tự động bổ sung ảnh B-roll khi bài &lt; 4 ảnh · Fast-Cut 2.4s</div>
            </div>
            <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
              <input class="ios-input" id="quickLabel" value="TIN NÓNG 24H" style="width:140px" placeholder="Nhãn kênh">
              <input type="color" id="quickColor" value="#C02746" style="width:36px;height:36px;border:0;border-radius:10px;background:transparent;cursor:pointer" title="Màu thương hiệu">
              <select class="ios-select" id="quickVoice">
                <option value="nghitts:banmai">NGHI-TTS Ban Mai (Chuẩn ~195 WPM)</option>
                <option value="edge:vi-VN-HoaiMyNeural">Edge Nữ — Hoài My (Cloud Free)</option>
                <option value="edge:vi-VN-NamMinhNeural">Edge Nam — Nam Minh (Cloud Free)</option>
                <option value="omnivoice:clone:the-anh-28-nu">OmniVoice: The Anh 28 Nữ</option>
                <option value="omnivoice:clone:the-anh-28-nam">OmniVoice: The Anh 28 Nam</option>
              </select>
              <input class="ios-input" id="quickCut" type="number" step="0.1" min="1.8" max="6.0" value="2.4" style="width:72px" title="Giây/cảnh">
              <label style="display:inline-flex;align-items:center;gap:6px;font-size:13px;color:var(--label-secondary);cursor:pointer">
                <input type="checkbox" class="ios-check" id="quickAutoPub"> Tự đăng MXH sau render
              </label>
            </div>
          </div>
        </div>

        <div class="grouped-card" id="radarList">
          <div style="padding:28px;text-align:center;color:var(--label-secondary)">Bấm "Quét lại 9 báo" hoặc chờ tự tải tin nóng...</div>
        </div>
      </section>

      <!-- ===== VIEW 3: KHO VIDEO & ĐĂNG TRỰC TIẾP ===== -->
      <section class="view" id="view-videos">
        <div class="section-header">
          <h2 class="section-title">Kho Video Đã Render (Xem · Tải · Đăng thẳng lên FB / YT / TikTok)</h2>
          <button class="ios-btn sm secondary" onclick="loadVideos()">Làm mới kho</button>
        </div>
        <div class="video-grid" id="videoGrid"></div>
      </section>

      <!-- ===== VIEW 4: DANH SÁCH JOBS ===== -->
      <section class="view" id="view-jobs">
        <div class="section-header">
          <h2 class="section-title">Hàng đợi Jobs Auto-Publish</h2>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button class="ios-btn sm secondary" onclick="loadStatus()">Làm mới</button>
            <button class="ios-btn sm secondary" onclick="clearFinishedJobs()">Dọn jobs xong</button>
          </div>
        </div>
        <div class="grouped-card">
          <div class="table-wrap">
            <table class="ios-table">
              <thead><tr><th>Job</th><th>Nền tảng / Tài khoản</th><th>Tiến trình</th><th>Trạng thái</th><th>Cập nhật</th></tr></thead>
              <tbody id="jobsTableBody"></tbody>
            </table>
          </div>
        </div>
      </section>

      <!-- ===== VIEW 5: KẾT NỐI MXH (YOUTUBE · FACEBOOK · TIKTOK) ===== -->
      <section class="view" id="view-social">
        <div class="section-header">
          <h2 class="section-title">Trung tâm kết nối YouTube · Facebook · TikTok</h2>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button class="ios-btn sm tinted" id="btnVerifyAll" onclick="verifyAllSocial()">Kiểm tra sống tất cả kênh</button>
            <button class="ios-btn sm secondary" onclick="loadSocialAccounts()">Làm mới danh sách</button>
          </div>
        </div>

        <div style="margin-bottom:14px">
          <div class="segmented" id="socialSeg">
            <button class="seg-btn active" data-plat="facebook">Facebook Pages (<span id="cntFb">0</span>)</button>
            <button class="seg-btn" data-plat="youtube">YouTube Channels (<span id="cntYt">0</span>)</button>
            <button class="seg-btn" data-plat="tiktok">TikTok Accounts (<span id="cntTt">0</span>)</button>
          </div>
        </div>

        <!-- Facebook Panel -->
        <div class="social-pane" id="spane-facebook">
          <div class="grouped-card" id="listFacebook"></div>
          <div class="section-header"><h3 class="section-title">Kết nối / Nạp Token Facebook Pages (1-Click đồng bộ nhiều Page)</h3></div>
          <div class="grouped-card">
            <div class="grouped-row">
              <div class="row-main">
                <div class="row-title">Facebook Access Token (User Token hoặc Page Token)</div>
                <div class="row-sub">Để trống <b>Page ID</b> nếu dán User Access Token — tool sẽ tự kéo toàn bộ Page bạn quản lý kèm Page Token riêng!</div>
              </div>
              <input class="ios-input" id="fbToken" type="password" placeholder="EAAG..." style="width:300px">
            </div>
            <div class="grouped-row">
              <div class="row-main"><div class="row-title">Page ID (tuỳ chọn)</div><div class="row-sub">Chỉ điền nếu bạn dùng trực tiếp 1 Page Access Token</div></div>
              <input class="ios-input" id="fbPageId" placeholder="VD: 103797665923490" style="width:240px">
            </div>
            <div class="grouped-row">
              <div class="row-main"><div class="row-sub">Token được mã hoá an toàn vào <code>TokenVault</code> và tự bật đăng cho Auto Publish.</div></div>
              <button class="ios-btn primary" onclick="connectFacebook()">Đồng bộ &amp; Kết nối Facebook</button>
            </div>
          </div>
        </div>

        <!-- YouTube Panel -->
        <div class="social-pane" id="spane-youtube" style="display:none">
          <div class="grouped-card" id="listYoutube"></div>
          <div class="section-header"><h3 class="section-title">Thêm / Đăng nhập Kênh YouTube (OAuth 1-Click hoặc dán JSON)</h3></div>
          <div class="grouped-card">
            <div class="grouped-row">
              <div class="row-main">
                <div class="row-title">Đăng nhập Google / YouTube 1-Click (trên máy local)</div>
                <div class="row-sub">Dùng sẵn Client OAuth trên máy, mở cửa sổ đăng nhập Google và tự lưu token mới vào <code>tokens/</code></div>
              </div>
              <button class="ios-btn primary" id="btnYtOauth" onclick="startOAuthLogin('youtube')">Đăng nhập Google / YouTube</button>
            </div>
            <div class="card-pad" style="display:flex;flex-direction:column;gap:10px">
              <div class="row-sub">Hoặc dán trực tiếp nội dung file JSON OAuth (dùng được cả trên Cloud):</div>
              <textarea class="ios-textarea" id="ytTokenJson" placeholder='{"token":"...","refresh_token":"...","client_id":"...","client_secret":"..."}'></textarea>
              <div style="display:flex;justify-content:flex-end">
                <button class="ios-btn secondary" onclick="connectYoutube()">Lưu Token JSON YouTube</button>
              </div>
            </div>
          </div>
        </div>

        <!-- TikTok Panel -->
        <div class="social-pane" id="spane-tiktok" style="display:none">
          <div class="grouped-card" id="listTiktok"></div>
          <div class="section-header"><h3 class="section-title">Kết nối tài khoản TikTok (Cookie / SessionID hoặc OAuth API)</h3></div>
          <div class="grouped-card">
            <div class="grouped-row">
              <div class="row-main"><div class="row-title">Username TikTok</div></div>
              <input class="ios-input" id="ttUser" placeholder="@tenkenh" style="width:240px">
            </div>
            <div class="grouped-row">
              <div class="row-main"><div class="row-title">Kiểu kết nối</div></div>
              <select class="ios-select" id="ttMode" style="width:260px">
                <option value="cookie">Cookie / SessionID (Playwright Browser)</option>
                <option value="oauth">Content Posting OAuth Token (API Cloud)</option>
              </select>
            </div>
            <div class="grouped-row">
              <div class="row-main"><div class="row-title">SessionID / Cookie JSON / OAuth Token</div></div>
              <input class="ios-input" id="ttSecret" type="password" placeholder="Dán sessionid hoặc JSON cookie hoặc token" style="width:300px">
            </div>
            <div class="grouped-row">
              <div class="row-main"><div class="row-title">Proxy riêng cho nick (khuyên dùng trên Cloud)</div></div>
              <input class="ios-input" id="ttProxy" placeholder="http://user:pass@ip:port (tuỳ chọn)" style="width:260px">
            </div>
            <div class="grouped-row">
              <div class="row-main"><div class="row-sub">Lưu đồng bộ vào <code>data/newsflow.db</code> (Cookie) hoặc <code>TokenVault</code> (OAuth).</div></div>
              <button class="ios-btn primary" onclick="connectTiktok()">Lưu tài khoản TikTok</button>
            </div>
          </div>
        </div>
      </section>

      <!-- ===== VIEW 6: DEPLOY CLOUD FREE 24/7 ===== -->
      <section class="view" id="view-cloud">
        <div class="section-header"><h2 class="section-title">Deploy Cloud 24/7 Miễn Phí (Hugging Face Spaces)</h2></div>
        <div class="grouped-card">
          <div class="grouped-row">
            <div class="row-main"><div class="row-title">Máy chủ Docker Free trọn đời</div><div class="row-sub">2 vCPU · 16GB RAM · 50GB SSD · Private · Không cần thẻ ngân hàng</div></div>
            <span class="pill green">0đ / tháng</span>
          </div>
          <div class="grouped-row">
            <div class="row-main"><div class="row-title">Hugging Face Write Token</div><div class="row-sub">Lấy tại <a href="https://huggingface.co/settings/tokens" target="_blank" style="color:var(--blue)">huggingface.co/settings/tokens</a></div></div>
            <input class="ios-input" id="hfToken" type="password" placeholder="hf_xxxxxxxxxxxxxxxx" style="width:260px">
          </div>
          <div class="grouped-row">
            <div class="row-main"><div class="row-title">Tên Space Private</div></div>
            <input class="ios-input" id="hfSpace" value="news-autopublish-cloud" style="width:260px">
          </div>
          <div class="grouped-row">
            <div class="row-main"><div class="row-title">Chu kỳ tự chạy (phút)</div></div>
            <input class="ios-input" id="hfInterval" type="number" min="15" value="120" style="width:120px">
          </div>
          <div class="grouped-row">
            <div class="row-main">
              <div class="row-title">Đồng bộ sẵn Cài đặt, Giọng Ban Mai &amp; Token MXH (Private)</div>
              <div class="row-sub">Đóng gói <code>banmai.onnx</code> + <code>cloud_state/</code> + Chromium Playwright để tắt máy vẫn tự làm &amp; đăng FB/YT/TikTok</div>
            </div>
            <label class="ios-switch"><input type="checkbox" id="hfSyncState" checked><span class="ios-slider"></span></label>
          </div>
          <div class="grouped-row">
            <div class="row-main"><div class="row-sub">Sau khi deploy, dán link <code>/health</code> vào <b>cron-job.org</b> (15 phút/lần + Header <code>Authorization: Bearer hf_...</code>) để chạy 24/7.</div></div>
            <button class="ios-btn primary" id="btnDeploy" onclick="deployHF()">Deploy Lên Cloud</button>
          </div>
        </div>
        <pre class="log-console" id="deployOut" style="display:none"></pre>
      </section>
    </div>
  </div>
</div>

<!-- ===== iOS Floating Bottom Tab Bar (Mobile) ===== -->
<nav class="bottom-tabbar" aria-label="Điều hướng di động">
  <button class="btab active" data-view="overview"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><rect x="3" y="3" width="7" height="9" rx="2"/><rect x="14" y="3" width="7" height="5" rx="2"/><rect x="14" y="12" width="7" height="9" rx="2"/><rect x="3" y="16" width="7" height="5" rx="2"/></svg>Tổng quan</button>
  <button class="btab" data-view="radar"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><circle cx="12" cy="12" r="2" fill="currentColor"/><path d="M16.2 7.8c2.3 2.3 2.3 6.1 0 8.5M7.8 16.2c-2.3-2.3-2.3-6.1 0-8.5"/></svg>Tạo Video</button>
  <button class="btab" data-view="videos"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><rect x="3" y="4" width="18" height="16" rx="3"/><polygon points="10 9 15 12 10 15 10 9" fill="currentColor" stroke="none"/></svg>Kho Video</button>
  <button class="btab" data-view="social"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/></svg>MXH</button>
  <button class="btab" data-view="cloud"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M17.5 19H9a7 7 0 1 1 6.7-9h1.8a4.5 4.5 0 1 1 0 9Z"/></svg>Cloud</button>
</nav>

<!-- ===== iOS Settings Sheet (6 Desktop Tabs) ===== -->
<div class="sheet-overlay" id="settingsSheet" onclick="if(event.target===this) closeSettings()">
  <div class="ios-sheet" role="dialog" aria-modal="true">
    <div class="sheet-header">
      <button class="ios-btn sm secondary" onclick="closeSettings()">Hủy</button>
      <div class="sheet-title">Cài đặt Auto Publish</div>
      <button class="ios-btn sm primary" onclick="saveSettings()">Lưu</button>
    </div>
    <div class="sheet-tabs-bar">
      <div class="segmented" id="settingsSeg">
        <button class="seg-btn active" data-stab="sources">Nguồn tin</button>
        <button class="seg-btn" data-stab="filter">Lọc bài</button>
        <button class="seg-btn" data-stab="script">Kịch bản</button>
        <button class="seg-btn" data-stab="video">Video &amp; Giọng</button>
        <button class="seg-btn" data-stab="schedule">Lịch đăng</button>
        <button class="seg-btn" data-stab="proxy">Proxy</button>
      </div>
    </div>
    <div class="sheet-body">
      <div class="stab-pane active" id="stab-sources"><div class="grouped-card" id="sourcesList"></div></div>
      <div class="stab-pane" id="stab-filter">
        <div class="grouped-card">
          <div class="grouped-row"><div class="row-main"><div class="row-title">Từ khóa bắt buộc</div></div><input class="ios-input" id="fMustKw" style="width:240px"></div>
          <div class="grouped-row"><div class="row-main"><div class="row-title">Từ khóa loại trừ</div></div><input class="ios-input" id="fAvoidKw" style="width:240px"></div>
          <div class="grouped-row"><div class="row-main"><div class="row-title">Giới hạn độ mới (giờ)</div></div><input class="ios-input" id="fRecency" type="number" value="24" style="width:100px"></div>
          <div class="grouped-row"><div class="row-main"><div class="row-title">Bắt buộc có ảnh gốc</div></div><label class="ios-switch"><input type="checkbox" id="fRequireImg" checked><span class="ios-slider"></span></label></div>
          <div class="grouped-row"><div class="row-main"><div class="row-title">Bật Viral Gate</div></div><label class="ios-switch"><input type="checkbox" id="fViralGate" checked><span class="ios-slider"></span></label></div>
        </div>
      </div>
      <div class="stab-pane" id="stab-script">
        <div class="grouped-card">
          <div class="grouped-row"><div class="row-main"><div class="row-title">Thời lượng mục tiêu (giây)</div></div><input class="ios-input" id="sDuration" type="number" value="36" style="width:100px"></div>
          <div class="grouped-row"><div class="row-main"><div class="row-title">Phong cách biên tập</div></div>
            <select class="ios-select" id="sStyle" style="width:220px"><option value="breaking_news">Tin nóng VTV24 / TheAnh28</option><option value="storytelling">Kể chuyện nhịp nhanh</option></select>
          </div>
          <div class="grouped-row"><div class="row-main"><div class="row-title">Luật nội dung nghiêm ngặt</div><div class="row-sub">Cấm hook sáo rỗng · Cấm câu hỏi cuối · Chỉ 1 sự kiện duy nhất</div></div><span class="pill green">Đang bật</span></div>
        </div>
      </div>
      <div class="stab-pane" id="stab-video">
        <div class="grouped-card">
          <div class="grouped-row">
            <div class="row-main"><div class="row-title">Màu thương hiệu (Opening + Banner)</div></div>
            <div class="swatches">
              <button type="button" class="swatch" style="background:#C02746" onclick="pickAccent('#C02746')"></button>
              <button type="button" class="swatch" style="background:#007AFF" onclick="pickAccent('#007AFF')"></button>
              <button type="button" class="swatch" style="background:#FF6B00" onclick="pickAccent('#FF6B00')"></button>
              <button type="button" class="swatch" style="background:#5856D6" onclick="pickAccent('#5856D6')"></button>
              <input type="color" id="vAccentColor" value="#C02746" style="width:32px;height:32px;border:0;background:transparent;cursor:pointer">
            </div>
          </div>
          <div class="grouped-row"><div class="row-main"><div class="row-title">Nhãn tên kênh</div></div><input class="ios-input" id="vLabel" value="TIN NÓNG 24H" style="width:200px"></div>
          <div class="grouped-row"><div class="row-main"><div class="row-title">Giọng đọc mặc định</div></div>
            <select class="ios-select" id="vVoice" style="width:250px">
              <option value="nghitts:banmai">NGHI-TTS Ban Mai (Offline ~195 WPM)</option>
              <option value="omnivoice:clone:the-anh-28-nu">[OmniVoice cloned] The Anh 28 Nữ</option>
              <option value="omnivoice:clone:the-anh-28-nam">[OmniVoice cloned] The Anh 28 Nam</option>
              <option value="edge:vi-VN-HoaiMyNeural">Edge Nữ — Hoài My (Cloud)</option>
              <option value="edge:vi-VN-NamMinhNeural">Edge Nam — Nam Minh (Cloud)</option>
            </select>
          </div>
          <div class="grouped-row"><div class="row-main"><div class="row-title">Nhịp Fast-Cut (giây/cảnh)</div></div><input class="ios-input" id="vCutSec" type="number" step="0.1" min="1.8" max="8" value="2.4" style="width:96px"></div>
          <div class="grouped-row"><div class="row-main"><div class="row-title">Tốc độ giọng (%)</div></div><input class="ios-input" id="vSpeed" type="number" min="85" max="130" value="100" style="width:96px"></div>
          <div class="grouped-row"><div class="row-main"><div class="row-title">Phụ đề Karaoke Highlight</div></div><label class="ios-switch"><input type="checkbox" id="vKaraoke" checked><span class="ios-slider"></span></label></div>
          <div class="grouped-row"><div class="row-main"><div class="row-title">Ken Burns + SFX Whoosh</div></div><label class="ios-switch"><input type="checkbox" id="vKenBurns" checked><span class="ios-slider"></span></label></div>
        </div>
      </div>
      <div class="stab-pane" id="stab-schedule">
        <div class="grouped-card">
          <div class="grouped-row"><div class="row-main"><div class="row-title">Chế độ đăng</div></div><select class="ios-select" id="scMode" style="width:200px"><option value="auto">Tự đăng ngay</option><option value="schedule">Hẹn giờ theo khung</option></select></div>
          <div class="grouped-row"><div class="row-main"><div class="row-title">Số video / tài khoản mỗi đợt</div></div><input class="ios-input" id="scPerAccount" type="number" value="1" style="width:96px"></div>
          <div class="grouped-row"><div class="row-main"><div class="row-title">Số luồng song song</div></div><input class="ios-input" id="scConcurrent" type="number" min="1" max="5" value="2" style="width:96px"></div>
          <div class="grouped-row"><div class="row-main"><div class="row-title">Chế độ chạy thử (Dry-Run)</div></div><label class="ios-switch"><input type="checkbox" id="scDryRun"><span class="ios-slider"></span></label></div>
        </div>
      </div>
      <div class="stab-pane" id="stab-proxy">
        <div class="grouped-card">
          <div class="grouped-row"><div class="row-main"><div class="row-title">Bật Proxy dân cư</div></div><label class="ios-switch"><input type="checkbox" id="pEnabled"><span class="ios-slider"></span></label></div>
          <div class="grouped-row"><div class="row-main"><div class="row-title">Proxy URL</div></div><input class="ios-input" id="pUrl" style="width:260px" placeholder="http://user:pass@ip:port"></div>
        </div>
      </div>
    </div>
  </div>
</div>

<!-- ===== iOS Direct Publish Sheet (Publish 1 Video -> Multiple YT/FB/TikTok Accounts) ===== -->
<div class="sheet-overlay" id="publishSheet" onclick="if(event.target===this) closePublishSheet()">
  <div class="ios-sheet" style="max-width:640px" role="dialog" aria-modal="true">
    <div class="sheet-header">
      <button class="ios-btn sm secondary" onclick="closePublishSheet()">Đóng</button>
      <div class="sheet-title">Đăng Video Lên MXH</div>
      <button class="ios-btn sm primary" id="btnConfirmPub" onclick="submitDirectPublish()">Đăng ngay</button>
    </div>
    <div class="sheet-body">
      <div class="grouped-card">
        <div class="grouped-row"><div class="row-main"><div class="row-title" id="pubVideoName">--</div><div class="row-sub">Chọn các kênh YouTube / Facebook / TikTok muốn đăng</div></div></div>
        <div class="grouped-row"><div class="row-main"><div class="row-title">Tiêu đề / Caption</div></div><input class="ios-input" id="pubTitle" style="width:100%"></div>
        <div class="grouped-row"><div class="row-main"><div class="row-title">Hashtags</div></div><input class="ios-input" id="pubTags" value="#tintuc #tinnong #shorts #reels" style="width:100%"></div>
        <div class="grouped-row"><div class="row-main"><div class="row-title">Chạy thử (Dry-Run — kiểm tra luồng không đăng thật)</div></div><label class="ios-switch"><input type="checkbox" id="pubDryRun"><span class="ios-slider"></span></label></div>
      </div>
      <div class="section-header"><h3 class="section-title">Chọn tài khoản đích (đã có token / session)</h3></div>
      <div class="grouped-card" id="pubTargetsList"></div>
      <pre class="log-console" id="pubOut" style="display:none;margin-top:12px"></pre>
    </div>
  </div>
</div>

<div class="ios-toast" id="toast" role="status" aria-live="polite"></div>

<script>
const $ = id => document.getElementById(id);
let currentSettings = {};
let pipelineActive = false;
let radarCache = [];
let selectedUrls = new Set();
let socialCache = {youtube: [], facebook: [], tiktok: []};
let activePubVideo = null;

function escapeHtml(s) {
  return String(s || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function toast(msg, ms = 4000) {
  const el = $('toast'); el.textContent = msg; el.classList.add('show');
  clearTimeout(window._tt); window._tt = setTimeout(() => el.classList.remove('show'), ms);
}

/* Theme */
function applyTheme(t) { document.documentElement.setAttribute('data-theme', t); localStorage.setItem('nf_theme', t); }
function toggleTheme() { applyTheme((document.documentElement.getAttribute('data-theme') || 'dark') === 'light' ? 'dark' : 'light'); }
applyTheme(localStorage.getItem('nf_theme') || 'dark');

/* Navigation */
function switchView(name) {
  document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
  const t = $('view-' + name); if (t) t.classList.add('active');
  document.querySelectorAll('[data-view]').forEach(b => b.classList.toggle('active', b.dataset.view === name));
  if (name === 'videos') loadVideos();
  if (name === 'radar' && !radarCache.length) loadRadar();
  if (name === 'social') loadSocialAccounts();
}
document.querySelectorAll('[data-view]').forEach(b => b.onclick = () => switchView(b.dataset.view));

document.querySelectorAll('#settingsSeg .seg-btn').forEach(btn => {
  btn.onclick = () => {
    document.querySelectorAll('#settingsSeg .seg-btn').forEach(b => b.classList.remove('active'));
    document.querySelectorAll('.stab-pane').forEach(p => p.classList.remove('active'));
    btn.classList.add('active');
    $('stab-' + btn.dataset.stab).classList.add('active');
  };
});

document.querySelectorAll('#socialSeg .seg-btn').forEach(btn => {
  btn.onclick = () => {
    document.querySelectorAll('#socialSeg .seg-btn').forEach(b => b.classList.remove('active'));
    document.querySelectorAll('.social-pane').forEach(p => p.style.display = 'none');
    btn.classList.add('active');
    $('spane-' + btn.dataset.plat).style.display = 'block';
  };
});

function pickAccent(hex) { $('vAccentColor').value = hex; $('quickColor').value = hex; }

function statusPill(st) {
  const s = String(st || '').toLowerCase();
  if (['posted','ready','done'].includes(s)) return `<span class="pill green">${escapeHtml(s)}</span>`;
  if (s === 'failed') return `<span class="pill red">${escapeHtml(s)}</span>`;
  if (['scraping','analyzing','writing_script','rendering','posting','publishing'].includes(s)) return `<span class="pill blue">${escapeHtml(s)}</span>`;
  if (['scheduled','pending','queued'].includes(s)) return `<span class="pill orange">${escapeHtml(s)}</span>`;
  return `<span class="pill">${escapeHtml(s || 'unknown')}</span>`;
}

/* Status + Multi-Video Queue Polling */
async function loadStatus() {
  try {
    const r = await fetch('/api/status'); const d = await r.json();
    const st = d.stats || {};
    $('statCrawled').textContent = st.crawled ?? 0;
    $('statScripted').textContent = st.scripted ?? 0;
    $('statRendered').textContent = st.rendered ?? 0;
    $('statPublished').textContent = st.published ?? 0;
    $('badgeVideos').textContent = d.videos_count ?? 0;
    $('uptimePill').textContent = `Uptime ${Math.floor((d.uptime_seconds || 0)/60)} phút`;
    $('sideNextRun').textContent = 'Lịch kế: ' + (d.next_run_at ? new Date(d.next_run_at).toLocaleTimeString('vi-VN', {hour:'2-digit',minute:'2-digit'}) : '--');

    const ss = d.social_summary || {};
    const totalReady = (ss.youtube?.ready || 0) + (ss.facebook?.ready || 0) + (ss.tiktok?.ready || 0);
    $('badgeSocial').textContent = totalReady;
    $('overviewSocialGrid').innerHTML = [
      {k:'youtube', name:'YouTube Channels', color:'red'},
      {k:'facebook', name:'Facebook Pages', color:'blue'},
      {k:'tiktok', name:'TikTok Accounts', color:'indigo'},
    ].map(p => {
      const m = ss[p.k] || {total:0, ready:0, enabled:0};
      return `<div class="kpi-card" style="cursor:pointer" onclick="switchView('social')">
        <div class="kpi-top"><span class="row-title" style="font-weight:700">${p.name}</span><span class="pill ${m.ready>0?'green':'orange'}">${m.ready}/${m.total} có token</span></div>
        <div class="row-sub">Đang bật Auto-Publish: <b>${m.enabled}</b> kênh</div>
      </div>`;
    }).join('');

    pipelineActive = (st.active || 0) > 0;
    const btn = $('btnPipelineToggle');
    btn.classList.toggle('danger', pipelineActive);
    btn.classList.toggle('primary', !pipelineActive);
    $('btnPipelineLabel').textContent = pipelineActive ? `Dừng Pipeline (${st.active})` : 'Khởi động Pipeline';

    const rq = d.render_queue || [];
    const activeQ = rq.filter(x => ['queued','rendering','publishing'].includes(x.status)).length;
    $('badgeQueue').textContent = activeQ;
    $('renderQueueCard').innerHTML = rq.length ? rq.map(t => `
      <div class="grouped-row">
        <div class="row-main">
          <div class="tag-row">${statusPill(t.status)} <span class="pill blue">${escapeHtml(t.source)}</span></div>
          <div class="row-title" style="margin-top:4px">${escapeHtml(t.title)}</div>
          <div class="row-sub">${escapeHtml(t.note || '')}</div>
        </div>
        ${t.result ? `<button class="ios-btn sm tinted" onclick="switchView('videos')">Xem video</button>` : ''}
      </div>`).join('') : '<div class="grouped-row"><div class="row-sub">Hàng đợi trống — chọn nhiều bài bên dưới hoặc bấm "Tạo hàng loạt 3 video".</div></div>';

    const rt = d.render_task || {};
    if (rt.running) $('renderBanner').textContent = `Đang render ${rt.active_count} video trong hàng đợi song song...`;
    else if (rt.last_result) $('renderBanner').textContent = `Mới nhất: ${rt.last_result.filename} (${rt.last_result.duration_seconds}s · ${rt.last_result.size_mb} MB)`;

    const logs = d.activity_log || [];
    $('activityLog').textContent = logs.length ? logs.join('\n') : 'Chưa có nhật ký.';

    const jobs = d.recent_jobs || [];
    $('badgeJobs').textContent = jobs.length;
    $('jobsTableBody').innerHTML = jobs.length ? jobs.map(j => `
      <tr>
        <td><div style="font-weight:600">${escapeHtml(j.title || j.id)}</div>${j.error ? `<div style="font-size:12px;color:var(--red)">${escapeHtml(j.error)}</div>` : ''}</td>
        <td><span class="pill indigo">${escapeHtml(j.platform || '-')}</span> <span style="color:var(--label-secondary);font-size:12.5px">${escapeHtml(j.account || '')}</span></td>
        <td><div style="display:flex;align-items:center;gap:8px"><div class="progress-track"><div class="progress-fill" style="width:${Math.min(100,Math.max(0,j.progress||0))}%"></div></div><span style="font-size:12px">${j.progress||0}%</span></div></td>
        <td>${statusPill(j.status)}</td>
        <td style="font-size:12px;color:var(--label-secondary)">${escapeHtml((j.updated_at||'').replace('T',' ').slice(0,19))}</td>
      </tr>`).join('') : '<tr><td colspan="5" style="text-align:center;color:var(--label-secondary);padding:24px">Chưa có job nào.</td></tr>';
  } catch (e) { console.error(e); }
}

async function togglePipeline() {
  if (pipelineActive) { await stopPipeline(); return; }
  const r = await fetch('/trigger', {method:'POST'}); const d = await r.json();
  toast(d.status === 'started' ? `Đã khởi động ${d.job_ids.length} job!` : (d.message || d.error || 'Đã gửi lệnh'));
  loadStatus();
}
async function stopPipeline() { const r = await fetch('/api/stop', {method:'POST'}); const d = await r.json(); toast(`Đã dừng ${d.cancelled||0} job.`); loadStatus(); }
async function clearFinishedJobs() { const r = await fetch('/api/clear-jobs', {method:'POST'}); const d = await r.json(); toast(`Đã dọn ${d.deleted||0} job kết thúc.`); loadStatus(); }
async function clearRenderQueue() { await fetch('/api/render-queue/clear', {method:'POST'}); loadStatus(); }

/* Multi-Video Batch + Radar */
function commonRenderOpts() {
  return {
    voice: $('quickVoice') ? $('quickVoice').value : 'nghitts:banmai',
    accent_color: $('quickColor') ? $('quickColor').value : '#C02746',
    channel_label: $('quickLabel') ? $('quickLabel').value : 'TIN NÓNG 24H',
    scene_cut_seconds: parseFloat(($('quickCut') && $('quickCut').value) || '2.4'),
    auto_publish_after_render: !!($('quickAutoPub') && $('quickAutoPub').checked),
  };
}

async function enqueueAutoBatch(count) {
  toast(`Đang quét Top ${count} tin nóng và đẩy vào hàng đợi render song song...`);
  const r = await fetch('/api/render-batch', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify(Object.assign({count}, commonRenderOpts())),
  });
  const d = await r.json();
  if (!r.ok || !d.ok) { toast('Lỗi: ' + (d.error || r.statusText)); return; }
  toast(`Đã xếp hàng ${d.queued} video render song song!`);
  switchView('radar');
  loadStatus();
}

function updateSelectedCount() {
  $('btnRenderSelected').textContent = `Tạo video các bài đã chọn (${selectedUrls.size})`;
}
function toggleArtSelect(url, checked) {
  if (checked) selectedUrls.add(url); else selectedUrls.delete(url);
  updateSelectedCount();
}
function selectTopRadar(n) {
  selectedUrls.clear();
  radarCache.slice(0, n).forEach(a => selectedUrls.add(a.url));
  document.querySelectorAll('.radar-chk').forEach(el => { el.checked = selectedUrls.has(el.dataset.url); });
  updateSelectedCount();
}

async function renderSelectedArticles() {
  const picked = radarCache.filter(a => selectedUrls.has(a.url));
  if (!picked.length) { toast('Hãy tích chọn ít nhất 1 bài báo (hoặc bấm Chọn Top 3).'); return; }
  const r = await fetch('/api/render-batch', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify(Object.assign({articles: picked}, commonRenderOpts())),
  });
  const d = await r.json();
  if (!r.ok || !d.ok) { toast('Lỗi: ' + (d.error || r.statusText)); return; }
  toast(`Đã đưa ${d.queued} video vào hàng đợi tạo song song!`);
  selectedUrls.clear(); updateSelectedCount();
  document.querySelectorAll('.radar-chk').forEach(el => el.checked = false);
  loadStatus();
}

async function renderOne(url) {
  const art = radarCache.find(a => a.url === url);
  const r = await fetch('/api/render-sample', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify(Object.assign({article_url: url, article_hint: art || null}, commonRenderOpts())),
  });
  const d = await r.json();
  toast(d.ok ? 'Đã thêm video vào hàng đợi render!' : ('Lỗi: ' + d.error));
  loadStatus();
}

async function loadRadar() {
  $('btnScanRadar').disabled = true;
  $('radarList').innerHTML = '<div style="padding:28px;text-align:center;color:var(--label-secondary)">Đang quét 9 báo lớn Việt Nam...</div>';
  try {
    const r = await fetch('/api/radar'); const d = await r.json();
    radarCache = d.articles || [];
    $('radarList').innerHTML = radarCache.length ? radarCache.map((a, idx) => `
      <div class="radar-item">
        <input type="checkbox" class="ios-check radar-chk" data-url="${escapeHtml(a.url)}" ${selectedUrls.has(a.url)?'checked':''} onchange="toggleArtSelect(this.dataset.url, this.checked)">
        <img class="radar-thumb" src="${escapeHtml(a.image_url||'')}" onerror="this.style.opacity='0.15'">
        <div style="min-width:0">
          <div class="tag-row">
            <span class="pill orange">Viral ${a.viral_score}/100</span>
            <span class="pill blue">${escapeHtml(a.source)}</span>
            ${(a.reasons||[]).slice(0,3).map(x => `<span class="pill green">${escapeHtml(x)}</span>`).join('')}
          </div>
          <div class="radar-title">${idx+1}. ${escapeHtml(a.title)}</div>
          <div class="radar-summary">${escapeHtml(a.summary||'')}</div>
        </div>
        <button class="ios-btn sm tinted" onclick='renderOne(${JSON.stringify(a.url)})'>Tạo Video</button>
      </div>`).join('') : '<div style="padding:28px;text-align:center;color:var(--label-secondary)">Không quét được bài mới.</div>';
  } catch (e) { $('radarList').innerHTML = `<div style="padding:24px;color:var(--red)">Lỗi: ${escapeHtml(e)}</div>`; }
  finally { $('btnScanRadar').disabled = false; }
}

/* Videos + Direct Social Publish */
async function loadVideos() {
  try {
    const r = await fetch('/api/videos'); const d = await r.json();
    const vids = d.videos || [];
    $('badgeVideos').textContent = vids.length;
    $('videoGrid').innerHTML = vids.length ? vids.map(v => `
      <div class="video-card">
        <div class="video-stage"><video controls playsinline preload="none" src="${escapeHtml(v.url)}"></video></div>
        <div class="video-meta">
          <div class="tag-row">
            <span class="pill blue">${escapeHtml(v.source||'Studio')}</span>
            ${v.duration_seconds ? `<span class="pill orange">${v.duration_seconds}s</span>` : ''}
            ${v.size_mb ? `<span class="pill green">${v.size_mb} MB</span>` : ''}
          </div>
          <div style="font-weight:700;font-size:15px;line-height:1.35">${escapeHtml(v.title||v.filename)}</div>
          ${v.script ? `<div class="script-preview">${escapeHtml(v.script)}</div>` : ''}
          <div style="display:flex;gap:8px">
            <button class="ios-btn sm primary" style="flex:1" onclick='openPublishSheet(${JSON.stringify(v)})'>Đăng MXH</button>
            <a class="ios-btn sm secondary" href="${escapeHtml(v.url)}" download>Tải</a>
            <button class="ios-btn sm secondary" style="color:var(--red)" onclick='deleteVideo(${JSON.stringify(v.filename)})'>Xóa</button>
          </div>
        </div>
      </div>`).join('') : '<div class="grouped-card card-pad" style="grid-column:1/-1;text-align:center;color:var(--label-secondary)">Chưa có video nào trong output/videos.</div>';
  } catch (e) { console.error(e); }
}

/* Social Accounts Hub */
function renderSocialPlatformList(elId, plat, items) {
  $(elId).innerHTML = items.length ? items.map(a => `
    <div class="grouped-row">
      <div class="row-main">
        <div class="tag-row">
          <span class="row-title" style="font-weight:600">${escapeHtml(a.display_name || a.account_id)}</span>
          <span class="pill ${a.has_credentials?'green':'red'}">${a.has_credentials?'Sẵn sàng token':'Thiếu token'}</span>
          <span class="pill">${escapeHtml(a.auth_mode || '')}</span>
        </div>
        <div class="row-sub">ID: ${escapeHtml(a.account_id)} · Nguồn: ${escapeHtml(a.source || '')} <span id="vmsg-${plat}-${escapeHtml(a.account_id)}"></span></div>
      </div>
      <div style="display:flex;align-items:center;gap:10px">
        <button class="ios-btn sm secondary" onclick='verifyAccount("${plat}", ${JSON.stringify(a.account_id)})'>Kiểm tra sống</button>
        <label class="ios-switch" title="Bật/tắt cho Auto Publish">
          <input type="checkbox" ${a.enabled?'checked':''} onchange='toggleSocial("${plat}", ${JSON.stringify(a.account_id)}, ${JSON.stringify(a.display_name||a.account_id)}, this.checked)'>
          <span class="ios-slider"></span>
        </label>
      </div>
    </div>`).join('') : `<div class="grouped-row"><div class="row-sub">Chưa có tài khoản ${plat} nào. Thêm kết nối ở khung bên dưới.</div></div>`;
}

async function loadSocialAccounts() {
  try {
    const r = await fetch('/api/social/accounts'); const d = await r.json();
    socialCache = d.accounts || {youtube:[], facebook:[], tiktok:[]};
    $('cntFb').textContent = socialCache.facebook.length;
    $('cntYt').textContent = socialCache.youtube.length;
    $('cntTt').textContent = socialCache.tiktok.length;
    renderSocialPlatformList('listFacebook', 'facebook', socialCache.facebook);
    renderSocialPlatformList('listYoutube', 'youtube', socialCache.youtube);
    renderSocialPlatformList('listTiktok', 'tiktok', socialCache.tiktok);
  } catch (e) { toast('Lỗi tải danh sách MXH: ' + e); }
}

async function deleteVideo(filename) {
  if (!confirm('Xóa video ' + filename + '?')) return;
  const r = await fetch('/api/videos/delete', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({filename})});
  const d = await r.json();
  toast(d.ok ? ('Đã xóa ' + filename) : ('Lỗi: ' + d.error));
  loadVideos(); loadStatus();
}

async function verifyAllSocial() {
  $('btnVerifyAll').disabled = true;
  toast('Đang kiểm tra kết nối sống tất cả kênh YT / FB / TikTok...');
  try {
    const r = await fetch('/api/social/verify-all', {method:'POST'});
    const d = await r.json();
    const res = d.results || {};
    let ok = 0, total = 0;
    for (const plat of ['youtube', 'facebook', 'tiktok']) {
      for (const item of (res[plat] || [])) {
        total++; if (item.ok) ok++;
        const slot = document.getElementById(`vmsg-${plat}-${item.account_id}`);
        if (slot) { slot.style.color = item.ok ? 'var(--green)' : 'var(--red)'; slot.textContent = ' · ' + item.message; }
      }
    }
    toast(`Hoàn tất kiểm tra: ${ok}/${total} kênh đang hoạt động tốt!`, 6000);
  } catch (e) { toast('Lỗi kiểm tra: ' + e); }
  finally { $('btnVerifyAll').disabled = false; }
}

async function startOAuthLogin(plat) {
  toast(`Đang mở trình duyệt đăng nhập ${plat.toUpperCase()}... Hoàn tất đăng nhập để tự lưu token.`, 8000);
  try {
    const r = await fetch('/api/social/oauth/login', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({platform: plat})});
    const d = await r.json();
    if (!r.ok || !d.ok) { toast('OAuth lỗi: ' + (d.error || r.statusText), 6000); return; }
    toast(`Đăng nhập ${plat} thành công (${d.count} kênh mới)!`);
    loadSocialAccounts(); loadStatus();
  } catch (e) { toast('Lỗi OAuth: ' + e); }
}

async function verifyAccount(plat, accId) {
  toast(`Đang kiểm tra kết nối thật ${plat}: ${accId}...`);
  const r = await fetch('/api/social/verify', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({platform: plat, account_id: accId}),
  });
  const d = await r.json();
  toast((d.ok ? 'OK: ' : 'LỖI: ') + d.message, 6000);
  const slot = document.getElementById(`vmsg-${plat}-${accId}`);
  if (slot) { slot.style.color = d.ok ? 'var(--green)' : 'var(--red)'; slot.textContent = ' · ' + d.message; }
}

async function toggleSocial(plat, accId, name, enabled) {
  const r = await fetch('/api/social/toggle', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({platform: plat, account_id: accId, display_name: name, enabled}),
  });
  const d = await r.json();
  toast(d.ok ? `${enabled?'Đã bật':'Đã tắt'} Auto-Publish cho ${name}` : ('Lỗi: ' + d.error));
  loadStatus();
}

async function connectFacebook() {
  const r = await fetch('/api/social/connect/facebook', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({access_token: $('fbToken').value, page_id: $('fbPageId').value, auto_enable: true}),
  });
  const d = await r.json();
  if (!r.ok || !d.ok) { toast('Facebook lỗi: ' + (d.error || r.statusText), 6000); return; }
  $('fbToken').value = ''; $('fbPageId').value = '';
  toast(`Đã đồng bộ & kết nối ${d.count} Facebook Page!`);
  loadSocialAccounts(); loadStatus();
}

async function connectYoutube() {
  const r = await fetch('/api/social/connect/youtube', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({token_json: $('ytTokenJson').value, auto_enable: true}),
  });
  const d = await r.json();
  if (!r.ok || !d.ok) { toast('YouTube lỗi: ' + (d.error || r.statusText), 6000); return; }
  $('ytTokenJson').value = '';
  toast(`Đã kết nối kênh YouTube: ${d.display_name}!`);
  loadSocialAccounts(); loadStatus();
}

async function connectTiktok() {
  const r = await fetch('/api/social/connect/tiktok', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({
      username: $('ttUser').value,
      mode: $('ttMode').value,
      access_token: $('ttMode').value === 'oauth' ? $('ttSecret').value : '',
      session_json: $('ttMode').value === 'cookie' ? $('ttSecret').value : '',
      proxy: $('ttProxy').value,
      auto_enable: true,
    }),
  });
  const d = await r.json();
  if (!r.ok || !d.ok) { toast('TikTok lỗi: ' + (d.error || r.statusText), 6000); return; }
  $('ttUser').value = ''; $('ttSecret').value = '';
  toast(`Đã kết nối tài khoản TikTok @${d.username}!`);
  loadSocialAccounts(); loadStatus();
}

/* Direct Publish Sheet */
async function openPublishSheet(video) {
  activePubVideo = video;
  $('pubVideoName').textContent = video.filename;
  $('pubTitle').value = video.title || video.filename;
  $('pubOut').style.display = 'none';
  $('publishSheet').classList.add('open');
  await loadSocialAccounts();
  const rows = [];
  for (const plat of ['youtube', 'facebook', 'tiktok']) {
    for (const a of (socialCache[plat] || [])) {
      if (!a.has_credentials) continue;
      rows.push(`<div class="grouped-row">
        <label style="display:flex;align-items:center;gap:10px;cursor:pointer;flex:1">
          <input type="checkbox" class="ios-check pub-target-chk" data-plat="${plat}" data-id="${escapeHtml(a.account_id)}" ${a.enabled?'checked':''}>
          <div><div class="row-title">${escapeHtml(a.display_name||a.account_id)}</div><div class="row-sub">${plat.toUpperCase()} · ${escapeHtml(a.account_id)}</div></div>
        </label>
        <span class="pill green">Sẵn sàng</span>
      </div>`);
    }
  }
  $('pubTargetsList').innerHTML = rows.length ? rows.join('') : '<div class="grouped-row"><div class="row-sub">Chưa có tài khoản nào có token hợp lệ. Vào mục Kết nối MXH để thêm.</div></div>';
}
function closePublishSheet() { $('publishSheet').classList.remove('open'); }

async function submitDirectPublish() {
  if (!activePubVideo) return;
  const targets = [];
  document.querySelectorAll('.pub-target-chk:checked').forEach(el => targets.push({platform: el.dataset.plat, account_id: el.dataset.id}));
  if (!targets.length) { toast('Hãy chọn ít nhất 1 kênh để đăng.'); return; }
  $('btnConfirmPub').disabled = true;
  const out = $('pubOut'); out.style.display = 'block'; out.textContent = `Đang đăng ${activePubVideo.filename} lên ${targets.length} kênh...`;
  try {
    const r = await fetch('/api/social/publish-video', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({
        filename: activePubVideo.filename,
        title: $('pubTitle').value,
        caption: $('pubTitle').value,
        hashtags: $('pubTags').value,
        targets,
        dry_run: $('pubDryRun').checked,
      }),
    });
    const d = await r.json();
    out.textContent = JSON.stringify(d, null, 2);
    toast(d.ok ? 'Đăng video hoàn tất!' : 'Có lỗi khi đăng — xem chi tiết bên dưới.');
    loadStatus();
  } catch (e) { out.textContent = 'Lỗi: ' + e; }
  finally { $('btnConfirmPub').disabled = false; }
}

/* Settings Sheet */
const DEFAULT_SOURCES = ['VnExpress','Dân Trí','Tuổi Trẻ','Thanh Niên','Vietnamnet','Kênh 14','Znews','Soha','Người Đưa Tin','Tiền Phong','Người Lao Động'];
async function openSettings() {
  $('settingsSheet').classList.add('open');
  try {
    const r = await fetch('/api/settings'); const d = await r.json();
    currentSettings = d.settings || {};
    const ns = currentSettings.news_sources || {};
    $('sourcesList').innerHTML = DEFAULT_SOURCES.map(name => `<div class="grouped-row"><div class="row-main"><div class="row-title">${escapeHtml(name)}</div></div><label class="ios-switch"><input type="checkbox" class="src-chk" data-src="${escapeHtml(name)}" ${(!ns[name]||ns[name].enabled!==false)?'checked':''}><span class="ios-slider"></span></label></div>`).join('');
    const cr = currentSettings.crawl || {};
    $('fMustKw').value = cr.must_keywords || ''; $('fAvoidKw').value = cr.avoid_keywords || '';
    $('fRecency').value = cr.recency_hours || 24; $('fRequireImg').checked = cr.require_image !== false; $('fViralGate').checked = cr.viral_gate_enabled !== false;
    const sc = currentSettings.script || {};
    $('sDuration').value = sc.target_seconds || 36; if (sc.style) $('sStyle').value = sc.style;
    const vd = currentSettings.video || {};
    pickAccent(vd.branded_overlay_color || '#C02746');
    $('vLabel').value = vd.branded_overlay_label || 'TIN NÓNG 24H';
    if (vd.voice) $('vVoice').value = vd.voice;
    $('vCutSec').value = vd.scene_cut_seconds || vd.image_per_segment || 2.4;
    $('vSpeed').value = vd.voice_speed || 100;
    $('vKaraoke').checked = vd.karaoke_captions !== false; $('vKenBurns').checked = vd.ken_burns !== false;
    const sch = currentSettings.schedule || {};
    $('scMode').value = sch.publish_mode || 'auto'; $('scPerAccount').value = sch.videos_per_account ?? 1;
    $('scConcurrent').value = sch.concurrent_jobs ?? 2; $('scDryRun').checked = !!sch.dry_run;
    const px = currentSettings.proxy || {};
    $('pEnabled').checked = !!px.enabled; $('pUrl').value = px.url || px.api_key || '';
  } catch (e) { toast('Lỗi đọc cài đặt: ' + e); }
}
function closeSettings() { $('settingsSheet').classList.remove('open'); }
async function saveSettings() {
  const ns = Object.assign({}, currentSettings.news_sources || {});
  document.querySelectorAll('.src-chk').forEach(el => { ns[el.dataset.src] = Object.assign({}, ns[el.dataset.src]||{}, {enabled: el.checked}); });
  const payload = {
    news_sources: ns,
    crawl: Object.assign({}, currentSettings.crawl||{}, {must_keywords:$('fMustKw').value.trim(), avoid_keywords:$('fAvoidKw').value.trim(), recency_hours:parseInt($('fRecency').value||'24',10), require_image:$('fRequireImg').checked, viral_gate_enabled:$('fViralGate').checked}),
    script: Object.assign({}, currentSettings.script||{}, {target_seconds:parseInt($('sDuration').value||'36',10), style:$('sStyle').value}),
    video: Object.assign({}, currentSettings.video||{}, {branded_overlay_color:$('vAccentColor').value, banner_color:$('vAccentColor').value, branded_overlay_label:$('vLabel').value.trim()||'TIN NÓNG 24H', voice:$('vVoice').value, scene_cut_seconds:parseFloat($('vCutSec').value||'2.4'), image_per_segment:parseFloat($('vCutSec').value||'2.4'), voice_speed:parseInt($('vSpeed').value||'100',10), karaoke_captions:$('vKaraoke').checked, ken_burns:$('vKenBurns').checked}),
    schedule: Object.assign({}, currentSettings.schedule||{}, {publish_mode:$('scMode').value, videos_per_account:parseInt($('scPerAccount').value||'1',10), concurrent_jobs:parseInt($('scConcurrent').value||'2',10), dry_run:$('scDryRun').checked}),
    proxy: Object.assign({}, currentSettings.proxy||{}, {enabled:$('pEnabled').checked, url:$('pUrl').value.trim()}),
  };
  const r = await fetch('/api/settings', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
  const d = await r.json();
  if (!r.ok || !d.ok) { toast('Lỗi lưu: ' + (d.error || r.statusText)); return; }
  closeSettings(); toast('Đã lưu cài đặt đồng bộ xuống AppConfig!');
}

/* HF Deploy */
async function deployHF() {
  $('btnDeploy').disabled = true;
  const out = $('deployOut'); out.style.display = 'block'; out.textContent = 'Đang tạo Space Private, đóng gói Ban Mai TTS + cloud_state & đẩy Docker... (mất khoảng 1–2 phút)';
  try {
    const r = await fetch('/api/deploy-hf', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({token:$('hfToken').value.trim(), space_name:$('hfSpace').value.trim(), interval_minutes:parseInt($('hfInterval').value||'120',10), sync_state:$('hfSyncState').checked})});
    const d = await r.json(); out.textContent = JSON.stringify(d, null, 2);
    toast(d.ok ? 'Deploy Cloud thành công! Chờ HF build Docker 3–5 phút.' : ('Lỗi: ' + d.error));
  } catch (e) { out.textContent = 'Lỗi: ' + e; }
  finally { $('btnDeploy').disabled = false; }
}

loadStatus();
loadVideos();
setInterval(loadStatus, 6000);
</script>
</body>
</html>
"""
