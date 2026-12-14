局域网双机协同 - Mac 端（后台常驻版 / 菜单栏状态）
==================================================

【这一版和旧版有什么不同】
旧版 .app 依赖 tkinter / Tcl 开窗口，某一版打包漏了 _tkinter，双击后
Python 异常无人捕获，表现就是「Dock 栏跳两下就消失」。这一版：

1. 完全不依赖 tkinter / Tcl。配置界面改成浏览器中的网页界面
   （自动打开 http://127.0.0.1:47801/），和 Windows 端是同一套。
2. 程序本体是后台常驻进程：引擎、网络、键鼠捕获、剪贴板同步、
   网页配置服务全部在后台线程运行。**关闭网页 / 关闭浏览器都不影响运行。**
3. 顶部菜单栏只显示图标，不再显示中文文字：
     苹果图标：已连接，键鼠焦点在 Mac
     Windows 图标：已连接，焦点在 Windows（Mac 键鼠被转发）
     灰点：未连接 / 引擎停止 / 初始化异常
   鼠标悬停图标可看到中文详细状态；点开菜单还有引擎 / 连接 / 焦点，
   以及切换、启动、停止、打开配置、打开日志、退出等操作。
   ★ 启动/重连后程序会只读查询 Windows 端显示器的当前输入源，
     自动把两端焦点对齐到屏幕实际所在的一端；读取失败或跨屏模式
     下保持本机焦点，绝不会误吞本机键鼠。
4. 应用设为 LSUIElement（不占 Dock 图标、不抢当前应用焦点），
   就是一个安静的菜单栏后台服务。

【安装与首次使用】
1. 把 zip「全部解压」（不要只拖单个文件），建议把
   「局域网双机协同.app」拖进「应用程序」文件夹后再运行；
   若就在解压目录里运行，也完全可以。
2. 首次双击 .app：若提示「来自身份不明的开发者」，到
   系统设置 → 隐私与安全性 → 安全性 →「仍要打开」，
   或在图标上右键 → 打开 → 打开。
3. 浏览器会自动打开配置界面，顶部菜单栏出现状态图标。
   在网页「配置」页填：通信口令（与 Windows 端完全一致）、
   Windows 的 IP、端口 47800，勾选「由对端代切显示器」
   （两条 DDC 命令留空），点「保存并启动 / 重启」。
4. 授予辅助功能权限：系统设置 → 隐私与安全性 → 辅助功能 →
   勾选「局域网双机协同」（键鼠捕获与注入必需，否则无法创建事件监听）。
   授权后点网页「启动 / 重连」或菜单栏「启动 / 重连」。

【关掉界面后服务还在吗】
在。网页只是配置前端，关标签页、关浏览器都不会停后台服务。
可以随时点菜单栏 →「打开配置界面」重新打开，或直接访问
http://127.0.0.1:47801/ 。网页只监听 127.0.0.1，不对外网开放。

【怎么真正退出】
- 菜单栏 →「退出后台服务」，或
- 网页「运行状态」里的红色「退出程序」。
两者都会停掉引擎、网络监听、键鼠 Hook 再退出进程。
（网页上的「停止」只停引擎，菜单栏图标和网页服务还在。）

【开机自动在后台运行（可选）】
双击「安装后台服务.command」：
  - 在 ~/Library/LaunchAgents/ 生成 com.lanswitch.agent.plist，
    RunAtLoad=登录时启动，且只在异常退出时才自动拉起
    （正常点「退出后台服务」不会被立刻重启）。
  - 用 --daemon --no-browser 启动，所以登录时不会弹浏览器，
    需要配置时点菜单栏「打开配置界面」即可。
不想开机自启了，双击「卸载后台服务.command」。

  注意：安装脚本要求 .app 与脚本在同一个文件夹；
  如果把 .app 单独移动了位置，请重新修改 plist 里的路径或重新运行脚本。
  也可以不装服务，每次登录后手动双击 .app 一次。

【文件位置】
- 配置：~/Library/Application Support/lan-switch/config.json
- 日志：~/Library/Application Support/lan-switch/lan-switch.log
- 收到的文件：~/Library/Application Support/lan-switch/inbox/
- 后台服务日志：~/Library/Application Support/lan-switch/launchd.log

【必须的配置项】
- role: client（Mac 端固定）
- network.peer_ip: Windows 台式机的 IP
- token: 与 Windows 端完全一致
- network.port: 47800（两端一致）
- display.proxy_switch: true（Mac 端固定，显示器由 Windows 代切）
- display.command_to_peer / command_to_local: Mac 端全部留空，
  无需安装 BetterDisplay / m1ddc / ddcctl 等任何 DDC 工具

【显示器切换 —— Mac 端无需安装任何工具】
本版改为「由 Windows 统一代切」，且 Windows 端使用【内置 DDC】：直接调用
Windows 自带的 dxva2.dll 读写输入源，不再需要下载或配置 ControlMyMonitor.exe。
Mac 本机不跑 DDC 命令，因此不会再出现「betterdisplaycli: command not
found」（返回码 127）。
- Windows 端（请换成本版新包）：网页「探测显示器」读出 VCP 60 两个值
  （值 A = Mac 输入源，值 B = Windows 输入源），填进「切到 Mac」「切回
  Windows」两个输入框，切换方式保持「内置 DDC」，不用填任何命令。
- 只有收到 Windows 的成功回执，Mac 才转移焦点并接管键鼠；失败/超时
  一律保持原状，网页「最近切换结果」会写明原因。
- 前提：显示器 OSD 已开启 DDC/CI，且允许从非活跃输入口写 DDC。
  若代切无效，可取消勾选，改回 Mac 端直切（可选）：
    brew install waydabber/betterdisplay/betterdisplaycli
    betterdisplaycli get -identifiers
    betterdisplaycli set -name=显示器名称 -ddc -vcp=0x60 -value=17
  Apple Silicon 也可 brew install m1ddc；vcp=0x60 是输入源。
- DisplayLink 扩展坞不传递 DDC 信号，请直连或改用显示器 OSD 按键。

【常见问题】
- 双击没反应 / 菜单栏没图标：确认 zip 是「全部解压」而不是只拖了
  单个文件；看 ~/Library/Application Support/lan-switch/lan-switch.log。
- 提示无法创建 CGEventTap：辅助功能权限没给，或 macOS 升级后需重新勾选。
- 连不上：Windows 防火墙放行 TCP 47800 入站，两端 token 与端口一致。
- 想用旧版 tkinter 窗口界面：终端里执行
  "局域网双机协同.app/Contents/MacOS/局域网双机协同" --gui
  （需要打包环境带 Tcl/Tk，仅作备用，不推荐）。
- ★ 请与 Windows 端同时换成最新版：两端通信层是同一套代码，只更新一端
  会出现连接频繁闪断（旧版 Mac 每 3 秒误判断线重连）。本版同时修复了
  CGEventTap 回调里同步发送导致本机输入卡顿、以及键鼠共享突然失效的问题。
