// LightPress Windows Explorer context menu extension (IContextMenu + IShellExtInit).
// Uses only Win32 API + minimal C runtime (no libstdc++, no pthread DLL dependency).
// Distributed inside the LightPress sparse MSIX FileExplorerContextMenus package.

#define STRICT
#define UNICODE
#define _UNICODE

#include <windows.h>
#include <shlobj.h>
#include <shlwapi.h>
#include <shellapi.h>
#include <objbase.h>
#include <ole2.h>
#include <cwchar>

void* operator new(size_t sz) {
    void* p = HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, sz ? sz : 1);
    if (!p) ExitProcess(0);
    return p;
}
void* operator new[](size_t sz) { return operator new(sz); }
void operator delete(void* p) { if (p) HeapFree(GetProcessHeap(), 0, p); }
void operator delete[](void* p) { if (p) HeapFree(GetProcessHeap(), 0, p); }
void operator delete(void* p, size_t) { if (p) HeapFree(GetProcessHeap(), 0, p); }
void operator delete[](void* p, size_t) { if (p) HeapFree(GetProcessHeap(), 0, p); }

// CLSID_LightPressContextMenu = 6A071550-4495-4C51-9D13-EC907A9C3D73
static const GUID CLSID_LightPressContextMenu =
    { 0x6a071550, 0x4495, 0x4c51, { 0x9d, 0x13, 0xec, 0x90, 0x7a, 0x9c, 0x3d, 0x73 } };

static HINSTANCE g_hInst = NULL;
static volatile LONG g_cLocks = 0;
static volatile LONG g_cObjects = 0;
static HBITMAP g_hBmp = NULL;  // Shared for process lifetime (COM surrogate is short-lived).

static const wchar_t* kRegKey = L"Software\\LightPress";
static const UINT kMaxFiles = 64;

static wchar_t* DupStrN(const wchar_t* s, size_t n) {
    if (!s) return NULL;
    wchar_t* p = (wchar_t*)HeapAlloc(GetProcessHeap(), 0, (n + 1) * sizeof(wchar_t));
    if (!p) return NULL;
    for (size_t i = 0; i < n; ++i) p[i] = s[i];
    p[n] = L'\0';
    return p;
}

static wchar_t* DupStr(const wchar_t* s) {
    return DupStrN(s ? s : L"", s ? wcslen(s) : 0);
}

// Small dynamic wide-string buffer (HeapAlloc-backed).
struct WBuf {
    wchar_t* p;
    size_t n, cap;

    WBuf() : p(NULL), n(0), cap(0) { reserve(256); }
    ~WBuf() { if (p) HeapFree(GetProcessHeap(), 0, p); }

    bool reserve(size_t need) {
        if (need <= cap) return true;
        size_t nc = cap ? cap : 256;
        while (nc < need) nc *= 2;
        wchar_t* np = p
            ? (wchar_t*)HeapReAlloc(GetProcessHeap(), 0, p, nc * sizeof(wchar_t))
            : (wchar_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, nc * sizeof(wchar_t));
        if (!np) return false;
        p = np;
        cap = nc;
        if (n == 0) p[0] = L'\0';
        return true;
    }

    void clear() { n = 0; if (p) p[0] = L'\0'; }

    void addN(const wchar_t* s, size_t len) {
        if (!len) return;
        if (!reserve(n + len + 1)) return;
        for (size_t i = 0; i < len; ++i) p[n++] = s[i];
        p[n] = L'\0';
    }

    void add(const wchar_t* s) { if (s) addN(s, wcslen(s)); }

    void ch(wchar_t c) { addN(&c, 1); }

    const wchar_t* c_str() const { return p ? p : L""; }
};

static bool IsArchiveExt(const wchar_t* path) {
    if (!path) return false;
    const wchar_t* slash1 = wcsrchr(path, L'\\');
    const wchar_t* slash2 = wcsrchr(path, L'/');
    const wchar_t* slash = slash1 > slash2 ? slash1 : slash2;
    const wchar_t* dot = wcsrchr(path, L'.');
    if (!dot || (slash && dot < slash)) return false;
    wchar_t ext[16];
    size_t len = wcslen(dot);
    if (len >= 16) return false;
    for (size_t i = 0; i <= len; ++i) {
        wchar_t c = dot[i];
        if (c >= L'A' && c <= L'Z') c = (wchar_t)(c - L'A' + L'a');
        ext[i] = c;
    }
    return wcscmp(ext, L".zpg") == 0 || wcscmp(ext, L".zp") == 0 ||
           wcscmp(ext, L".pak") == 0 || wcscmp(ext, L".zip") == 0 ||
           wcscmp(ext, L".7z") == 0;
}

