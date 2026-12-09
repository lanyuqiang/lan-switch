/* 局域网双机协同 - Windows 自解压安装包入口
 *
 * 内嵌一个自定义容器 (LSWP1), 逐文件写出到临时目录, 然后运行 setup.bat.
 * 不依赖 PowerShell / tar / Expand-Archive / 任何第三方 DLL,
 * 只用 kernel32 + user32 + CRT 的文件 IO, 因此在不同 Windows 版本上行为一致.
 *
 * 容器格式 (小端):
 *   "LSWP1"            5 bytes magic
 *   uint32 total_size  整个容器字节数 (含头部), 避免依赖链接节的对齐填充
 *   uint32 file_count
 *   每个文件:
 *     uint16 name_len
 *     name[name_len]    UTF-8 相对路径, 用 '/' 分隔
 *     uint32 data_len
 *     data[data_len]
 */
#define _WIN32_WINNT 0x0601
#include <windows.h>
#include <stdio.h>
#include <string.h>

extern unsigned char _binary_payload_bin_start[];
extern unsigned char _binary_payload_bin_end[];

static unsigned int rd32(const unsigned char *p) {
    return (unsigned int)p[0] | ((unsigned int)p[1] << 8) |
           ((unsigned int)p[2] << 16) | ((unsigned int)p[3] << 24);
}

static unsigned int rd16(const unsigned char *p) {
    return (unsigned int)p[0] | ((unsigned int)p[1] << 8);
}

static void to_wide(const char *s, wchar_t *out, int n) {
    if (!s || !*s) { out[0] = 0; return; }
    MultiByteToWideChar(CP_UTF8, 0, s, -1, out, n);
}

static void fail(const char *stage, const char *detail) {
    wchar_t ws[256], wd[512], msg[1200];
    DWORD err = GetLastError();
    to_wide(stage, ws, 256);
    to_wide(detail ? detail : "", wd, 512);
    /* wsprintfW 由 user32 导出, 所有 Windows 版本都可用, 且中文不会乱码 */
    wsprintfW(msg, L"%s\n%s\n\n错误码: %lu\n\n解压目录已保留，可据此排查。",
              ws, wd, (unsigned long)err);
    MessageBoxW(NULL, msg, L"局域网双机协同 - 安装失败",
                MB_ICONERROR | MB_SETFOREGROUND);
}

/* full 是 dir 之下的绝对路径; 逐级创建父目录 (忽略已存在) */
static int make_dirs(char *full, size_t base_len) {
    char *p = full + base_len;
    while (*p) {
        if (*p == '\\') {
            char c = *p;
            *p = 0;
            if (!CreateDirectoryA(full, NULL) &&
                GetLastError() != ERROR_ALREADY_EXISTS) {
                *p = c;
                return 0;
            }
            *p = c;
        }
        p++;
    }
    return 1;
}

int WINAPI WinMain(HINSTANCE hi, HINSTANCE hp, LPSTR cmdline_in, int show) {
    (void)hi; (void)hp; (void)cmdline_in; (void)show;
    const unsigned char *blob = _binary_payload_bin_start;
    size_t avail = (size_t)(_binary_payload_bin_end - _binary_payload_bin_start);
    const unsigned char *p, *end;
    unsigned int total, count, i;
    char temp[MAX_PATH], dir[MAX_PATH];

    if (avail < 13 || memcmp(blob, "LSWP1", 5) != 0) {
        fail("安装包数据损坏（文件头不匹配）", "请重新下载完整的安装包。");
        return 1;
    }
    total = rd32(blob + 5);
    count = rd32(blob + 9);
    if (total < 13 || total > avail) {
        fail("安装包数据不完整（可能被下载工具截断）", "请重新下载完整的安装包。");
        return 1;
    }
    end = blob + total;
    p = blob + 13;

    if (!GetTempPathA(MAX_PATH, temp)) {
        fail("无法获取系统临时目录", "");
        return 1;
    }
    _snprintf_s(dir, sizeof(dir), _TRUNCATE, "%slan-switch-setup-%lu",
                temp, (unsigned long)GetTickCount());
    if (!CreateDirectoryA(dir, NULL) &&
        GetLastError() != ERROR_ALREADY_EXISTS) {
        fail("无法创建解压目录", dir);
        return 1;
    }

    for (i = 0; i < count; i++) {
        unsigned int nl, dl;
        char name[1024], full[MAX_PATH * 2];
        FILE *fp;
        char *q;

        if (p + 6 > end) {
            fail("安装包数据损坏（文件索引越界）", "");
            return 1;
        }
        nl = rd16(p); p += 2;
        if (nl == 0 || nl >= sizeof(name) || p + nl + 4 > end) {
            fail("安装包数据损坏（文件名异常）", "");
            return 1;
        }
        memcpy(name, p, nl);
        name[nl] = 0;
        p += nl;
        dl = rd32(p);
        p += 4;
        if (p + dl > end) {
            fail("安装包数据损坏（文件内容越界）", name);
            return 1;
        }
        for (q = name; *q; q++) {
            if (*q == '/') *q = '\\';
        }
        _snprintf_s(full, sizeof(full), _TRUNCATE, "%s\\%s", dir, name);
        if (!make_dirs(full, strlen(dir))) {
            fail("无法创建子目录", name);
            return 1;
        }
        fp = fopen(full, "wb");
        if (!fp) {
            fail("无法写入文件", name);
            return 1;
        }
        if (dl && fwrite(p, 1, dl, fp) != dl) {
            fclose(fp);
            fail("写入文件失败（磁盘空间不足？）", name);
            return 1;
        }
        if (fclose(fp) != 0) {
            fail("无法完成文件写入", name);
            return 1;
        }
        p += dl;
    }

    /* 内部诊断开关: 只解包不运行安装脚本, 便于在 Wine 里验证解包结果 */
    {
        char flag[8];
        if (GetEnvironmentVariableA("LSW_EXTRACT_ONLY", flag, sizeof(flag)) > 0)
            return 0;
    }

    {
        char comspec[MAX_PATH], bat[MAX_PATH * 2], cmdline[8192];
        STARTUPINFOA si;
        PROCESS_INFORMATION pi;
        DWORD code = 0;

        if (!GetEnvironmentVariableA("COMSPEC", comspec, MAX_PATH))
            lstrcpyA(comspec, "cmd.exe");
        _snprintf_s(bat, sizeof(bat), _TRUNCATE, "%s\\setup.bat", dir);
        _snprintf_s(cmdline, sizeof(cmdline), _TRUNCATE,
                    "\"%s\" /c \"\"%s\"\"", comspec, bat);
        ZeroMemory(&si, sizeof(si));
        si.cb = sizeof(si);
        ZeroMemory(&pi, sizeof(pi));
        /* 不用 CREATE_NO_WINDOW: 让用户看得见安装进度与失败原因 */
        if (!CreateProcessA(NULL, cmdline, NULL, NULL, FALSE, 0,
                            NULL, dir, &si, &pi)) {
            fail("无法启动安装脚本 setup.bat", bat);
            return 1;
        }
        WaitForSingleObject(pi.hProcess, INFINITE);
        GetExitCodeProcess(pi.hProcess, &code);
        CloseHandle(pi.hThread);
        CloseHandle(pi.hProcess);
        return (int)code;
    }
}
