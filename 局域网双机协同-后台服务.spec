# -*- mode: python ; coding: utf-8 -*-
# Mac 后台常驻版：LSUIElement=1（不占 Dock，只显示顶部菜单栏），
# 主路径走 --daemon（浏览器界面 + 菜单栏），不依赖 tkinter / Tcl。

a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=[],
    datas=[('config.mac.example.json', '.'), ('config.windows.example.json', '.')],
    hiddenimports=[
        'gui', 'tkinter', 'tkinter.ttk', 'tkinter.messagebox', 'tkinter.filedialog',
        'webui', 'macmenu', 'inputqueue', 'version', 'paths',
        'pystray._darwin', 'PIL.Image', 'PIL.ImageDraw', 'PIL.ImageFont',
        'objc', 'PyObjCTools.AppHelper', 'AppKit', 'Foundation', 'Quartz',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='局域网双机协同',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['app.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='局域网双机协同',
)
app = BUNDLE(
    coll,
    name='局域网双机协同.app',
    icon='app.ico',
    bundle_identifier='com.lanswitch.app',
    info_plist={
        'LSUIElement': True,
        'NSHighResolutionCapable': True,
        'CFBundleShortVersionString': '1.5.1',
        'CFBundleVersion': '1.5.1',
    },
)
