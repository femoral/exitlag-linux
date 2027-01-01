/*
 * fakelag.exe: ExitLag's side of the driver API, for tests/e2e. Loads nfapi.dll (the shim) from its own
 * directory and decides like ExitLag does (docs/internals.md, "UDP"):
 *   UDP to ports 27000-27999  "proxify": nothing posted; the relay (another thread) answers
 *                             "relay:<data>" through nf_udpPostReceive
 *   … payload "late"          the same, 2.5 s later
 *   UDP to other ports        pass: nf_udpPostSend, then nf_udpAddRemoteAddrRule
 *   UDP payload "reset"       (pass) then nf_udpEnableFiltering, as on a change of ExitLag's rules
 *   TCP to port 50001         "proxify": redirected to a local proxy here, which only serves a connection
 *                             from the announced local port and answers "relay:<data>"
 *   TCP to other ports        pass
 * Relays are kept as ExitLag keeps them: one per local port and server, answering to the endpoint that
 * opened it for as long as it lives, whichever endpoint sends. udpClosed only detaches it, and a
 * detached relay drops its replies (ExitLag does so for some apps, and closes the relays of others).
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

#define PROXY_PORT 47820
static volatile LONG tcp_port; /* local port of the last proxified connection */

static DWORD WINAPI tcp_proxy(LPVOID arg)
{
    SOCKET ls = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(PROXY_PORT) }, from;
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(ls, (struct sockaddr *)&a, sizeof a) || listen(ls, 5)) printf("tcp proxy: error %d\n", WSAGetLastError());
    for (;;) {
        int n = sizeof from;
        char buf[200] = "relay:";
        SOCKET c = accept(ls, (struct sockaddr *)&from, &n);
        if (c == INVALID_SOCKET) return 0;
        if (ntohs(from.sin_port) == tcp_port && (n = recv(c, buf + 6, 100, 0)) > 0) send(c, buf, 6 + n, 0);
        closesocket(c);
    }
}

static void tcp_connect(void *self, ID id, unsigned char *info)
{
    char name[MAX_PATH];
    who(*(DWORD *)(info + 4), name, sizeof name);
    struct sockaddr_in *local = (void *)(info + 11), *remote = (void *)(info + 39);
    int relay = remote->sin_port == htons(50001);
    printf("tcpConnectRequest %llu [%s] -> %s\n", id, name, relay ? "proxify" : "pass");
    if (relay) {
        tcp_port = ntohs(local->sin_port);
        remote->sin_port = htons(PROXY_PORT);
        remote->sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    }
}

/* udpCreated etc. come on one thread, replies on others: they only read a relay's fields */
static struct { ID id; unsigned short port; } endpoints[1000];
static struct relay { ID id; unsigned short lport; unsigned char remote[28]; volatile int detached; } relays[1000];
static int nendpoints, nrelays;

static void udp_created(void *self, ID id, const unsigned char *info) /* packed: pid u32, family u16, local[28] */
{
    char name[MAX_PATH];
    who(*(const DWORD *)info, name, sizeof name);
    unsigned short port = ntohs(*(const unsigned short *)(info + 8));
    if (nendpoints < 1000) { endpoints[nendpoints].id = id; endpoints[nendpoints++].port = port; }
    printf("udpCreated %llu [%s] family %u port %u\n", id, name, *(const unsigned short *)(info + 4), port);
}

static void udp_closed(void *self, ID id, const unsigned char *info)
{
    for (int i = 0; i < nrelays; i++) if (relays[i].id == id) relays[i].detached = 1;
    printf("udpClosed %llu\n", id);
}

struct reply { struct relay *relay; unsigned char opts[9]; int len; char data[2048]; };
static DWORD WINAPI answer(LPVOID arg)
{
    struct reply *r = arg;
    if (strstr(r->data, ":late")) Sleep(2500);
    if (r->relay->detached) printf("reply of a detached relay dropped\n");
    else post_receive(r->relay->id, r->relay->remote, r->data, r->len, r->opts);
    free(r);
    return 0;
}

static struct relay *relay_for(ID id, const unsigned char *remote)
{
    unsigned short lport = 0;
    for (int i = 0; i < nendpoints; i++) if (endpoints[i].id == id) lport = endpoints[i].port;
    for (int i = 0; i < nrelays; i++)
        if (relays[i].lport == lport && !memcmp(relays[i].remote, remote, 28)) return &relays[i];
    if (nrelays == 1000) return NULL;
    relays[nrelays].id = id;
    relays[nrelays].lport = lport;
    memcpy(relays[nrelays].remote, remote, 28);
    return &relays[nrelays++];
}

static void udp_send(void *self, ID id, const unsigned char *remote, const char *buf, int len, const unsigned char *opts)
{
    unsigned port = ntohs(*(const unsigned short *)(remote + 2));
    if (port / 1000 == 27) {
        struct reply *r = calloc(1, sizeof *r);
        r->relay = relay_for(id, remote);
        if (!r->relay) return;
        memcpy(r->opts, opts, 9 + *(const long *)(opts + 4)); /* ExitLag copies it: must be readable */
        r->len = snprintf(r->data, sizeof r->data, "relay:%.*s", len, buf);
        CloseHandle(CreateThread(NULL, 0, answer, r, 0, NULL));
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

/* A datagram too big for the buffer of an overlapped receive, with the datagram already there or still to
 * come: how often is the operation reported (as failed at once, or through the completion port)? */
static int reports(int waiting)
{
    int (WINAPI *receive)(SOCKET, WSABUF *, DWORD, DWORD *, DWORD *, OVERLAPPED *, void *) =
        (void *)GetProcAddress(GetModuleHandleA("ws2_32.dll"), "WSARecv"); /* as ExitLag's unpacker finds it */
    SOCKET in = socket(AF_INET, SOCK_DGRAM, 0), out = socket(AF_INET, SOCK_DGRAM, 0);
    struct sockaddr_in a = { .sin_family = AF_INET };
    int n = sizeof a, count = 0;
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    bind(in, (struct sockaddr *)&a, sizeof a);
    getsockname(in, (struct sockaddr *)&a, &n);
    connect(out, (struct sockaddr *)&a, sizeof a);
    HANDLE port = CreateIoCompletionPort((HANDLE)in, NULL, 1, 1);
    char data[3000] = "", buf[1000];
    WSABUF b = { sizeof buf, buf };
    DWORD got = 0, flags = 0;
    OVERLAPPED ov = { 0 }, *done;
    ULONG_PTR key;
    if (waiting) { send(out, data, sizeof data, 0); Sleep(100); }
    if (receive(in, &b, 1, &got, &flags, &ov, NULL) && WSAGetLastError() != WSA_IO_PENDING) count++;
    if (!waiting) send(out, data, sizeof data, 0);
    for (;;) {
        done = NULL;
        GetQueuedCompletionStatus(port, &got, &key, &done, 500);
        if (!done) break;
        count++;
    }
    closesocket(in);
    closesocket(out);
    CloseHandle(port);
    return count;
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
    WSADATA wsa;
    WSAStartup(MAKEWORD(2, 2), &wsa);
    CloseHandle(CreateThread(NULL, 0, tcp_proxy, NULL, 0, NULL));
    printf("truncated receive reported: %d waiting, %d later\n", reports(1), reports(0));
    static void *handler[1] = { vtable };
    init("nfextlag", handler);
    printf("fakelag ready\n");
    Sleep(150000);
    return 0;
}
