/*
 * Stub for ExitLag's NetFilter SDK WFP driver (nfextlag.sys).
 *
 * Wine cannot load the real one (it imports fwpkclnt.sys, the kernel WFP API, which Wine does not
 * have), so the `nfextlag` kernel-driver service never reaches RUNNING and ExitLag reports
 * "No packet redirection methods available". This driver does nothing but load successfully;
 * all real work happens in the nfapi.dll shim. Its version resource matches the real driver
 * (1.7.3.4, "ext10" in ExitLag 5.25) because ExitLag checks the file version.
 */
#include <ddk/wdm.h>

static void NTAPI stub_unload(PDRIVER_OBJECT driver)
{
    (void)driver;
}

NTSTATUS NTAPI DriverEntry(PDRIVER_OBJECT driver, PUNICODE_STRING registry)
{
    (void)registry;
    driver->DriverUnload = stub_unload;
    DbgPrint("nfextlag stub: loaded\n");
    return STATUS_SUCCESS;
}
