"""局域网双机协同 - 网页版图形界面.

用标准库 http.server 在 127.0.0.1 提供一个本地配置界面, 自动打开系统默认浏览器.
零 GUI 依赖 (不需要 tkinter / Tcl / PySide), 在所有 Windows 版本上行为一致.
任何引擎错误都会显示在页面上, 不会导致程序闪退.
"""
from __future__ import annotations

import json
import logging
import queue
import re
import socket
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import version

log = logging.getLogger("webui")


class MemoryLogHandler(logging.Handler):
    """收集最近若干条日志, 供网页轮询显示."""

    def __init__(self, capacity: int = 300) -> None:
        super().__init__()
        self.capacity = capacity
        self.records: list[str] = []
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = f"{self.format(record)}"
        except Exception:
            line = record.getMessage()
        with self._lock:
            self.records.append(line)
            if len(self.records) > self.capacity:
                del self.records[: len(self.records) - self.capacity]

    def snapshot(self) -> list[str]:
        with self._lock:
            return list(self.records)


class _CompatRoot:
    """托盘回调会调用 gui.root.after(...), 这里提供等价的即时代理."""

    def __init__(self, ui: "WebUI") -> None:
        self.ui = ui

    def after(self, _ms: int, fn) -> None:
        try:
            fn()
        except Exception:
            log.exception("compat after callback failed")


HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>局域网双机协同</title>
<style>
:root{--bg:#f5f6f8;--card:#fff;--line:#e3e6ec;--text:#1f2430;--muted:#6b7280;
--accent:#2563eb;--ok:#16a34a;--warn:#d97706;--err:#dc2626;--soft:#eef2ff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif}
header{background:var(--card);border-bottom:1px solid var(--line);padding:16px 24px;
display:flex;align-items:center;gap:14px;flex-wrap:wrap}
header h1{font-size:18px;margin:0;font-weight:650}
.badge{font-size:12px;padding:3px 10px;border-radius:20px;background:var(--soft);color:var(--accent)}
.wrap{max-width:1180px;margin:20px auto;padding:0 20px;display:grid;
grid-template-columns:1fr 1fr;gap:18px;align-items:start}
@media(max-width:900px){.wrap{grid-template-columns:1fr}}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;
padding:18px 20px;margin-bottom:18px;box-shadow:0 1px 2px rgba(16,24,40,.04)}
.card h2{font-size:15px;margin:0 0 14px;font-weight:650;display:flex;align-items:center;gap:8px}
.card h2 small{font-weight:400;color:var(--muted);font-size:12px}
.kv{display:grid;grid-template-columns:96px 1fr;gap:8px 12px;font-size:13px}
.kv dt{color:var(--muted)}
.kv dd{margin:0;font-weight:500}
label{display:block;font-size:12px;color:var(--muted);margin:0 0 4px}
.field{margin-bottom:12px}
input[type=text],input[type=number],select,textarea{width:100%;padding:8px 10px;border:1px solid var(--line);
border-radius:8px;background:#fff;color:var(--text);font:inherit;font-size:13px}
input:focus,select:focus,textarea:focus{outline:2px solid #bfdbfe;border-color:var(--accent)}
textarea{resize:vertical;min-height:58px;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px}
.hint{font-size:11px;color:var(--muted);margin-top:3px}
.row{display:grid;grid-template-columns:1fr 1fr;gap:12px}
button{border:1px solid var(--line);background:#fff;color:var(--text);padding:8px 14px;
border-radius:8px;cursor:pointer;font:inherit;font-size:13px;transition:.15s}
button:hover{border-color:var(--accent);color:var(--accent)}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff}
button.primary:hover{background:#1d4ed8;color:#fff}
button.danger{color:var(--err)}
button:disabled{opacity:.55;cursor:not-allowed}
.btns{display:flex;gap:8px;flex-wrap:wrap;margin-top:6px}
.msg{margin-top:12px;padding:10px 12px;border-radius:8px;font-size:13px;display:none;
white-space:pre-wrap;max-height:300px;overflow:auto}
.msg.ok{display:block;background:#ecfdf5;color:#065f46;border:1px solid #a7f3d0}
.msg.err{display:block;background:#fef2f2;color:#991b1b;border:1px solid #fecaca}
pre.log{background:#111827;color:#d1d5db;border-radius:8px;padding:12px;height:260px;
overflow:auto;font:12px/1.5 ui-monospace,Menlo,Consolas,monospace;white-space:pre-wrap;word-break:break-all}
.help{font-size:13px;color:#374151}
.help li{margin-bottom:6px}
.help code{background:var(--soft);padding:1px 5px;border-radius:4px;font-size:12px}
.pill{display:inline-block;font-size:11px;padding:2px 8px;border-radius:6px;background:var(--soft);color:var(--accent)}
.checkline{display:flex;align-items:center;gap:8px;margin:4px 0 14px}
.checkline input{width:auto}
details.advanced{margin:4px 0 14px;padding:8px 12px;border:1px solid #e5e7eb;border-radius:8px;background:#fafafa}
details.advanced summary{cursor:pointer;font-size:13px;color:var(--muted)}
details.advanced .field{margin-top:10px}
footer{text-align:center;color:var(--muted);font-size:12px;padding:8px 0 28px}
</style>
</head>
<body>
<header>
  <h1>局域网双机协同</h1>
  <span class="badge" id="roleBadge">加载中…</span>
  <span class="badge" id="connBadge">加载中…</span>
  <span style="margin-left:auto;font-size:12px;color:var(--muted)" id="cfgPath"></span>
</header>

<div class="wrap">
  <div>
    <div class="card">
      <h2>运行状态 <small>每 2 秒自动刷新</small></h2>
      <dl class="kv">
        <dt>引擎</dt><dd id="stEngine">—</dd>
        <dt>连接</dt><dd id="stConn">—</dd>
        <dt>当前焦点</dt><dd id="stOwner">—</dd>
        <dt>键鼠接管</dt><dd id="stCapture">—</dd>
        <dt>切换模式</dt><dd id="stSwitchMode">—</dd>
        <dt>角色</dt><dd id="stRole">—</dd>
      </dl>
      <div class="btns">
        <button onclick="act('switch')">切换到对端</button>
        <button onclick="act('switch_local')">切回本机</button>
        <button onclick="act('start')">启动 / 重连</button>
        <button onclick="act('stop')">停止</button>
        <button class="danger" onclick="act('quit')">退出程序</button>
      </div>
      <div class="msg" id="actMsg"></div>
      <div class="msg" id="switchNotice"></div>
    </div>

    <div class="card">
      <h2>配置 <small>修改后点「保存并启动」，即时生效</small></h2>
      <form id="cfgForm" onsubmit="saveCfg(event)">
        <div class="row">
          <div class="field"><label>角色</label>
            <select id="f_role"><option value="server">server（Windows 服务端，监听）</option>
            <option value="client">client（主动连接对端）</option></select>
            <div class="hint">Windows 台式机固定选 server</div></div>
          <div class="field"><label>通信口令</label>
            <input type="text" id="f_token" placeholder="两端必须完全一致">
            <div class="hint">必填，且与 Mac 端相同</div></div>
        </div>
        <div class="row">
          <div class="field"><label>本机名称</label><input type="text" id="f_name"></div>
          <div class="field"><label>对端名称</label><input type="text" id="f_peer_name"></div>
        </div>
        <div class="row">
          <div class="field"><label>切换热键</label><input type="text" id="f_hotkey">
            <div class="hint">如 ctrl+alt+f12</div></div>
          <div class="field"><label>端口</label><input type="number" id="f_port" min="1" max="65535"></div>
        </div>
        <div class="row">
          <div class="field"><label>监听地址</label><input type="text" id="f_listen_host">
            <div class="hint">server 端填 0.0.0.0</div></div>
          <div class="field"><label>对端 IP</label><input type="text" id="f_peer_ip">
            <div class="hint">仅 client 端需要</div></div>
        </div>
        <div class="field"><label>文件接收目录</label>
          <input type="text" id="f_inbox_dir" placeholder="留空则使用用户数据目录下的 inbox">
        </div>
        <div class="field"><label>协同模式</label>
          <select id="f_display_mode" onchange="updateModeHint()">
            <option value="builtin">单屏切换：内置 DDC（无需安装任何工具）</option>
            <option value="command">单屏切换：外部命令 ControlMyMonitor.exe</option>
            <option value="span">跨屏协同：两台机器各显示各的屏，鼠标滑边缘切换</option>
          </select>
          <div class="hint" id="modeHint">内置方式由程序直接调用 Windows 自带的 DDC/CI 接口切换输入源，不用下载 exe、不用填命令。</div></div>
        <div class="field" id="spanPosField" style="display:none"><label>对端屏幕位于本机屏幕的</label>
          <select id="f_span_position">
            <option value="right">右侧（鼠标往右滑进入对端）</option>
            <option value="left">左侧（鼠标往左滑进入对端）</option>
            <option value="top">上方（鼠标往上滑进入对端）</option>
            <option value="bottom">下方（鼠标往下滑进入对端）</option>
          </select>
          <div class="hint"><b>两端填相反方向</b>（各自说"对端在我哪侧"）：例如 Windows 在 Mac 左边，Mac 端选 left、Windows 端选 right。切换后光标会从交界边缘继续，按 F12 也可以随时来回切。</div></div>
        <div id="ddcFields">
        <div class="row">
          <div class="field"><label>切到 Mac 的输入源值（VCP 60）</label>
            <input type="number" id="f_value_peer" min="0" max="255" placeholder="如 17">
            <div class="hint">屏幕显示 Mac 时，点「探测显示器」读到的当前值</div></div>
          <div class="field"><label>切回 Windows 的输入源值（VCP 60）</label>
            <input type="number" id="f_value_local" min="0" max="255" placeholder="如 15">
            <div class="hint">屏幕显示 Windows 时读到的当前值</div></div>
        </div>
        <div class="field"><label>目标显示器</label>
          <select id="f_monitor"><option value="">自动（主显示器 / 唯一外接屏）</option></select>
          <div class="hint">多台显示器时先点「探测显示器」，再从下拉里选</div></div>
        <details class="advanced">
          <summary>外部命令（仅上面选「外部命令」时需要，内置方式可全部留空）</summary>
          <div class="field"><label>切换命令 A：切到对端输入源</label>
            <textarea id="f_command_to_peer" placeholder="&quot;C:\Tools\ControlMyMonitor.exe&quot; /SetValue &quot;\\.\DISPLAY1\Monitor0&quot; 60 18"></textarea>
            <div class="hint">把显示器切到 Mac 输入源（VCP 60）。</div></div>
          <div class="field"><label>切换命令 B：切回本机输入源</label>
            <textarea id="f_command_to_local" placeholder="&quot;C:\Tools\ControlMyMonitor.exe&quot; /SetValue &quot;\\.\DISPLAY1\Monitor0&quot; 60 17"></textarea>
            <div class="hint">把显示器切到 Windows 输入源（代切时用）。</div></div>
        </details>
        </div><!-- /ddcFields -->
        <label class="checkline" id="proxySwitchLine"><input type="checkbox" id="f_proxy_switch"> 由对端代切显示器（Mac 端勾选，本机无需安装任何 DDC 工具）</label>
        <label class="checkline"><input type="checkbox" id="f_clipboard_sync"> 启用文字 / 文件剪贴板同步</label>
        <div class="btns">
          <button type="submit" class="primary">保存并启动 / 重启</button>
          <button type="button" onclick="genToken()">生成随机口令</button>
          <button type="button" onclick="testIt('connection')">测试网络连通</button>
          <button type="button" onclick="testIt('probe')">探测显示器 / 输入源值</button>
          <button type="button" onclick="testIt('display')">测试切换（会切屏）</button>
        </div>
      </form>
      <div class="msg" id="cfgMsg"></div>
    </div>
  </div>

  <div>
    <div class="card">
      <h2>运行日志 <small>最近 300 条</small></h2>
      <pre class="log" id="logBox">加载中…</pre>
      <div class="btns"><button onclick="loadState()">立即刷新</button>
      <button onclick="clearLog()">清空显示</button></div>
    </div>
    <div class="card">
      <h2>使用说明</h2>
      <ul class="help">
        <li><span class="pill">★</span> <b>跨屏协同模式</b>：两端都选「跨屏协同」，Mac 自带屏与 Windows 屏各显示各的桌面，<b>不切显示器输入源</b>。「对端屏幕位于本机屏幕的」<b>两端填相反方向</b>（各自说"对端在我哪侧"：例如 Windows 在 Mac 左边，Mac 端选 left、Windows 端选 right）。鼠标滑到 Mac 屏边缘再继续往外推一小段即切到 Windows；在 Windows 上把鼠标推到交界边缘继续推即切回 Mac。F12 热键、「切回本机」按钮在两种模式下都可用，文字/文件剪贴板照常双向同步。</li>
        <li><span class="pill">1</span> 两端填写<b>完全相同的通信口令</b>；Windows 用 server，Mac 用 client 并填 Windows 的 IP。</li>
        <li><span class="pill">2</span> 端口默认 <code>47800</code>，Windows 防火墙需放行该端口入站。</li>
        <li><span class="pill">3</span> 显示器 OSD 菜单开启 <b>DDC/CI</b>，视频线直连（DisplayLink 扩展坞不传 DDC）。点「探测显示器」列出显示器与 <b>VCP 60 当前输入源值</b>；<b>内置方式不需要下载任何 exe</b>。用显示器 OSD 按键切到 Mac 再探测一次 = 值 A，切回 Windows = 值 B。</li>
        <li><span class="pill">4</span> <b>Windows 端</b>选「内置 DDC」，把值 A 填进「切到 Mac」、值 B 填进「切回 Windows」；<b>Mac 端</b>勾选「由对端代切显示器」、两条命令留空，无需安装 BetterDisplay / m1ddc。</li>
        <li><span class="pill">5</span> 按热键（默认 <code>Ctrl+Alt+F12</code>）或点「切换到对端」。<b>只有切换确认成功后才转移焦点并接管键鼠</b>；失败、超时、断线、停止都保持本机键鼠正常，结果见「最近切换结果」。</li>
        <li><span class="pill">6</span> 关闭本网页<b>不会</b>退出程序；要退出点「退出程序」或托盘菜单。若感觉键鼠异常，点「切回本机」或「停止」立即恢复。</li>
        <li><span class="pill">7</span> ⚠️「测试切换」会<b>真的写入 VCP 60</b>，屏幕可能立刻切走、本机变黑屏，属正常现象；请先用只读的「探测显示器」确认两个值。</li>
        <li>配置文件：<span id="cfgPath2" class="pill">—</span></li>
      </ul>
    </div>
  </div>
</div>
<footer>本界面仅监听 127.0.0.1，不对外网开放 · 版本 {version}</footer>

<script>
let formLoaded = false;
const $ = id => document.getElementById(id);

function updateModeHint() {
  const m = $('f_display_mode') ? $('f_display_mode').value : 'builtin';
  const span = (m === 'span');
  const ddc = $('ddcFields');
  if (ddc) ddc.style.display = span ? 'none' : '';
  const pos = $('spanPosField');
  if (pos) pos.style.display = span ? '' : 'none';
  const proxy = $('proxySwitchLine');
  if (proxy) proxy.style.display = span ? 'none' : '';
  const hint = $('modeHint');
  if (hint) hint.textContent = span
    ? '跨屏模式：两台机器各显示各的屏，不切显示器输入源。鼠标滑到屏幕边缘即切到对端，按 F12 也可来回切；文字/文件剪贴板继续双向同步。'
    : (m === 'command'
      ? '外部命令方式：请填写下面两条 ControlMyMonitor 命令。'
      : '内置方式由程序直接调用 Windows 自带的 DDC/CI 接口切换输入源，不用下载 exe、不用填命令。');
  const t = document.querySelector('button[onclick="testIt(\'display\')"]');
  if (t) t.style.display = span ? 'none' : '';
}

function showMsg(id, text, ok) {
  const el = $(id);
  el.textContent = text;
  el.className = 'msg ' + (ok ? 'ok' : 'err');
}
function collect() {
  return {
    role: $('f_role').value,
    name: $('f_name').value.trim(),
    peer_name: $('f_peer_name').value.trim(),
    token: $('f_token').value.trim(),
    hotkey: $('f_hotkey').value.trim(),
    network: {
      listen_host: $('f_listen_host').value.trim() || '0.0.0.0',
      peer_ip: $('f_peer_ip').value.trim(),
      port: parseInt($('f_port').value, 10) || 47800
    },
    inbox_dir: $('f_inbox_dir').value.trim(),
    clipboard_sync: $('f_clipboard_sync').checked,
    display: {
      mode: $('f_display_mode').value,
      monitor: $('f_monitor').value,
      value_peer: $('f_value_peer').value.trim(),
      value_local: $('f_value_local').value.trim(),
      command_to_peer: $('f_command_to_peer').value.trim(),
      command_to_local: $('f_command_to_local').value.trim(),
      proxy_switch: $('f_proxy_switch').checked,
      span_position: $('f_span_position').value
    }
  };
}
function setMonitorOptions(list, selected) {
  const sel = $('f_monitor');
  const cur = selected !== undefined ? selected : sel.value;
  sel.innerHTML = '';
  const o0 = document.createElement('option');
  o0.value = ''; o0.textContent = '自动（主显示器 / 唯一外接屏）';
  sel.appendChild(o0);
  (list || []).forEach(m => {
    const o = document.createElement('option');
    o.value = m.key;
    o.textContent = m.description + ' [' + m.key + '] 当前值 ' +
      (m.current === null || m.current === undefined ? '读取失败' : m.current);
    sel.appendChild(o);
  });
  sel.value = cur || '';
  if (sel.selectedIndex < 0) sel.selectedIndex = 0;
}
function fill(c) {
  if (formLoaded) return;
  $('f_role').value = c.role || 'server';
  $('f_name').value = c.name || '';
  $('f_peer_name').value = c.peer_name || '';
  $('f_token').value = c.token || '';
  $('f_hotkey').value = c.hotkey || '';
  const n = c.network || {};
  $('f_listen_host').value = n.listen_host || '0.0.0.0';
  $('f_peer_ip').value = n.peer_ip || '';
  $('f_port').value = n.port || 47800;
  $('f_inbox_dir').value = c.inbox_dir || '';
  $('f_clipboard_sync').checked = c.clipboard_sync !== false;
  const d = c.display || {};
  $('f_display_mode').value = d.mode || 'builtin';
  $('f_value_peer').value = d.value_peer === undefined || d.value_peer === null ? '' : d.value_peer;
  $('f_value_local').value = d.value_local === undefined || d.value_local === null ? '' : d.value_local;
  $('f_command_to_peer').value = d.command_to_peer || '';
  $('f_command_to_local').value = d.command_to_local || '';
  $('f_proxy_switch').checked = !!d.proxy_switch;
  $('f_span_position').value = d.span_position || 'right';
  setMonitorOptions(window.__monitors || [], d.monitor || '');
  updateModeHint();
  formLoaded = true;
}
async function loadState() {
  try {
    const r = await fetch('/api/state');
    const d = await r.json();
    const s = d.status || {};
    $('stEngine').textContent = s.engine || '—';
    $('stConn').textContent = s.connection || '—';
    $('stOwner').textContent = s.owner || '—';
    $('stCapture').textContent = s.capture || '—';
    $('stSwitchMode').textContent = s.switch_mode || '—';
    $('stRole').textContent = s.role || '—';
    const noticeEl = $('switchNotice');
    if (s.notice) {
      noticeEl.textContent = '最近切换结果：' + s.notice;
      noticeEl.className = 'msg ' + (s.notice_ok ? 'ok' : 'err');
    } else {
      noticeEl.textContent = '';
      noticeEl.className = 'msg';
    }
    $('roleBadge').textContent = s.role || '';
    $('connBadge').textContent = s.connection || '';
    $('cfgPath').textContent = d.config_path || '';
    $('cfgPath2').textContent = d.config_path || '';
    if (d.first_run) showMsg('cfgMsg', '首次运行：请填写通信口令等配置，然后点「保存并启动」。', true);
    if (d.setup_error) showMsg('cfgMsg', '引擎初始化提示：' + d.setup_error, false);
    fill(d.config || {});
    const lines = d.logs || [];
    $('logBox').textContent = lines.length ? lines.join('\n') : '（暂无日志）';
    $('logBox').scrollTop = $('logBox').scrollHeight;
  } catch (e) {
    $('logBox').textContent = '无法读取状态：' + e;
  }
}
async function saveCfg(ev) {
  ev.preventDefault();
  const cfg = collect();
  showMsg('cfgMsg', '正在保存并重启引擎…', true);
  try {
    const r = await fetch('/api/config', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({config: cfg})});
    const d = await r.json();
    showMsg('cfgMsg', d.message || (d.ok ? '已保存' : '保存失败'), !!d.ok);
    formLoaded = false; loadState(); formLoaded = true;
  } catch (e) { showMsg('cfgMsg', '保存失败：' + e, false); }
}
async function act(a) {
  try {
    const r = await fetch('/api/action', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({action: a})});
    const d = await r.json();
    showMsg('actMsg', d.message || (d.ok ? '已执行' : '执行失败'), !!d.ok);
    loadState();
  } catch (e) { showMsg('actMsg', '操作失败：' + e, false); }
}
async function testIt(kind) {
  const cfg = collect();
  showMsg('cfgMsg', kind === 'probe' ? '正在探测显示器（只读，不会切换输入源）…' : '正在测试…', true);
  try {
    const r = await fetch('/api/test', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({kind: kind, host: cfg.network.peer_ip || cfg.network.listen_host,
        port: cfg.network.port, cmd: cfg.display.command_to_peer,
        cmd_local: cfg.display.command_to_local,
        mode: cfg.display.mode, monitor: cfg.display.monitor,
        value_peer: cfg.display.value_peer})});
    const d = await r.json();
    if (kind === 'probe' && d.monitors) {
      window.__monitors = d.monitors;
      setMonitorOptions(d.monitors, $('f_monitor').value);
    }
    showMsg('cfgMsg', d.message || '', !!d.ok);
  } catch (e) { showMsg('cfgMsg', '测试失败：' + e, false); }
}
function genToken() {
  const a = new Uint8Array(16); crypto.getRandomValues(a);
  $('f_token').value = Array.from(a, b => b.toString(16).padStart(2,'0')).join('');
  showMsg('cfgMsg', '已生成新口令，记得在 Mac 端填同样的值，然后点「保存并启动」。', true);
}
function clearLog() { $('logBox').textContent = '（已清空显示，日志仍在记录）'; }
loadState(); setInterval(loadState, 2000);
</script>
</body>
</html>
"""

# 版本号注入: 让用户一眼看出自己跑的是不是最新包.
HTML = HTML.replace("{version}", version.VERSION_STRING)


class WebUI:
    def __init__(self, app, first_run: bool = False, port: int = 47801,
                 on_quit=None) -> None:
        self.app = app
        self.first_run = first_run
        self.on_quit = on_quit
        self.events: queue.Queue = queue.Queue()
        self.root = _CompatRoot(self)
        self._stop = threading.Event()
        self._log_handler = MemoryLogHandler()
        self._log_handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        logging.getLogger().addHandler(self._log_handler)

        self.server = None
        self.port = 0
        for candidate in range(port, port + 12):
            try:
                self.server = self._make_server(candidate)
                self.port = candidate
                break
            except OSError:
                continue
        if self.server is None:
            # 兜底: 端口全被占用时让系统分配一个空闲端口.
            # 端口问题绝不能让整个程序起不来 —— 之前的写法直接抛
            # RuntimeError, 在 pythonw 下就是"闪一下消失、网页打不开".
            try:
                self.server = self._make_server(0)
                self.port = self.server.server_address[1]
            except OSError as exc:
                raise RuntimeError("无法启动本地界面服务：%s" % exc) from exc
            log.warning("端口 %s-%s 均被占用, 已改用 %s",
                        port, port + 11, self.port)

    def _make_server(self, port: int) -> ThreadingHTTPServer:
        srv = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
        srv.daemon_threads = True
        srv.ui = self
        return srv

    # ---------- 供 app / tray 调用 ----------
    def quit(self) -> None:
        self._stop.set()
        # 后台常驻模式下 run() 不在等待 _stop, 由菜单栏回调负责结束主循环
        if self.on_quit is not None:
            try:
                self.on_quit()
            except Exception:
                log.exception("quit callback failed")

    def show(self) -> None:
        try:
            webbrowser.open(f"http://127.0.0.1:{self.port}/")
        except Exception:
            pass

    def start_serving(self, open_browser: bool = True) -> None:
        """只启动 HTTP 服务线程, 不占用主循环 (供后台常驻模式复用)."""
        url = f"http://127.0.0.1:{self.port}/"
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        log.info("web ui listening on %s", url)
        # 控制台输出必须是纯 ASCII: start.bat 会把 stdout 重定向到 start.log,
        # Windows 默认控制台编码 (cp1252 / GBK) 打印中文会抛
        # UnicodeEncodeError, 导致整个进程在界面启动前退出.
        # 托盘模式用 pythonw.exe 启动, 根本没有 stdout, print 会抛异常,
        # 所以整段必须包在 try 里, 打印失败不能影响服务启动.
        try:
            print("=" * 56)
            print("  LanSwitch is running in the background")
            print(f"  Config page: {url}")
            print("  Open the URL above if the browser did not start.")
            print("  To quit: tray menu, or the Exit button on the page.")
            print("=" * 56)
        except Exception:
            pass
        if open_browser:
            try:
                webbrowser.open(url)
            except Exception:
                pass

    def open_browser(self) -> None:
        """供托盘菜单调用: 打开配置页."""
        try:
            webbrowser.open(f"http://127.0.0.1:{self.port}/")
        except Exception:
            pass

    def wait_stopped(self) -> None:
        """降级模式: 没有托盘图标时主线程用这个常驻.

        网页上的「退出程序」会调用 quit() -> _stop.set(), 循环随之结束,
        用户不会被困在一个只能靠任务管理器结束的进程里.
        """
        try:
            while not self._stop.wait(1.0):
                pass
        except KeyboardInterrupt:
            pass

    def stop(self) -> None:
        """停引擎、停 HTTP 服务、摘掉内存日志 handler (幂等)."""
        try:
            self.app.shutdown()
        except Exception:
            log.exception("shutdown failed")
        self.server.shutdown()
        try:
            # 释放监听 socket, 否则同一进程内反复启停会留下未关闭的句柄.
            self.server.server_close()
        except Exception:
            log.exception("server_close failed")
        logging.getLogger().removeHandler(self._log_handler)

    def run(self) -> None:
        self.start_serving()
        try:
            while not self._stop.wait(0.5):
                pass
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()

    # ---------- HTTP API ----------
    def state(self) -> dict:
        try:
            cfg = json.loads(self.app.config_path.read_text(encoding="utf-8"))
        except Exception:
            cfg = self.app.config
        # 旧配置升级: 补上新字段的默认值, 让网页复选框与 App 实际行为一致.
        display = cfg.setdefault("display", {})
        display.setdefault("command_to_peer", "")
        display.setdefault("command_to_local", "")
        display.setdefault("proxy_switch", sys.platform == "darwin")
        # 内置 DDC 是默认切换方式: 无需下载/配置 ControlMyMonitor.exe
        display.setdefault("mode", "builtin")
        display.setdefault("monitor", "")
        display.setdefault("value_peer", "")
        display.setdefault("value_local", "")
        display.setdefault("span_position", "right")
        return {
            "status": self.app.status(),
            "config": cfg,
            "config_path": str(self.app.config_path),
            "first_run": self.first_run,
            "setup_error": str(self.app.setup_error) if self.app.setup_error else "",
            "logs": self._log_handler.snapshot(),
        }

    def save_config(self, cfg: dict) -> dict:
        if not isinstance(cfg, dict):
            return {"ok": False, "message": "配置格式错误"}
        for key in ("role", "name", "peer_name", "token", "network", "display"):
            if key not in cfg:
                return {"ok": False, "message": f"缺少配置项：{key}"}
        try:
            cfg["network"]["port"] = int(cfg["network"].get("port", 47800))
        except (TypeError, ValueError, KeyError):
            return {"ok": False, "message": "端口必须是数字"}
        try:
            self.app.config_path.write_text(
                json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            return {"ok": False, "message": f"配置写入失败：{exc}"}

        self.first_run = False
        if not self.app.is_config_ready(cfg):
            try:
                self.app.shutdown()
            except Exception:
                pass
            self.app._apply_config(cfg)
            return {"ok": True, "message": "配置已保存。口令（客户端还需对端 IP）填完整后点「保存并启动」即可运行。"}
        try:
            self.app.restart(cfg)
        except Exception as exc:
            log.exception("restart failed")
            return {"ok": True, "message": f"配置已保存，但引擎启动失败：{exc}"}
        return {"ok": True, "message": "配置已保存，引擎已重启。"}

    def action(self, name: str) -> dict:
        try:
            if name == "quit":
                self.quit()
                return {"ok": True, "message": "正在退出程序…"}
            if name == "stop":
                self.app.shutdown()
                return {"ok": True, "message": "已停止引擎"}
            if name == "start":
                if not self.app.is_config_ready(self.app.config):
                    return {"ok": False, "message": "配置尚未填写完整，请先在左侧保存配置"}
                if self.app.net is None or self.app.backend is None:
                    self.app.setup()
                self.app.start(background=True)
                return {"ok": True, "message": "引擎已启动"}
            if name == "switch":
                self.app.on_hotkey()
                return {"ok": True, "message": "已发起切换，结果请看下方的「最近切换结果」。"}
            if name == "switch_local":
                self.app.switch_to_local()
                return {"ok": True, "message": "已发起切回本机，结果请看下方的「最近切换结果」。"}
            return {"ok": False, "message": f"未知操作：{name}"}
        except Exception as exc:
            log.exception("action %s failed", name)
            return {"ok": False, "message": f"操作失败：{exc}"}

    @staticmethod
    def _find_exe(*commands: str) -> str:
        """从用户填的切换命令里提取 .exe 完整路径 (探测不会执行切换)."""
        for cmd in commands:
            if not cmd:
                continue
            m = (re.search(r'"([^"]+?\.exe)"', cmd, re.I)
                 or re.search(r"([^\s\"']+?\.exe)", cmd, re.I))
            if m:
                return m.group(1)
        return ""

    @staticmethod
    def probe_monitors(cmd: str, cmd_local: str = "") -> dict:
        """只读探测: 列出显示器与 VCP 60 (Input Select) 当前值.

        Windows 优先用内置 DDC (ddcwin), 完全不需要第三方 exe; 内置不可用
        时若用户填了 ControlMyMonitor 命令, 再回退到外部只读探测.
        绝不写 VCP 值, 点这个按钮不会把屏幕切走.
        """
        if sys.platform != "win32":
            # Mac 端不装 DDC 工具也能给点有用的信息: 显示器型号与接口.
            try:
                result = subprocess.run(
                    "system_profiler SPDisplaysDataType", shell=True,
                    capture_output=True, text=True, timeout=12, errors="replace")
                out = (result.stdout or "").strip()
            except Exception as exc:
                return {"ok": False, "monitors": [],
                        "message": f"读取显示器信息失败：{exc}"}
            return {"ok": True, "monitors": [], "message":
                    "Mac 端显示器信息（本机由 Windows 代切，输入源值请在 Windows 端点「探测显示器」获取）：\n"
                    + (out[:2500] or "未读取到外接显示器信息")}

        # ---- Windows: 内置 DDC 优先 ----
        try:
            import ddcwin
            builtin = ddcwin.probe()
        except Exception as exc:
            builtin = {"ok": False, "monitors": [],
                       "message": f"内置 DDC 模块异常：{exc}"}
        if builtin.get("ok"):
            return {"ok": True, "monitors": builtin.get("monitors", []),
                    "message": builtin["message"]}

        # 内置没成功: 若已装 ControlMyMonitor, 附上它的只读输出作参考.
        exe = WebUI._find_exe(cmd, cmd_local)
        external = ""
        if exe and Path(exe).is_file():
            parts = []
            for arg in ('/smonitors ""', '/scomma ""'):
                try:
                    result = subprocess.run(
                        f'"{exe}" {arg}', shell=True, capture_output=True,
                        text=True, timeout=12, errors="replace")
                    out = (result.stdout + result.stderr).strip()
                    parts.append(f"--- {arg} (rc={result.returncode}) ---\n"
                                 + (out[:4000] or "（无输出）"))
                except Exception as exc:
                    parts.append(f"--- {arg} ---\n执行失败：{exc}")
            external = ("\n\n【外部 ControlMyMonitor 只读输出】\n"
                        + "\n".join(parts))
        return {"ok": False, "monitors": [],
                "message": builtin["message"]
                          + (external or "\n\n（未找到 ControlMyMonitor.exe；内置方式本来也不需要它。）")
                          + "\n\n若已安装该工具，可把「切换方式」改为「外部命令」后重试。"}

    def test(self, kind: str, host: str, port: int, cmd: str,
             cmd_local: str = "", mode: str = "builtin",
             monitor: str = "", value_peer: str = "") -> dict:
        if kind == "probe":
            return self.probe_monitors(cmd, cmd_local)
        if kind == "connection":
            if not host:
                return {"ok": False, "message": "请先填写对端 IP 或监听地址"}
            try:
                with socket.create_connection((host, int(port)), timeout=3):
                    return {"ok": True, "message": f"可以连接到 {host}:{port}"}
            except OSError as exc:
                return {"ok": False, "message": f"无法连接 {host}:{port}：{exc}"}
        if kind == "display":
            if mode == "builtin":
                # 内置 DDC 的「测试切换」: 真的写 VCP 60, 屏幕可能立刻切走.
                if not str(value_peer).strip():
                    return {"ok": False, "message":
                            "请先填写「切到 Mac 的输入源值」，再测试切换。"}
                try:
                    import ddcwin
                    ok, detail = ddcwin.set_input_source(monitor, value_peer)
                except Exception as exc:
                    return {"ok": False, "message": f"内置 DDC 测试异常：{exc}"}
                return {"ok": ok, "message":
                        ("内置 DDC 测试成功（屏幕可能已切走）：" if ok
                         else "内置 DDC 测试失败：") + detail}
            if not cmd:
                return {"ok": False, "message": "请先填写显示器切换命令"}
            try:
                result = subprocess.run(cmd, shell=True, capture_output=True,
                                        text=True, timeout=10)
                out = (result.stdout + result.stderr).strip()
                if result.returncode == 0:
                    return {"ok": True, "message": "命令执行成功。" + out[:400]}
                return {"ok": False, "message": f"命令返回 {result.returncode}：{out[:400]}"}
            except Exception as exc:
                return {"ok": False, "message": f"命令执行失败：{exc}"}
        return {"ok": False, "message": f"未知测试类型：{kind}"}


class _Handler(BaseHTTPRequestHandler):
    server_version = "LanSwitch/1.0"

    def log_message(self, *_args) -> None:
        pass  # 不把每个请求写进 stderr

    def _json(self, obj: dict, code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", 0))
        if not length:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:
        ui: WebUI = self.server.ui
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            body = HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif path == "/api/state":
            try:
                self._json(ui.state())
            except Exception as exc:
                self._json({"error": str(exc)}, 500)
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        ui: WebUI = self.server.ui
        path = self.path.split("?")[0]
        try:
            data = self._read_json()
            if path == "/api/config":
                self._json(ui.save_config(data.get("config", {})))
            elif path == "/api/action":
                self._json(ui.action(str(data.get("action", ""))))
            elif path == "/api/test":
                self._json(ui.test(
                    str(data.get("kind", "")),
                    str(data.get("host", "")),
                    int(data.get("port", 47800)),
                    str(data.get("cmd", "")),
                    str(data.get("cmd_local", "")),
                    str(data.get("mode", "builtin")),
                    str(data.get("monitor", "")),
                    str(data.get("value_peer", "")),
                ))
            else:
                self._json({"ok": False, "message": "not found"}, 404)
        except Exception as exc:
            log.exception("api error")
            self._json({"ok": False, "message": f"请求处理失败：{exc}"}, 500)