static bool IsExistingFile(const wchar_t* p) {
    DWORD attr = GetFileAttributesW(p);
    return attr != INVALID_FILE_ATTRIBUTES && !(attr & FILE_ATTRIBUTE_DIRECTORY);
}

static void AppendQuotedArg(WBuf& out, const wchar_t* arg) {
    out.ch(L'"');
    size_t n = wcslen(arg), i = 0;
    while (i < n) {
        size_t bs = 0;
        while (i < n && arg[i] == L'\\') { ++bs; ++i; }
        if (i == n) {
            for (size_t k = 0; k < bs * 2; ++k) out.ch(L'\\');
        } else if (arg[i] == L'"') {
            for (size_t k = 0; k < bs * 2 + 1; ++k) out.ch(L'\\');
            out.ch(L'"');
            ++i;
        } else {
            for (size_t k = 0; k < bs; ++k) out.ch(L'\\');
            out.ch(arg[i++]);
        }
    }
    out.ch(L'"');
}

static void ReadExePath(WBuf& out) {
    out.clear();
    HKEY hk = NULL;
    if (RegOpenKeyExW(HKEY_CURRENT_USER, kRegKey, 0, KEY_READ, &hk) != ERROR_SUCCESS)
        return;
    wchar_t buf[1024] = {0};
    DWORD cb = sizeof(buf) - sizeof(wchar_t);
    DWORD type = 0;
    if (RegQueryValueExW(hk, L"ExePath", NULL, &type, (LPBYTE)buf, &cb) == ERROR_SUCCESS &&
        (type == REG_SZ || type == REG_EXPAND_SZ)) {
        buf[1023] = L'\0';
        out.add(buf);
    }
    RegCloseKey(hk);
    if (!IsExistingFile(out.c_str()))
        out.clear();
}

static HBITMAP EnsureMenuBitmap() {
    if (g_hBmp) return g_hBmp;

    HICON hIcon = NULL;
    WBuf exe;
    ReadExePath(exe);
    if (exe.n > 0) {
        HICON hLarge = NULL, hSmall = NULL;
        if (ExtractIconExW(exe.c_str(), 0, &hLarge, &hSmall, 1) > 0) {
            hIcon = hSmall ? hSmall : hLarge;
            if (hLarge && hLarge != hIcon) DestroyIcon(hLarge);
        }
    }
    if (!hIcon)
        hIcon = (HICON)LoadImageW(NULL, IDI_APPLICATION, IMAGE_ICON, 32, 32, LR_DEFAULTSIZE);

    int S = GetSystemMetrics(SM_CXSMICON);
    if (S < 16) S = 16;
    if (S > 24) S = 24;
    HDC hdcScreen = GetDC(NULL);
    HDC hdcMem = CreateCompatibleDC(hdcScreen);
    BITMAPINFO bmi = {};
    bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    bmi.bmiHeader.biWidth = S;
    bmi.bmiHeader.biHeight = -S;
    bmi.bmiHeader.biPlanes = 1;
    bmi.bmiHeader.biBitCount = 32;
    bmi.bmiHeader.biCompression = BI_RGB;
    void* pBits = NULL;
    HBITMAP hBmp = CreateDIBSection(hdcMem, &bmi, DIB_RGB_COLORS, &pBits, NULL, 0);
    if (hBmp && hdcMem && pBits) {
        HGDIOBJ old = SelectObject(hdcMem, hBmp);
        memset(pBits, 0, S * S * 4);
        DrawIconEx(hdcMem, 0, 0, hIcon, S, S, 0, NULL, DI_NORMAL);
        SelectObject(hdcMem, old);
        g_hBmp = hBmp;
        hBmp = NULL;
    }
    if (hBmp) DeleteObject(hBmp);
    if (hdcMem) DeleteDC(hdcMem);
    if (hdcScreen) ReleaseDC(NULL, hdcScreen);
    if (hIcon) DestroyIcon(hIcon);
    return g_hBmp;
}

