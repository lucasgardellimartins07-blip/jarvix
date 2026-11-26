/*
 * Jarvix.exe - lancador do Jarvix instalado.
 *
 * Fica na pasta da instalacao, ao lado de runtime\ (Python privado) e app\
 * (codigo). Nao abre console: o assistente roda com pythonw.exe e aparece so
 * como icone perto do relogio.
 *
 *   Jarvix.exe                  inicia o assistente (icone na bandeja)
 *   Jarvix.exe --configurar     assistente de configuracao (janela de console)
 *   Jarvix.exe --diagnostico    diagnostico de hardware e latencia (console)
 *   Jarvix.exe --monitor        assistente com o monitor do que ele ouve (console)
 *   Jarvix.exe <outros>         repassa para "python -m jarvix <outros>"
 *
 * Usa so as APIs Unicode (W): caminhos com espaco e acento funcionam.
 * Compilado com /MT: nao depende do runtime do Visual C++.
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <wchar.h>

#define CMD_MAX 32768

static void fail(const wchar_t *msg, const wchar_t *detail) {
    wchar_t text[2048];
    _snwprintf_s(text, 2048, _TRUNCATE,
                 L"%s\n\n%s\n\nReinstale o Jarvix ou veja docs\\INSTALACAO.md.", msg, detail ? detail : L"");
    MessageBoxW(NULL, text, L"Jarvix", MB_ICONERROR | MB_OK);
}

static int exists(const wchar_t *path) {
    DWORD attr = GetFileAttributesW(path);
    return attr != INVALID_FILE_ATTRIBUTES;
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR cmdline, int show) {
    (void) inst; (void) prev; (void) cmdline; (void) show;
    wchar_t base[MAX_PATH * 4];
    DWORD n = GetModuleFileNameW(NULL, base, (DWORD) (sizeof(base) / sizeof(base[0])));
    if (n == 0 || n >= sizeof(base) / sizeof(base[0])) {
        fail(L"Nao consegui descobrir a pasta do Jarvix.", NULL);
        return 1;
    }
    wchar_t *slash = wcsrchr(base, L'\\');
    if (slash) *slash = L'\0';

    int argc = 0;
    wchar_t **argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    const wchar_t *mode = argc > 1 ? argv[1] : L"";

    int console = 0;
    const wchar_t *module = L"-m jarvix";
    const wchar_t *extra = L"";
    int skip = 1; /* quantos argumentos do lancador nao repassar */
    if (_wcsicmp(mode, L"--configurar") == 0) {
        console = 1; module = L"-m jarvix.setup_wizard"; skip = 2;
    } else if (_wcsicmp(mode, L"--diagnostico") == 0) {
        console = 1; module = L"app\\tools\\hardware_check.py"; extra = L" --desempenho --pausar"; skip = 2;
    } else if (_wcsicmp(mode, L"--monitor") == 0) {
        console = 1; module = L"-m jarvix"; extra = L" --monitor"; skip = 2;
    }

    wchar_t python[MAX_PATH * 4], app[MAX_PATH * 4];
    _snwprintf_s(python, MAX_PATH * 4, _TRUNCATE, L"%s\\runtime\\%s", base, console ? L"python.exe" : L"pythonw.exe");
    _snwprintf_s(app, MAX_PATH * 4, _TRUNCATE, L"%s\\app", base);
    if (!exists(python)) { fail(L"O Python do Jarvix nao foi encontrado:", python); return 2; }
    if (!exists(app)) { fail(L"Os arquivos do Jarvix nao foram encontrados:", app); return 2; }

    static wchar_t cmd[CMD_MAX];
    /* O hardware_check e um script em app\tools: caminho relativo a base. */
    if (wcsncmp(module, L"app\\", 4) == 0) {
        _snwprintf_s(cmd, CMD_MAX, _TRUNCATE, L"\"%s\" \"%s\\%s\"%s", python, base, module, extra);
    } else {
        _snwprintf_s(cmd, CMD_MAX, _TRUNCATE, L"\"%s\" %s%s", python, module, extra);
    }
    for (int i = skip; i < argc; ++i) {
        size_t len = wcslen(cmd);
        _snwprintf_s(cmd + len, CMD_MAX - len, _TRUNCATE, L" \"%s\"", argv[i]);
    }
    LocalFree(argv);

    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si));
    si.cb = sizeof(si);
    ZeroMemory(&pi, sizeof(pi));
    DWORD flags = console ? CREATE_NEW_CONSOLE : (CREATE_NO_WINDOW | DETACHED_PROCESS);
    if (!CreateProcessW(python, cmd, NULL, NULL, FALSE, flags | CREATE_UNICODE_ENVIRONMENT, NULL, app, &si, &pi)) {
        wchar_t detail[512];
        _snwprintf_s(detail, 512, _TRUNCATE, L"Erro do Windows %lu ao iniciar:\n%s", GetLastError(), python);
        fail(L"Nao consegui iniciar o Jarvix.", detail);
        return 3;
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return 0;
}
