# 局域网双机协同工具（lan-switch）

一套纯软件的双机协同方案：一套键鼠控制两台电脑、显示器一键切换输入源、文字与文件剪贴板互通。跨网段可用（只要两端 IP 能互相 ping 通），不需要改公司分配的 IP，也不需要买 KVM 硬件。

## 它能做什么

- **键鼠跟随焦点**：焦点在哪台，键鼠就控制哪台。触发切换后，本地键鼠被"吞掉"，输入通过网络送到对端。
- **显示器一键切换**：按热键后由 Windows 端统一切换显示器输入源，使用**内置 DDC**（直接调用系统 `dxva2.dll`），不需要下载任何第三方工具；Mac 端也无需安装任何 DDC 工具。切换确认成功后才同步焦点状态。
- **剪贴板互通**：文字、文件双向同步。复制文件后，文件真正传输到对端的 `inbox` 目录，并在对端剪贴板里指向这些文件，可直接粘贴。
- **跨网段直连**：TCP 长连接、口令认证、心跳保活、断线自动重连。IP 固定反而更稳定。
- **图形界面**：启动时打开主窗口，四个标签页分别是「运行状态」「配置」「日志」「使用说明」。全部配置项都在「配置」页可视化编辑，支持生成随机口令、录制热键、测试网络连接、测试 DDC 命令，保存后立即重启引擎生效，无需手改 JSON。

## 工作方式

- Windows 台式机：服务端（`role=server`），监听 47800 端口。
- Mac 笔记本：客户端（`role=client`），连接 Windows 的 IP。
- 默认热键：`Ctrl + Alt + F12`（两端一致，可改）。
- 焦点初始在本机；按热键 → 发起切换请求 → Windows 用内置 DDC 写对应的输入源值 → 成功回执后两端才转移焦点、键鼠开始转发。
- **DDC 失败、超时、未连接、断线一律不转移焦点、不吞本机键鼠**：网页「最近切换结果」会写明原因，避免「屏幕没切走键鼠却失灵」。

> 重要前提：显示器需支持 DDC/CI 并在 OSD 菜单开启；由 Windows 统一代切还要求显示器允许从**非活跃输入口**写 DDC/CI（多数 DP/USB-C 显示器支持）。若代切无效，可取消 `proxy_switch` 改回两端各自直切，或用显示器 OSD 按键手动切。DisplayLink 扩展坞不传 DDC。

## 一、安装

### macOS（客户端）

```bash
cd lan-switch
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-mac.txt
cp config.mac.example.json config.json
```

首次运行需要授予辅助功能权限：

> 系统设置 → 隐私与安全性 → 辅助功能 → 把运行程序的终端（或 Python）加进去并勾选。

显示器切换由 Windows 代执行，**Mac 端不需要安装 BetterDisplay / m1ddc / ddcctl，Windows 端也不需要 ControlMyMonitor.exe**（两者都用内置 DDC 或系统 API）。
在配置页勾选「由对端代切显示器」（`display.proxy_switch: true`），两条 DDC 命令留空即可；输入源的两个值在 Windows 端点「探测显示器」读取。

若显示器不允许从非活跃输入口写 DDC/CI，可取消勾选改为 Mac 端直切（可选回退方案）：

```bash
brew install waydabber/betterdisplay/betterdisplaycli   # Apple Silicon 也可 brew install m1ddc
betterdisplaycli get -identifiers
betterdisplaycli set -name=显示器名称 -ddc -vcp=0x60 -value=17
```

`vcp=0x60` 是输入源（Input Select），值因显示器型号而异，需实测。

### Windows（服务端）

1. 安装 Python 3.10+（<https://www.python.org/downloads/>，安装时勾选 Add Python to PATH）。
2. 在 `lan-switch` 目录执行：

```bat
py -m venv .venv
.venv\Scripts\activate
copy config.windows.example.json config.json
```

3. Windows 端只用标准库，无需 pip 安装依赖。

★ **内置 DDC：切换显示器输入源不需要任何第三方工具。**
程序直接调用 Windows 自带的 `dxva2.dll`（`GetPhysicalMonitorsFromHMONITOR`
/ `GetVCPFeatureAndVCPFeatureReply` / `SetVCPFeature`）读写 VCP `0x60`
（Input Select）。不下载、不安装、不配置 `ControlMyMonitor.exe`，
也就没有 exe 路径、显示器名 `\Monitor0`、命令引号这些坑。

1. 显示器 OSD 菜单开启 **DDC/CI**；视频线直连（DisplayLink 扩展坞不传 DDC）。
2. 屏幕显示 Windows 时点网页「探测显示器 / 输入源值」→ 当前值 = **值 B**。
3. 用显示器 OSD 按键切到 Mac，再点一次探测 → 当前值 = **值 A**。
   探测是只读的，不会切屏；这步必须人工按物理按键，程序代替不了。
4. 网页「配置」页填：
   - `display.mode`: `builtin`（默认，内置 DDC）
   - `display.value_peer`: 值 A（切到 Mac 输入源）
   - `display.value_local`: 值 B（切回 Windows 输入源）
   - `display.monitor`: 留空 = 自动选主显示器 / 唯一外接屏
5. 点「保存并启动 / 重启」。按热键或点「切换到对端」即可切换。