static void AddMenuItem(HMENU hMenu, UINT pos, UINT id, const wchar_t* text, HBITMAP bmp) {
    MENUITEMINFOW mii;
    memset(&mii, 0, sizeof(mii));
    mii.cbSize = sizeof(mii);
    mii.fMask = MIIM_FTYPE | MIIM_ID | MIIM_STRING | MIIM_BITMAP;
    mii.fType = MFT_STRING;
    mii.wID = id;
    mii.dwTypeData = (LPWSTR)text;
    mii.hbmpItem = bmp;
    InsertMenuItemW(hMenu, pos, TRUE, &mii);
}

static void MakeStem(const wchar_t* path, WBuf& stem) {
    stem.clear();
    const wchar_t* s1 = wcsrchr(path, L'\\');
    const wchar_t* s2 = wcsrchr(path, L'/');
    const wchar_t* slash = s1 > s2 ? s1 : s2;
    const wchar_t* name = slash ? slash + 1 : path;
    const wchar_t* dot = wcsrchr(name, L'.');
    size_t len = (dot && dot != name) ? (size_t)(dot - name) : wcslen(name);
    while (len > 0 && (name[len - 1] == L' ' || name[len - 1] == L'.')) --len;
    if (len > 45) {
        stem.addN(name, 42);
        stem.add(L"...");
    } else {
        stem.addN(name, len);
    }
}

class CLightPressShellExt : public IShellExtInit, public IContextMenu {
public:
    CLightPressShellExt() : m_ref(1), m_count(0), m_idCmdFirst(0) {
        memset(m_files, 0, sizeof(m_files));
        InterlockedIncrement(&g_cObjects);
    }

    virtual ~CLightPressShellExt() {
        ClearFiles();
        InterlockedDecrement(&g_cObjects);
    }

    void ClearFiles() {
        for (UINT i = 0; i < m_count; ++i) {
            if (m_files[i]) {
                HeapFree(GetProcessHeap(), 0, m_files[i]);
                m_files[i] = NULL;
            }
        }
        m_count = 0;
    }

    void AddCandidate(const wchar_t* p) {
        if (m_count >= kMaxFiles) return;
        if (!IsArchiveExt(p) || !IsExistingFile(p)) return;
        for (UINT i = 0; i < m_count; ++i)
            if (wcscmp(m_files[i], p) == 0) return;
        wchar_t* copy = DupStr(p);
        if (copy) m_files[m_count++] = copy;
    }

