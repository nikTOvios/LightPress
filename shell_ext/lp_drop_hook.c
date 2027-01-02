/* LightPress native file drag-and-drop hook for Windows.
 *
 * Why native C instead of a Python ctypes WndProc / SetWindowSubclass callback:
 * Tkinter's native mainloop releases the Python GIL around its event loop and
 * dispatches Win32 messages synchronously. Entering a Python ctypes callback from
 * inside that GIL-released Tcl window message path (and re-releasing GIL for inner
 * Win32 calls) triggers fatal GIL-state errors in Python 3.14
 * (PyEval_RestoreThread: current Python thread state is NULL -> 0xC0000409).
 *
 * This DLL handles WM_DROPFILES entirely in C, queues wide-character paths in a
 * same-thread linked list (both WndProc and Python's root.after timer run on the
 * GUI thread, so producer and consumer are strictly serialized), and lets Python
 * poll with lp_drop_poll() from its timer callback. Zero Python callbacks run from
 * native window message dispatch.
 */

#define STRICT
#define UNICODE
#define _UNICODE

#include <windows.h>
#include <shellapi.h>

static HWND g_hwnd = NULL;
static WNDPROC g_old_proc = NULL;

typedef struct _DropNode {
    struct _DropNode* next;
    DWORD chars;  /* number of WCHAR code units in data (excluding trailing double NUL) */
    WCHAR data[1];
} DropNode;

static DropNode* g_head = NULL;
static DropNode* g_tail = NULL;

static void FreeAllNodes(void) {
    DropNode* cur = g_head;
    while (cur) {
        DropNode* nxt = cur->next;
        HeapFree(GetProcessHeap(), 0, cur);
        cur = nxt;
    }
    g_head = NULL;
    g_tail = NULL;
}

static void EnqueueDrop(HDROP hd) {
    UINT count = DragQueryFileW(hd, 0xFFFFFFFF, NULL, 0);
    if (count == 0 || count > 512) {
        DragFinish(hd);
        return;
    }
    DWORD total_chars = 0;
    UINT lengths[512];
    for (UINT i = 0; i < count; ++i) {
        UINT len = DragQueryFileW(hd, i, NULL, 0);
        if (len == 0 || len > 32767) len = 0;
        lengths[i] = len;
        total_chars += (DWORD)len + 1;
    }
    /* Cap single batch size (65536 WCHARs ~128KB) to keep polling bounded. */
    if (total_chars == 0 || total_chars > 60000) {
        DragFinish(hd);
        return;
    }

    size_t bytes = sizeof(DropNode) - sizeof(WCHAR) + ((size_t)total_chars + 2) * sizeof(WCHAR);
    DropNode* node = (DropNode*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, bytes);
    if (!node) {
        DragFinish(hd);
        return;
    }
    DWORD off = 0;
    for (UINT i = 0; i < count; ++i) {
        UINT len = lengths[i];
        if (len > 0) {
            DragQueryFileW(hd, i, node->data + off, len + 1);
            off += len;
            node->data[off++] = L'\0';
        }
    }
    node->chars = off;  /* includes per-item NULs; text ends with double NUL via zero-init */
    node->next = NULL;

    if (g_tail) g_tail->next = node;
    else g_head = node;
    g_tail = node;

    DragFinish(hd);
}

static LRESULT CALLBACK DropWndProc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    if (msg == WM_DROPFILES) {
        EnqueueDrop((HDROP)wParam);
        return 0;
    }
    if (msg == WM_NCDESTROY) {
        /* Restore original WndProc so window destruction is 100% native afterwards. */
        WNDPROC oldp = g_old_proc;
        if (oldp) {
            SetWindowLongPtrW(hwnd, GWLP_WNDPROC, (LONG_PTR)oldp);
            g_old_proc = NULL;
        }
        if (g_hwnd == hwnd) g_hwnd = NULL;
        DragAcceptFiles(hwnd, FALSE);
        FreeAllNodes();
        if (oldp) return CallWindowProcW(oldp, hwnd, msg, wParam, lParam);
        return 0;
    }
    if (g_old_proc) {
        return CallWindowProcW(g_old_proc, hwnd, msg, wParam, lParam);
    }
    return DefWindowProcW(hwnd, msg, wParam, lParam);
}

__declspec(dllexport) int __stdcall lp_drop_install(void* hwnd_ptr) {
    HWND hwnd = (HWND)hwnd_ptr;
    if (!hwnd || !IsWindow(hwnd)) return 0;
    if (g_hwnd == hwnd && g_old_proc) return 1;
    if (g_old_proc) {
        /* Uninstall previous hook on another window first */
        if (g_hwnd && IsWindow(g_hwnd)) {
            SetWindowLongPtrW(g_hwnd, GWLP_WNDPROC, (LONG_PTR)g_old_proc);
            DragAcceptFiles(g_hwnd, FALSE);
        }
        g_hwnd = NULL;
        g_old_proc = NULL;
        FreeAllNodes();
    }
    SetLastError(0);
    LONG_PTR prev = SetWindowLongPtrW(hwnd, GWLP_WNDPROC, (LONG_PTR)DropWndProc);
    if (!prev) {
        DWORD err = GetLastError();
        if (err != 0) return 0;
    }
    g_old_proc = (WNDPROC)prev;
    g_hwnd = hwnd;
    DragAcceptFiles(hwnd, TRUE);
    return 1;
}

/* Returns number of WCHARs written into out (0 when no pending batch), -1 if capacity too small. */
__declspec(dllexport) int __stdcall lp_drop_poll(WCHAR* out, int cap_wchars) {
    if (!out || cap_wchars <= 2) return -1;
    if (!g_head) return 0;
    DropNode* n = g_head;
    if (n->chars + 1 > (DWORD)cap_wchars) {
        /* Batch too big for caller buffer: discard it cleanly */
        g_head = n->next;
        if (!g_head) g_tail = NULL;
        HeapFree(GetProcessHeap(), 0, n);
        return -1;
    }
    DWORD chars = n->chars;
    for (DWORD i = 0; i < chars; ++i) out[i] = n->data[i];
    out[chars] = L'\0';
    out[chars + 1] = L'\0';
    g_head = n->next;
    if (!g_head) g_tail = NULL;
    HeapFree(GetProcessHeap(), 0, n);
    return (int)chars;
}

__declspec(dllexport) void __stdcall lp_drop_uninstall(void) {
    if (g_hwnd && g_old_proc && IsWindow(g_hwnd)) {
        SetWindowLongPtrW(g_hwnd, GWLP_WNDPROC, (LONG_PTR)g_old_proc);
        DragAcceptFiles(g_hwnd, FALSE);
    }
    g_hwnd = NULL;
    g_old_proc = NULL;
    FreeAllNodes();
}

BOOL WINAPI DllMain(HINSTANCE hInst, DWORD reason, LPVOID reserved) {
    (void)reserved;
    if (reason == DLL_PROCESS_DETACH) {
        /* Do not touch windows during process detach; just free queued memory. */
        (void)hInst;
        FreeAllNodes();
    }
    return TRUE;
}