> 若屏幕显示 Mac 时读不到值，说明显示器不允许非活跃输入口访问 DDC，
> 此时「Mac 由 Windows 代切」不可用，请改用 OSD 按键手动切画面。

**可选兜底：外部命令**
已装 NirSoft ControlMyMonitor 的用户可把 `display.mode` 改成 `command`，
展开网页折叠区填两条命令（显示器名要带 `\Monitor0` 或用 `Primary`）：

```bat
"C:\Tools\ControlMyMonitor.exe" /SetValue "\\.\DISPLAY1\Monitor0" 60 值A
"C:\Tools\ControlMyMonitor.exe" /SetValue "\\.\DISPLAY1\Monitor0" 60 值B
```

内置 DDC 失败且填了外部命令时，程序也会自动回退到它们。
`/scomma` 是只读的；`/SetValue` 会真的切换输入源，屏幕可能立刻变黑。

## 二、配置

建议在程序的「配置」页填写（等价于编辑各自的 `config.json`）：

| 字段 | 说明 |
|---|---|
| `role` | Windows 填 `server`，Mac 填 `client` |
| `name` / `peer_name` | 本机 / 对端标识，分别为 `mac` 和 `windows` |
| `token` | 两端必须完全一致的随机口令 |
| `hotkey` | 切换热键，如 `ctrl+alt+f12` |
| `network.peer_ip` | Mac 端填 Windows 的 IP |
| `network.listen_host` | Windows 端监听地址，默认 `0.0.0.0` |
| `network.port` | 两端一致，默认 `47800` |
| `inbox_dir` | 收到文件时存放的目录，留空使用默认目录 |
| `clipboard_sync` | 是否双向同步文字/文件剪贴板，默认 `true` |
| `display.mode` | `builtin`（默认，内置 DDC 无需外部工具）/ `command`（外部命令） |
| `display.value_peer` | 值 A：切到 Mac 输入源的 VCP 60 值（内置方式，Windows 端填） |
| `display.value_local` | 值 B：切回 Windows 输入源的 VCP 60 值（内置方式，Windows 端填） |
| `display.monitor` | 目标显示器，留空自动选主显示器；多屏时先探测再选 |
| `display.command_to_peer` | 外部命令 A：把显示器切到 Mac（仅 `mode=command` 时用） |
| `display.command_to_local` | 外部命令 B：把显示器切到 Windows（仅 `mode=command` 时用） |
| `display.proxy_switch` | Mac 端 `true`（由 Windows 代切），Windows 端 `false` |

Windows 防火墙需要放行 47800 端口（首次运行 Windows 端时系统会弹出允许访问，勾选专用网络；或手动添加入站规则）。

## 三、运行

```bash
# Windows 端（先启动）
python app.py

# Mac 端
python app.py
```

看到 `handshake ok` 和 `focus owner -> ...` 就表示配对成功。

调试模式加 `-v` 可以看详细日志：

```bash
python app.py -v
```

## 四、使用

1. 显示器显示 Mac，键鼠操作 Mac。
2. 按 `Ctrl + Alt + F12` → 显示器切到 Windows，键鼠自动接管 Windows。
3. 在 Windows 上复制文字或文件 → 切回 Mac（在 Windows 上按同样的热键）→ 直接粘贴。
4. 收到文件会放在 `inbox_dir`，剪贴板指向这些文件，可直接在目标位置粘贴。

## 五、验证

```bash
python -m unittest discover -s tests -v
```

## 六、常见问题

- **切不了输入源**：显示器 OSD 菜单里开启 DDC/CI；不要用 DisplayLink 扩展坞（不传 DDC）；优先用 DP/USB-C 直连，HDMI 较不稳定。
- **Mac 端提示无法创建 CGEventTap**：辅助功能权限没给，见上文安装步骤。
- **连不上**：先 `ping` 对端 IP；再确认 Windows 防火墙放行 47800；两端 `token` 必须一致。
- **键鼠不同步**：确认焦点状态（日志里的 `focus owner`）；只有焦点端会转发输入。
- **文件粘贴失败**：检查 `inbox_dir` 是否有写权限；单文件分片传输，超时或断线会中断当前传输。

## 七、已知限制

- DDC/CI 依赖显示器硬件支持，不是所有显示器都能切输入源；不支持时可以用显示器 OSD 按键手动切，软件仍可处理键鼠和剪贴板。
- 键鼠走网络传输，高刷新率鼠标在跨网段高延迟下可能有轻微迟滞；同交换机直连体验最好。
- 剪贴板文件通过实际传输实现，大文件会占用网络带宽。
- 未做端到端加密（仅口令认证），请只在可信的公司内网使用。

## 八、仓库说明

- 源码、构建脚本、测试和文档均在本仓库；`LICENSE` 为 MIT。
- 根目录保留了 Windows 绿色版 / 安装包和 Mac 后台服务版成品，方便直接下载使用。
- `.tools/`、`venv/`、`.venv/`、`dist*/` 和 `build/payload*` 是本地构建产物，不入库；需要时按 `build/build_green.py`、`build/build_mac_service.py` 重建。
- 真实 `config.json` 含通信口令，不入库；仓库只提供 `config.*.example.json`。