    // IUnknown
    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_INVALIDARG;
        *ppv = NULL;
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_IShellExtInit)) {
            *ppv = (IShellExtInit*)this;
        } else if (IsEqualIID(riid, IID_IContextMenu)) {
            *ppv = (IContextMenu*)this;
        } else {
            return E_NOINTERFACE;
        }
        AddRef();
        return S_OK;
    }

    STDMETHODIMP_(ULONG) AddRef() override {
        return (ULONG)InterlockedIncrement(&m_ref);
    }

    STDMETHODIMP_(ULONG) Release() override {
        LONG r = InterlockedDecrement(&m_ref);
        if (r == 0) delete this;
        return (ULONG)r;
    }

    // IShellExtInit
    STDMETHODIMP Initialize(LPCITEMIDLIST pidlFolder, IDataObject* pDataObj, HKEY hkeyProgID) override {
        (void)pidlFolder;
        (void)hkeyProgID;
        ClearFiles();
        if (!pDataObj) return S_OK;

        FORMATETC fe = { CF_HDROP, NULL, DVASPECT_CONTENT, -1, TYMED_HGLOBAL };
        STGMEDIUM stm;
        memset(&stm, 0, sizeof(stm));
        if (SUCCEEDED(pDataObj->GetData(&fe, &stm))) {
            HDROP hd = (HDROP)stm.hGlobal;
            UINT cnt = DragQueryFileW(hd, 0xFFFFFFFF, NULL, 0);
            if (cnt > kMaxFiles) cnt = kMaxFiles;
            for (UINT i = 0; i < cnt; ++i) {
                UINT len = DragQueryFileW(hd, i, NULL, 0);
                if (!len || len > 8192) continue;
                wchar_t* buf = (wchar_t*)HeapAlloc(GetProcessHeap(), 0, (len + 4) * sizeof(wchar_t));
                if (buf) {
                    if (DragQueryFileW(hd, i, buf, len + 2) > 0)
                        AddCandidate(buf);
                    HeapFree(GetProcessHeap(), 0, buf);
                }
            }
            ReleaseStgMedium(&stm);
        }

        if (m_count == 0) {
            UINT cfIdList = RegisterClipboardFormatW(CFSTR_SHELLIDLIST);
            if (cfIdList) {
                FORMATETC fe2 = { (CLIPFORMAT)cfIdList, NULL, DVASPECT_CONTENT, -1, TYMED_HGLOBAL };
                STGMEDIUM stm2;
                memset(&stm2, 0, sizeof(stm2));
                if (SUCCEEDED(pDataObj->GetData(&fe2, &stm2))) {
                    LPIDA pida = (LPIDA)GlobalLock(stm2.hGlobal);
                    if (pida && pida->cidl > 0) {
                        LPCITEMIDLIST pidlParent = (LPCITEMIDLIST)((BYTE*)pida + pida->aoffset[0]);
                        UINT limit = pida->cidl > kMaxFiles ? kMaxFiles : pida->cidl;
                        for (UINT i = 0; i < limit; ++i) {
                            LPCITEMIDLIST pidlRel = (LPCITEMIDLIST)((BYTE*)pida + pida->aoffset[i + 1]);
                            LPITEMIDLIST pidlFull = ILCombine(pidlParent, pidlRel);
                            if (pidlFull) {
                                wchar_t sz[MAX_PATH * 2];
                                memset(sz, 0, sizeof(sz));
                                if (SHGetPathFromIDListW(pidlFull, sz))
                                    AddCandidate(sz);
                                ILFree(pidlFull);
                            }
                        }
                    }
                    if (pida) GlobalUnlock(stm2.hGlobal);
                    ReleaseStgMedium(&stm2);
                }
            }
        }
        return S_OK;
    }

    // IContextMenu
    STDMETHODIMP QueryContextMenu(HMENU hmenu, UINT indexMenu, UINT idCmdFirst,
                                 UINT idCmdLast, UINT uFlags) override {
        (void)idCmdLast;
        if ((uFlags & CMF_DEFAULTONLY) || m_count == 0)
            return MAKE_HRESULT(SEVERITY_SUCCESS, FACILITY_NULL, 0);

        m_idCmdFirst = idCmdFirst;
        HBITMAP bmp = EnsureMenuBitmap();
        HMENU hSub = CreatePopupMenu();
        if (!hSub) return E_OUTOFMEMORY;

        WBuf lbl2;
        if (m_count == 1) {
            WBuf stem;
            MakeStem(m_files[0], stem);
            lbl2.add(L"解压到 ");
            lbl2.add(stem.n > 0 ? stem.c_str() : L"同名文件夹");
            lbl2.ch(L'\\');
        } else {
            lbl2.add(L"解压到各自文件夹\\");
        }

        AddMenuItem(hSub, 0, idCmdFirst + 0, L"解压到此处", bmp);
        AddMenuItem(hSub, 1, idCmdFirst + 1, L"智能解压到此处", bmp);
        AddMenuItem(hSub, 2, idCmdFirst + 2, lbl2.c_str(), bmp);
        AddMenuItem(hSub, 3, idCmdFirst + 3, L"解压到其他文件夹...", bmp);
        AddMenuItem(hSub, 4, idCmdFirst + 4, L"用 LightPress 打开", bmp);

        MENUITEMINFOW mi;
        memset(&mi, 0, sizeof(mi));
        mi.cbSize = sizeof(mi);
        mi.fMask = MIIM_FTYPE | MIIM_ID | MIIM_STRING | MIIM_BITMAP | MIIM_SUBMENU;
        mi.fType = MFT_STRING;
        mi.wID = idCmdFirst + 15;
        mi.hSubMenu = hSub;
        mi.dwTypeData = (LPWSTR)L"LightPress";
        mi.hbmpItem = bmp;
        if (!InsertMenuItemW(hmenu, indexMenu, TRUE, &mi)) {
            DestroyMenu(hSub);
            return E_FAIL;
        }
        return MAKE_HRESULT(SEVERITY_SUCCESS, FACILITY_NULL, 16);
    }

    STDMETHODIMP GetCommandString(UINT_PTR idCmd, UINT uFlags, UINT* pwReserved,
                                  LPSTR pszName, UINT cchMax) override {
        (void)pwReserved;
        UINT off = (UINT)idCmd;
        if (off >= 16 && off >= m_idCmdFirst && (off - m_idCmdFirst) < 16)
            off -= m_idCmdFirst;
        if (off > 4) return E_INVALIDARG;

        static const char* kVerbsA[5] = {
            "lp_extract_here", "lp_smart_extract", "lp_extract_sub",
            "lp_extract_dialog", "lp_open"
        };
        static const wchar_t* kVerbsW[5] = {
            L"lp_extract_here", L"lp_smart_extract", L"lp_extract_sub",
            L"lp_extract_dialog", L"lp_open"
        };
        static const char* kHelpA[5] = {
            "Extract archive to current folder using LightPress",
            "Smart extract archive avoiding scattered files using LightPress",
            "Extract archive to its own folder using LightPress",
            "Extract archive to a folder you choose using LightPress",
            "Open archive in LightPress window"
        };
        static const wchar_t* kHelpW[5] = {
            L"用 LightPress 解压到当前文件夹",
            L"用 LightPress 智能解压（自动避免散落文件和多余嵌套目录）",
            L"用 LightPress 解压到以压缩包命名的文件夹",
            L"选择目标文件夹后用 LightPress 解压",
            L"在 LightPress 窗口中浏览并打开此压缩包"
        };

        if (!pszName || !cchMax) return S_OK;
        if (uFlags == GCS_VERBA) { lstrcpynA(pszName, kVerbsA[off], (int)cchMax); return S_OK; }
        if (uFlags == GCS_VERBW) { lstrcpynW((LPWSTR)pszName, kVerbsW[off], (int)cchMax); return S_OK; }
        if (uFlags == GCS_HELPTEXTA) { lstrcpynA(pszName, kHelpA[off], (int)cchMax); return S_OK; }
        if (uFlags == GCS_HELPTEXTW) { lstrcpynW((LPWSTR)pszName, kHelpW[off], (int)cchMax); return S_OK; }
        return E_NOTIMPL;
    }

    STDMETHODIMP InvokeCommand(LPCMINVOKECOMMANDINFO pici) override {
        if (!pici) return E_INVALIDARG;
        int offset = -1;
        ULONG_PTR verb = (ULONG_PTR)pici->lpVerb;
        if (HIWORD(verb) != 0) {
            const char* vs = (const char*)pici->lpVerb;
            if (!lstrcmpiA(vs, "lp_extract_here")) offset = 0;
            else if (!lstrcmpiA(vs, "lp_smart_extract")) offset = 1;
            else if (!lstrcmpiA(vs, "lp_extract_sub")) offset = 2;
            else if (!lstrcmpiA(vs, "lp_extract_dialog")) offset = 3;
            else if (!lstrcmpiA(vs, "lp_open")) offset = 4;
        } else {
            int raw = (int)(verb & 0xFFFF);
            if (raw >= 0 && raw <= 4) offset = raw;
            else if (m_idCmdFirst > 0 && raw - (int)m_idCmdFirst >= 0 && raw - (int)m_idCmdFirst <= 4)
                offset = raw - (int)m_idCmdFirst;
        }
        if (offset < 0 || offset > 4 || m_count == 0)
            return E_INVALIDARG;

        WBuf exe;
        ReadExePath(exe);
        if (exe.n == 0) {
            MessageBoxW(pici->hwnd,
                        L"找不到 LightPress.exe。请打开 LightPress 主程序，在「设置」中重新开启「右键菜单集成」。",
                        L"LightPress", MB_OK | MB_ICONWARNING);
            return E_FAIL;
        }

        WBuf cmd;
        AppendQuotedArg(cmd, exe.c_str());
        if (offset == 4) {
            cmd.add(L" --extract ");
            AppendQuotedArg(cmd, m_files[0]);
        } else {
            static const wchar_t* kModes[4] = { L"here", L"smart", L"sub", L"dialog" };
            cmd.add(L" --shell-extract ");
            AppendQuotedArg(cmd, kModes[offset]);
            cmd.add(L" --");
            for (UINT i = 0; i < m_count; ++i) {
                cmd.ch(L' ');
                AppendQuotedArg(cmd, m_files[i]);
            }
        }

        WBuf workDir;
        {
            const wchar_t* p0 = m_files[0];
            const wchar_t* s1 = wcsrchr(p0, L'\\');
            const wchar_t* s2 = wcsrchr(p0, L'/');
            const wchar_t* slash = s1 > s2 ? s1 : s2;
            if (slash) workDir.addN(p0, (size_t)(slash - p0));
        }

        STARTUPINFOW si;
        memset(&si, 0, sizeof(si));
        si.cb = sizeof(si);
        PROCESS_INFORMATION pi;
        memset(&pi, 0, sizeof(pi));
        BOOL ok = CreateProcessW(NULL, cmd.p, NULL, NULL, FALSE,
                                 CREATE_UNICODE_ENVIRONMENT, NULL,
                                 workDir.n ? workDir.p : NULL, &si, &pi);
        if (!ok) {
            DWORD err = GetLastError();
            wchar_t msg[256];
            wsprintfW(msg, L"启动 LightPress 失败（错误码 %lu）。\r\n请重新开启右键菜单集成后再试。", (unsigned long)err);
            MessageBoxW(pici->hwnd, msg, L"LightPress", MB_OK | MB_ICONERROR);
            return HRESULT_FROM_WIN32(err ? err : 1);
        }
        CloseHandle(pi.hThread);
        CloseHandle(pi.hProcess);
        return S_OK;
    }

