局域网双机协同工具 - Windows 端（绿色版 / 解压即用）
================================================

一、启动
本包自带 Python 3.11.9 运行环境和全部依赖，不需要安装 Python。
  - 绿色版 zip：解压后双击「启动.bat」
  - exe 安装版：双击桌面 LanSwitch.lnk（或运行
    %LOCALAPPDATA%\lan-switch-app\start.bat）
启动后黑色命令行窗口会保持打开，浏览器自动打开
http://127.0.0.1:47801/ 的全中文配置界面。
★ 黑色窗口不要关，关掉等于退出程序。

说明：黑色窗口里显示的是英文提示，这是刻意设计 —— Windows 的
cmd.exe 按系统默认代码页解析批处理，中文 + UTF-8/LF 的 .bat 会被
拆成乱码，导致 echo、日志路径的碎片被当成命令执行、Python 根本不启动
（报错形如 "'datetime' 不是内部或外部命令"）。所以启动脚本全部为
纯英文 + CRLF 换行；中文说明都在 README-绿色版.txt 和网页界面里。

二、必须的配置项（网页「配置」页里全部可填）
- 角色 role：Windows 端固定选 server（监听等待 Mac 连接）
- 通信口令 token：与 Mac 端完全一致
- 端口 network.port：两端一致，默认 47800
- 切换热键：默认 Ctrl+Alt+F12
- display.mode：默认 builtin（内置 DDC，不需要任何外部程序）
- display.value_peer：切到 Mac 的输入源值（VCP 60，值 A）
- display.value_local：切回 Windows 的输入源值（VCP 60，值 B）
- display.monitor：留空 = 自动选主显示器 / 唯一外接屏；多屏时先探测再选
- display.proxy_switch：Windows 端【不勾选】（自己执行切换）
配置文件保存在 %APPDATA%\lan-switch\config.json。
旧配置文件不会被重建，缺 mode / value_* 时程序自动补默认 builtin，
网页里会显示为「内置 DDC」。

三、内置 DDC：显示器切换不再需要 ControlMyMonitor.exe
★ 本版起，Windows 端直接调用系统自带的 dxva2.dll 读写显示器 VCP 0x60
  （Input Select）来切换输入源。用到的接口：
    EnumDisplayMonitors / GetPhysicalMonitorsFromHMONITOR
    GetVCPFeatureAndVCPFeatureReply（读）/ SetVCPFeature（写）
  所有句柄按 64 位显式声明（c_void_p），避免 8 字节句柄被 ctypes 截断。
  不用下载、不用安装、不用配置任何 exe，也没有「路径 / 引号 / \Monitor0
  / 参数格式」这些坑。

★ 两个输入源值怎么来（必须人工按显示器 OSD 按键，程序代替不了）：
  1. 显示器 OSD 菜单开启 DDC/CI，视频线直连
     （DisplayLink 扩展坞、KVM、部分转接器不传 DDC）。
  2. 屏幕显示 Windows 时点网页「探测显示器 / 输入源值」
     → 输出的「VCP 60 当前输入源值」= 值 B。
  3. 用显示器 OSD 按键切到 Mac，再点一次探测 → 新值 = 值 A。
     探测是【只读】的，不会把屏幕切走。
  4. 值 A 填「切到 Mac 的输入源值」，值 B 填「切回 Windows 的输入源值」，
     点「保存并启动 / 重启」。

  若屏幕显示 Mac 时读不到值，说明显示器不允许非活跃输入口访问 DDC，
  此时「Mac 由 Windows 代切」不可用，请改用 OSD 按键手动切画面。

⚠️「测试切换」会真的写 VCP 60，屏幕可能立刻切走、本机变黑屏，
属正常现象；请先用只读的「探测显示器」确认两个值，把测试放最后。

【外部命令（可选兜底）】
若你已经装了 NirSoft ControlMyMonitor，可把「切换方式」改成
「外部命令」，展开折叠区填两条命令（显示器名要带 \Monitor0 或
用 Primary）：
  "C:\Tools\ControlMyMonitor.exe" /SetValue "\\.\DISPLAY1\Monitor0" 60 值A
  "C:\Tools\ControlMyMonitor.exe" /SetValue "\\.\DISPLAY1\Monitor0" 60 值B
内置 DDC 失败且填了外部命令时，程序也会自动回退到它们。

四、切换协议（本版重要变化）
- Mac 端勾选「由对端代切显示器」，不装任何 DDC 工具，两条命令留空。
- Mac 按热键 → 发 SWITCH_REQUEST 给 Windows → Windows 用内置 DDC 写
  对应方向的输入源值 → 回 SWITCH_RESULT → 只有成功后两端才转移焦点。
- Windows 自己按热键 → 本地用内置 DDC 写值 A → 成功后通知 Mac。
- DDC 写入失败 / 超时 / 未连接 / 断线，一律【不】转移焦点、
  【不】吞本机键鼠，网页「最近切换结果」会写明原因。
  （旧版即使命令失败也把键鼠交给对端，屏幕没切走却像系统卡死。）
- 所有 DDC 操作都在后台线程执行，不阻塞网络接收和键鼠钩子。

五、防火墙
首次运行 Windows 会弹出防火墙提示，勾选「专用网络」允许访问。
若误点了取消，手动添加入站规则放行 TCP 47800 端口。

六、使用
- 网页「运行状态」页显示引擎/连接/焦点/键鼠接管/切换模式，可点
  「切换到对端」「切回本机」；「配置」页列出全部配置项；「日志」页显示日志。
- 热键 Ctrl+Alt+F12 把显示器与键鼠焦点一起切到对端。
- ★ 启动服务后本机键鼠默认完全不受影响；只有切换确认成功、
  且两端已连接，本端才会把键鼠转发给对端。断线 / 停止 / 切回本机立即放行。
- 关闭网页标签页不会退出程序，退出请点网页上的「退出程序」。
- 文字双向复制粘贴；收到的文件在 %APPDATA%\lan-switch\inbox\
- 日志位置：%APPDATA%\lan-switch\lan-switch.log

七、常见问题
- 早期版本「一启动整台电脑卡死」已修复：原因是低级全局钩子回调里做了
  同步网络发送和 subprocess，且启动即吞掉本机键鼠。现在钩子回调只入队、
  发送在后台线程、未连接不接管输入。详见 README-绿色版.txt。
  万一感觉键鼠异常，点网页「切回本机」或「停止」即可立即恢复。
- 「探测显示器」报「没有检测到支持 DDC/CI 的物理显示器」：确认 OSD 里
  DDC/CI 已开启、视频线直连、没走扩展坞；或把切换方式改为「外部命令」。
- 「切换失败 …GetLastError=…」：确认两个输入源值确实是这台显示器实读的
  编号（每台显示器不同，不要照抄文档示例 17/18），以及 DDC/CI 已开启。
- 旧版残留的「命令返回 127 / 系统找不到指定的路径 / 未找到显示器或指定
  路径」：都是外部 exe 的问题，换成本版内置 DDC 后不会再出现。
- exe 被杀毒软件拦截：本工具使用低级键盘/鼠标 Hook，可能被误报，
  请添加信任，或改用绿色版 zip 直接解压运行。
- 连不上：确认防火墙放行 47800，且两端 token 与端口一致。
- 打不开：把 start.log，或双击「诊断.bat」生成的 diagnose.txt 发我。
- 不要直接双击 app\app.py：那是系统 Python 的 tkinter 原生窗口，
  不会加载本包自带的完整依赖环境，请以「启动.bat」为准。
