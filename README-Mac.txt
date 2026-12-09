局域网双机协同工具 - Mac 端（后台常驻版）
========================================

【重要】旧的 Mac 版 .app 已废弃，请勿使用。
旧版依赖 tkinter / Tcl 开窗口，打包时漏掉 _tkinter 会导致双击后
「Dock 栏跳两下就消失」；而且旧版窗口一关，整个程序就退出了。

新版改为后台常驻 + 顶部菜单栏状态：
1. 不依赖 tkinter / Tcl，配置界面是浏览器网页界面
   （自动打开 http://127.0.0.1:47801/，与 Windows 端同一套）。
2. 引擎、网络、键鼠、剪贴板、网页服务全部后台运行；
   **关闭网页 / 关闭浏览器都不影响运行**。
3. 顶部菜单栏常驻状态图标，实时显示
   ● 本机 / ○ 对端 / … 连接中 / × 已停止 / ! 异常，
   点开可切换、打开配置、启动停止、退出。
4. 应用不占 Dock 图标（LSUIElement），是安静的菜单栏后台服务。

【快速开始】
1. zip「全部解压」，把「局域网双机协同.app」拖进「应用程序」后双击。
   若提示来自身份不明的开发者：系统设置 → 隐私与安全性 →「仍要打开」。
2. 首次运行会自动打开浏览器配置页，顶部菜单栏出现状态图标。
   在网页上填：通信口令（与 Windows 完全一致）、Windows 的 IP、
   端口 47800，勾选「由对端代切显示器」（两条 DDC 命令留空），
   点「保存并启动 / 重启」。
3. 系统设置 → 隐私与安全性 → 辅助功能 → 勾选「局域网双机协同」。
4. 详细步骤、菜单栏说明、开机自启、故障排查见同目录
   「README-Mac-后台服务.txt」。

【开机自动在后台运行（可选）】
双击「安装后台服务.command」即可注册登录自启；
不想自启了双击「卸载后台服务.command」。

【必须的配置项】
- role: client（Mac 端固定）
- network.peer_ip: Windows 台式机的 IP
- token: 与 Windows 端完全一致
- network.port: 47800（两端一致）
- display.proxy_switch: true（Mac 端固定，显示器切换交由 Windows 代执行）
- display.command_to_peer / command_to_local: Mac 端全部留空，
  不需要安装 BetterDisplay / m1ddc / ddcctl 等任何 DDC 工具

【文件位置】
- 配置：~/Library/Application Support/lan-switch/config.json
- 日志：~/Library/Application Support/lan-switch/lan-switch.log
- 收到的文件：~/Library/Application Support/lan-switch/inbox/

【显示器切换 —— Mac 端无需安装任何工具】
本版改为「由 Windows 统一代切」，且 Windows 端使用【内置 DDC】：
程序直接调用 Windows 自带的 dxva2.dll 读写输入源，不再需要下载或配置
ControlMyMonitor.exe。Mac 本机不跑任何 DDC 命令，也不会再出现
「betterdisplaycli: command not found」（返回码 127）。

- Mac 端：网页勾选「由对端代切显示器」，两个输入源值 / 命令都留空。
- Windows 端（请换成本版新包）：不勾选，用网页「探测显示器」读出
  VCP 60 的两个值（值 A = Mac 输入源，值 B = Windows 输入源），
  填进「切到 Mac」「切回 Windows」两个输入框，切换方式保持「内置 DDC」。
- 按热键后只有收到 Windows 的成功回执，Mac 才转移焦点并接管键鼠；
  失败或超时一律保持原状，网页「最近切换结果」会写明原因。
- 前提：显示器允许从非活跃输入口写 DDC/CI（多数 DP/USB-C 显示器支持），
  且 OSD 菜单已开启 DDC/CI。若代切无效，可取消勾选、改回 Mac 端直切：
    brew install waydabber/betterdisplay/betterdisplaycli
    betterdisplaycli get -identifiers
    betterdisplaycli set -name=显示器名称 -ddc -vcp=0x60 -value=17
  （Apple Silicon 也可 brew install m1ddc；vcp=0x60 是输入源）
- DisplayLink 扩展坞不传递 DDC 信号，请直连或改用显示器 OSD 按键。

【常见问题】
- 菜单栏没图标 / 双击没反应：确认 zip 是「全部解压」；
  看 ~/Library/Application Support/lan-switch/lan-switch.log。
- 无法创建 CGEventTap：辅助功能权限没给，macOS 升级后可能要重新勾选。
- 连不上：Windows 放行 TCP 47800 入站，两端 token 与端口一致。
- 关掉网页后服务还在，这是正常的；要退出请点菜单栏「退出后台服务」
  或网页上的红色「退出程序」。

【本次同步更新（与 Windows 端配套）】
- ★ 显示器切换改为「Windows 代切」：Mac 端勾选「由对端代切显示器」即可，
  不用装 BetterDisplay / m1ddc。切换采用请求-确认协议，DDC 命令失败、
  超时、断线时本机键鼠一律保持正常，不再出现「屏幕没切走键鼠却失灵」。
- ★ 两端请同时换成这一版：切换协议新增 SWITCH_REQUEST / SWITCH_RESULT，
  只更新一端会导致切换无响应。
- ★ 已存在的 ~/Library/Application Support/lan-switch/config.json 不会被
  重建。新版会自动为旧配置补上「Mac 端默认代切」；打开网页后该复选框
  会显示为已勾选，点一次「保存并启动 / 重启」即可把新字段写入配置文件。
- 修复 Mac 端 CGEventTap 回调里同步发送键鼠事件、以及热键里直接跑
  DDC 命令的问题：现在回调只入队，发送在后台线程，鼠标移动合并为约
  60fps，不会再拖慢本机输入或让共享突然失效。
- 修复长连接继承 3 秒 socket 超时导致「每隔几秒自动断线重连」的问题。
- 修正修饰键（Shift/Ctrl/Alt/Cmd）变化只在需要转发时才上报。
- ★ 两端请同时换成这一版：Mac 与 Windows 的通信层是同一套代码，
  只更新一端会出现连接频繁闪断。网页「运行状态」新增「键鼠接管」，
  启动服务后本机键鼠默认不受影响，只有主动切换后才转发给对端。