private:
    LONG m_ref;
    UINT m_count;
    UINT m_idCmdFirst;
    wchar_t* m_files[kMaxFiles];
};

class CLightPressClassFactory : public IClassFactory {
public:
    CLightPressClassFactory() : m_ref(1) {}

    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_INVALIDARG;
        *ppv = NULL;
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_IClassFactory)) {
            *ppv = (IClassFactory*)this;
            AddRef();
            return S_OK;
        }
        return E_NOINTERFACE;
    }

    STDMETHODIMP_(ULONG) AddRef() override {
        return (ULONG)InterlockedIncrement(&m_ref);
    }

    STDMETHODIMP_(ULONG) Release() override {
        LONG r = InterlockedDecrement(&m_ref);
        if (r == 0) delete this;
        return (ULONG)r;
    }

    STDMETHODIMP CreateInstance(IUnknown* pUnkOuter, REFIID riid, void** ppv) override {
        if (pUnkOuter) return CLASS_E_NOAGGREGATION;
        CLightPressShellExt* obj = new CLightPressShellExt();
        if (!obj) return E_OUTOFMEMORY;
        HRESULT hr = obj->QueryInterface(riid, ppv);
        obj->Release();
        return hr;
    }

    STDMETHODIMP LockServer(BOOL fLock) override {
        if (fLock) InterlockedIncrement(&g_cLocks);
        else InterlockedDecrement(&g_cLocks);
        return S_OK;
    }

