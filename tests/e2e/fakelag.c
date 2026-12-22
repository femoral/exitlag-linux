/*
 * fakelag.exe: ExitLag's side of the driver API, for tests/e2e. Loads nfapi.dll (the shim) from its own
 * directory and decides like ExitLag does (docs/internals.md, "UDP"):
 *   UDP to ports 27000-27999  "proxify": nothing posted; the relay (another thread) answers
 *                             "relay:<data>" through nf_udpPostReceive
 *   … payload "late"          the same, 2.5 s later
 *   UDP to other ports        pass: nf_udpPostSend, then nf_udpAddRemoteAddrRule
 *   UDP payload "reset"       (pass) then nf_udpEnableFiltering, as on a change of ExitLag's rules
 *   TCP                       pass, always
 * Prints one line per event.
 */
#include <winsock2.h>
#include <windows.h>
#include <stdio.h>
#include <string.h>

typedef unsigned __int64 ID;
typedef int (*post_fn)(ID, const unsigned char *, const char *, int, void *);
typedef int (*id_fn)(ID);
typedef int (*rule_fn)(ID, void *);
typedef BOOL (*name_fn)(DWORD, wchar_t *, DWORD);
static post_fn post_send, post_receive;
static id_fn enable_filtering;
static rule_fn add_rule;
static name_fn process_name;

static void nothing(void *self) { (void)self; }

static void who(DWORD pid, char *out, int n)
{
    wchar_t w[MAX_PATH] = L"";
    process_name(pid, w, MAX_PATH);
    WideCharToMultiByte(CP_UTF8, 0, w, -1, out, n, NULL, NULL);
}

static void tcp_connect(void *self, ID id, unsigned char *info)
{
    char name[MAX_PATH];
    who(*(DWORD *)(info + 4), name, sizeof name);
    printf("tcpConnectRequest %llu [%s]\n", id, name);
}

static void udp_created(void *self, ID id, const unsigned char *info) /* packed: pid u32, family u16, local[28] */
{
    char name[MAX_PATH];
    who(*(const DWORD *)info, name, sizeof name);
    printf("udpCreated %llu [%s] family %u port %u\n", id, name, *(const unsigned short *)(info + 4),
           ntohs(*(const unsigned short *)(info + 8)));
}

static void udp_closed(void *self, ID id, const unsigned char *info) { printf("udpClosed %llu\n", id); }

struct reply { ID id; unsigned char remote[28], opts[9]; int len; char data[2048]; };
static DWORD WINAPI relay(LPVOID arg)
{
    struct reply *r = arg;
    if (strstr(r->data, ":late")) Sleep(2500);
    post_receive(r->id, r->remote, r->data, r->len, r->opts);
    free(r);
    return 0;
}

static void udp_send(void *self, ID id, const unsigned char *remote, const char *buf, int len, const unsigned char *opts)
{
    unsigned port = ntohs(*(const unsigned short *)(remote + 2));
    if (port / 1000 == 27) {
        struct reply *r = calloc(1, sizeof *r);
        r->id = id;
        memcpy(r->remote, remote, 28);
        memcpy(r->opts, opts, 9 + *(const long *)(opts + 4)); /* ExitLag copies it: must be readable */
        r->len = snprintf(r->data, sizeof r->data, "relay:%.*s", len, buf);
        CloseHandle(CreateThread(NULL, 0, relay, r, 0, NULL));
        printf("udpSend %llu %u -> proxify\n", id, port);
        return;
    }
    printf("udpSend %llu %u -> pass\n", id, port);
    post_send(id, remote, buf, len, (void *)opts);
    unsigned char rule[19] = { 0 };
    memcpy(rule, remote + 4, 4);
    memcpy(rule + 16, remote + 2, 2);
    rule[18] = 1;
    add_rule(id, rule);
    if (len == 5 && !memcmp(buf, "reset", 5)) enable_filtering(id);
}

int main(void)
{
    setvbuf(stdout, NULL, _IONBF, 0);
    HMODULE m = LoadLibraryA("nfapi.dll");
#define F(name) (void *)GetProcAddress(m, name)
    int (*init)(const char *, void *) = F("?nf_init@nfapi@@YA?AW4_NF_STATUS@@PEBDPEAVNF_EventHandler@1@@Z");
    post_send = F("?nf_udpPostSend@nfapi@@YA?AW4_NF_STATUS@@_KPEBEPEBDHPEFAU_NF_UDP_OPTIONS@1@@Z");
    post_receive = F("?nf_udpPostReceive@nfapi@@YA?AW4_NF_STATUS@@_KPEBEPEBDHPEFAU_NF_UDP_OPTIONS@1@@Z");
    enable_filtering = F("?nf_udpEnableFiltering@nfapi@@YA?AW4_NF_STATUS@@_K@Z");
    add_rule = F("?nf_udpAddRemoteAddrRule@nfapi@@YA?AW4_NF_STATUS@@_KPEFAU_NF_UDP_REMOTE_ADDR_RULE@1@@Z");
    process_name = F("?nf_getProcessNameFromKernel@nfapi@@YAHKPEA_WK@Z");
    if (!init || !post_send || !post_receive || !enable_filtering || !add_rule || !process_name) {
        printf("nfapi.dll: missing export\n");
        return 1;
    }
    static void *vtable[18]; /* NF_EventHandler's slots, in SDK order */
    for (int i = 0; i < 18; i++) vtable[i] = (void *)nothing;
    vtable[2] = (void *)tcp_connect;
    vtable[9] = (void *)udp_created;
    vtable[11] = (void *)udp_closed;
    vtable[13] = (void *)udp_send;
    static void *handler[1] = { vtable };
    init("nfextlag", handler);
    printf("fakelag ready\n");
    Sleep(120000);
    return 0;
}
