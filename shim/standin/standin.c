/*
 * standin.exe — a do-nothing process that ExitLag can see inside its own Wine prefix in place of the
 * game (which runs in Proton's prefix, out of ExitLag's sight). It is copied to the game's path, so
 * ExitLag's process scan finds "...\Path of Exile 2\<exe>" and associates its pid with the app.
 * Exits when its parent (ExitLag.exe) exits, or when the shim kills it.
 */
#include <windows.h>
#include <tlhelp32.h>

static DWORD parent_pid(void)
{
    DWORD self = GetCurrentProcessId(), ppid = 0;
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    PROCESSENTRY32W pe = { .dwSize = sizeof pe };
    if (snap == INVALID_HANDLE_VALUE) return 0;
    for (BOOL ok = Process32FirstW(snap, &pe); ok; ok = Process32NextW(snap, &pe))
        if (pe.th32ProcessID == self) { ppid = pe.th32ParentProcessID; break; }
    CloseHandle(snap);
    return ppid;
}

int WINAPI WinMain(HINSTANCE a, HINSTANCE b, LPSTR c, int d)
{
    (void)a; (void)b; (void)c; (void)d;
    HANDLE parent = OpenProcess(SYNCHRONIZE, FALSE, parent_pid());
    WaitForSingleObject(parent ? parent : GetCurrentProcess(), INFINITE);
    return 0;
}