private:
    LONG m_ref;
};

extern "C" BOOL WINAPI DllMain(HINSTANCE hInst, DWORD reason, LPVOID lpReserved) {
    (void)lpReserved;
    if (reason == DLL_PROCESS_ATTACH) {
        g_hInst = hInst;
        DisableThreadLibraryCalls(hInst);
    }
    return TRUE;
}

extern "C" __declspec(dllexport) HRESULT STDAPICALLTYPE DllGetClassObject(REFCLSID rclsid, REFIID riid, LPVOID* ppv) {
    if (!IsEqualCLSID(rclsid, CLSID_LightPressContextMenu))
        return CLASS_E_CLASSNOTAVAILABLE;
    CLightPressClassFactory* cf = new CLightPressClassFactory();
    if (!cf) return E_OUTOFMEMORY;
    HRESULT hr = cf->QueryInterface(riid, ppv);
    cf->Release();
    return hr;
}

extern "C" __declspec(dllexport) HRESULT STDAPICALLTYPE DllCanUnloadNow(void) {
    return (g_cLocks == 0 && g_cObjects == 0) ? S_OK : S_FALSE;
}

extern "C" __declspec(dllexport) HRESULT STDAPICALLTYPE DllRegisterServer(void) {
    return S_OK;  // Registration is done by MSIX packaged COM
}

extern "C" __declspec(dllexport) HRESULT STDAPICALLTYPE DllUnregisterServer(void) {
    return S_OK;
}
