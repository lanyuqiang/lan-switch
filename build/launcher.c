/* LanSwitch 无窗口启动器.
 *
 * 双击它以后:
 *   - 以 DETACHED_PROCESS 启动 pythonw.exe (GUI 子系统, 没有控制台)
 *   - 父进程立刻退出, 屏幕上不会出现任何黑色命令行窗口
 *   - 程序在右下角系统托盘常驻, 配置页由程序自己打开浏览器
 *
 * 之前只能用 启动.bat 启动, bat 自身是控制台程序, 必然弹一个黑框;
 * 就算里面再 start pythonw.exe, 用户的观感仍然是"黑框在跑".
 * 这个小 exe 把入口彻底变成 GUI 程序, 双击即用.
 */
#include <windows.h>
#include <stdio.h>
#include <string.h>

int main(void)
{
    char self[MAX_PATH];
    char dir[MAX_PATH];
    char cmd[2048];
    STARTUPINFOA si;
    PROCESS_INFORMATION pi;

    if (!GetModuleFileNameA(NULL, self, MAX_PATH))
        return 1;
    strcpy(dir, self);
    {
        char *slash = strrchr(dir, '\\');
        if (!slash)
            return 1;
        *slash = '\0';           /* dir = 启动器所在目录 */
    }

    _snprintf_s(cmd, sizeof(cmd), _TRUNCATE,
                "\"%s\\python\\pythonw.exe\" \"%s\\app\\app.py\" --tray --port 47801",
                dir, dir);

    ZeroMemory(&si, sizeof(si));
    si.cb = sizeof(si);
    ZeroMemory(&pi, sizeof(pi));

    /* DETACHED_PROCESS: 不给子进程分配控制台 → 没有任何黑框. */
    if (!CreateProcessA(NULL, cmd, NULL, NULL, FALSE,
                        DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
                        NULL, dir, &si, &pi)) {
        MessageBoxA(NULL,
                    "无法启动局域网双机协同。\n\n"
                    "请确认压缩包已经完整解压, 并且 python 与 app 两个文件夹都在。",
                    "LanSwitch", MB_OK | MB_ICONERROR);
        return 1;
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return 0;
}
