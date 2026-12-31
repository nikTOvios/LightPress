/* Implementation of the POSIX compatibility layer (Linux / macOS). */
#ifndef _WIN32

#include "posix_compat.h"
#include <locale.h>
#include <stdatomic.h>

#ifndef S_ISLNK
#define S_ISLNK(m) (((m) & S_IFMT) == S_IFLNK)
#endif

#define MAGIC_FILE 0x46494C45u
#define MAGIC_DIR  0x44495245u
#define MAGIC_THR  0x54485244u

static __thread DWORD tls_last_error = 0;

void SetLastError(DWORD err) { tls_last_error = err; }
DWORD GetLastError(void) { return tls_last_error; }

static DWORD map_errno_to_win(int e)
{
    switch (e) {
        case ENOENT: return ERROR_FILE_NOT_FOUND;
        case EEXIST: return ERROR_ALREADY_EXISTS;
        case EACCES:
        case EPERM: return ERROR_ACCESS_DENIED;
        case ENOTDIR: return ERROR_PATH_NOT_FOUND;
        case ENOSPC: return 112u; /* ERROR_DISK_FULL */
        default: return (DWORD)(e ? e : (int)ERROR_FILE_NOT_FOUND);
    }
}

static void set_err_from_errno(void)
{
    tls_last_error = map_errno_to_win(errno);
}

/* ---------- UTF-8 <-> wchar_t (wchar_t is 32-bit on Linux and macOS) ---------- */

static int decode_one_utf8(const unsigned char *s, size_t len, uint32_t *cp, size_t *used)
{
    if (!len) return 0;
    unsigned char c0 = s[0];
    if (c0 < 0x80) { *cp = c0; *used = 1; return 1; }
    if ((c0 & 0xE0) == 0xC0 && len >= 2 && (s[1] & 0xC0) == 0x80) {
        uint32_t v = ((uint32_t)(c0 & 0x1F) << 6) | (s[1] & 0x3F);
        if (v < 0x80) return 0;
        *cp = v; *used = 2; return 1;
    }
    if ((c0 & 0xF0) == 0xE0 && len >= 3 && (s[1] & 0xC0) == 0x80 && (s[2] & 0xC0) == 0x80) {
        uint32_t v = ((uint32_t)(c0 & 0x0F) << 12) | ((uint32_t)(s[1] & 0x3F) << 6) | (s[2] & 0x3F);
        if (v < 0x800 || (v >= 0xD800 && v <= 0xDFFF)) return 0;
        *cp = v; *used = 3; return 1;
    }
    if ((c0 & 0xF8) == 0xF0 && len >= 4 && (s[1] & 0xC0) == 0x80 && (s[2] & 0xC0) == 0x80 && (s[3] & 0xC0) == 0x80) {
        uint32_t v = ((uint32_t)(c0 & 0x07) << 18) | ((uint32_t)(s[1] & 0x3F) << 12) | ((uint32_t)(s[2] & 0x3F) << 6) | (s[3] & 0x3F);
        if (v < 0x10000 || v > 0x10FFFF) return 0;
        *cp = v; *used = 4; return 1;
    }
    return 0;
}

static size_t encode_one_utf8(uint32_t cp, char out[4])
{
    if (cp < 0x80) { out[0] = (char)cp; return 1; }
    if (cp < 0x800) {
        out[0] = (char)(0xC0 | (cp >> 6));
        out[1] = (char)(0x80 | (cp & 0x3F));
        return 2;
    }
    if (cp >= 0xD800 && cp <= 0xDFFF) cp = 0xFFFD;
    if (cp < 0x10000) {
        out[0] = (char)(0xE0 | (cp >> 12));
        out[1] = (char)(0x80 | ((cp >> 6) & 0x3F));
        out[2] = (char)(0x80 | (cp & 0x3F));
        return 3;
    }
    out[0] = (char)(0xF0 | (cp >> 18));
    out[1] = (char)(0x80 | ((cp >> 12) & 0x3F));
    out[2] = (char)(0x80 | ((cp >> 6) & 0x3F));
    out[3] = (char)(0x80 | (cp & 0x3F));
    return 4;
}

int MultiByteToWideChar(UINT cp, DWORD flags, const char *src, int cb, wchar_t *dst, int cch)
{
    (void)cp;
    if (!src) return 0;
    size_t max_in = (cb < 0) ? strlen(src) : (size_t)cb;
    int count_nul = (cb < 0);
    int strict = (flags & MB_ERR_INVALID_CHARS) != 0;
    size_t pos = 0;
    int produced = 0;
    while (pos < max_in) {
        uint32_t cpv = 0;
        size_t used = 0;
        if (!decode_one_utf8((const unsigned char *)src + pos, max_in - pos, &cpv, &used)) {
            if (strict) { SetLastError(ERROR_NO_UNICODE_TRANSLATION); return 0; }
            cpv = 0xFFFD; used = 1;
        }
        pos += used;
        if (cch > 0 && dst && produced < cch) dst[produced] = (wchar_t)cpv;
        produced++;
    }
    if (count_nul) {
        if (cch > 0 && dst && produced < cch) dst[produced] = 0;
        produced++;
    }
    return produced;
}

int WideCharToMultiByte(UINT cp, DWORD flags, const wchar_t *src, int cch, char *dst, int cb, const char *def, BOOL *used_def)
{
    (void)cp; (void)flags; (void)def; (void)used_def;
    if (!src) return 0;
    size_t max_in = (cch < 0) ? wcslen(src) : (size_t)cch;
    int count_nul = (cch < 0);
    int produced = 0;
    for (size_t i = 0; i < max_in; i++) {
        char tmp[4];
        size_t n = encode_one_utf8((uint32_t)src[i], tmp);
        for (size_t k = 0; k < n; k++) {
            if (cb > 0 && dst && produced < cb) dst[produced] = tmp[k];
            produced++;
        }
    }
    if (count_nul) {
        if (cb > 0 && dst && produced < cb) dst[produced] = 0;
        produced++;
    }
    return produced;
}

/* Internal wchar path (may use '\' or '/') -> OS UTF-8 path (always '/') */
static int wpath_to_os(const wchar_t *w, char *out, size_t cap)
{
    if (!w || !out || cap < 2) return 0;
    /* Strip Win32 extended-length prefix added by root_set. */
    if (w[0] == 0x5C && w[1] == 0x5C && w[2] == L'?' && w[3] == 0x5C) {
        w += 4;
        if (w[0] == L'U' && w[1] == L'N' && w[2] == L'C' && w[3] == 0x5C) w += 4;
    }
    size_t o = 0;
    for (size_t i = 0; w[i]; i++) {
        uint32_t c = (uint32_t)w[i];
        if (c == '\\' || c == '/') {
            if (o == 0 || out[o - 1] != '/') {
                if (o + 1 >= cap) return 0;
                out[o++] = '/';
            }
            continue;
        }
        char tmp[4];
        size_t n = encode_one_utf8(c, tmp);
        if (o + n + 1 >= cap) return 0;
        memcpy(out + o, tmp, n);
        o += n;
    }
    if (o == 0) {
        out[o++] = '.';
    }
    out[o] = 0;
    return 1;
}

/* ---------- Path normalization ---------- */

static int normalize_os_abs(const char *in_abs, char *out, size_t cap)
{
    /* Normalize an absolute OS path starting with '/': collapse '.', '..' and duplicate '/'. */
    char tmp[8192];
    size_t n = strlen(in_abs);
    if (n >= sizeof(tmp)) return 0;
    memcpy(tmp, in_abs, n + 1);

    size_t prev_len_stack[1024];
    size_t depth = 0;
    size_t o = 0;
    out[0] = '/'; out[1] = 0;
    o = 1;
    size_t i = 0;
    while (i < n) {
        while (i < n && tmp[i] == '/') i++;
        if (i >= n) break;
        size_t st = i;
        while (i < n && tmp[i] != '/') i++;
        size_t len = i - st;
        if (len == 1 && tmp[st] == '.') continue;
        if (len == 2 && tmp[st] == '.' && tmp[st + 1] == '.') {
            if (depth > 0) {
                o = prev_len_stack[--depth];
                out[o] = 0;
            }
            continue;
        }
        if (o + (o > 1 ? 1 : 0) + len + 1 >= cap) return 0;
        if (depth >= 1024) return 0;
        prev_len_stack[depth++] = (o == 1) ? 1 : o;
        if (o > 1) out[o++] = '/';
        memcpy(out + o, tmp + st, len);
        o += len;
        out[o] = 0;
    }
    if (depth == 0) { out[0] = '/'; out[1] = 0; }
    return 1;
}

DWORD GetFullPathNameW(const wchar_t *path, DWORD cap, wchar_t *out, wchar_t **fname_part)
{
    if (fname_part) *fname_part = NULL;
    char osp[8192], absraw[16384], norm[8192];
    if (!wpath_to_os(path, osp, sizeof(osp))) { SetLastError(ERROR_PATH_NOT_FOUND); return 0; }
    if (osp[0] == '/') {
        if (strlen(osp) >= sizeof(absraw)) { SetLastError(ERROR_PATH_NOT_FOUND); return 0; }
        strcpy(absraw, osp);
    } else {
        char cwd[4096];
        if (!getcwd(cwd, sizeof(cwd))) { set_err_from_errno(); return 0; }
        if (strlen(cwd) + strlen(osp) + 2 >= sizeof(absraw)) { SetLastError(ERROR_PATH_NOT_FOUND); return 0; }
        strcpy(absraw, cwd); strcat(absraw, "/"); strcat(absraw, osp);
    }
    if (!normalize_os_abs(absraw, norm, sizeof(norm))) { SetLastError(ERROR_PATH_NOT_FOUND); return 0; }

    /* Output wide string using '\' separators internally (matches Win32 code expectations). */
    wchar_t wide[8192];
    size_t wi = 0;
    int wn = MultiByteToWideChar(CP_UTF8, 0, norm, -1, wide, 8192);
    if (wn <= 0) { SetLastError(ERROR_PATH_NOT_FOUND); return 0; }
    for (int k = 0; k < wn - 1; k++) if (wide[k] == L'/') wide[k] = L'\\';
    wi = (size_t)(wn - 1);
    if ((DWORD)(wi + 1) > cap) { SetLastError(ERROR_PATH_NOT_FOUND); return 0; }
    memcpy(out, wide, wi * sizeof(wchar_t));
    out[wi] = 0;
    return (DWORD)wi;
}

/* ---------- File handles ---------- */

static DWORD attr_from_stat(const struct stat *st)
{
    DWORD a = 0;
    if (S_ISDIR(st->st_mode)) a |= FILE_ATTRIBUTE_DIRECTORY;
    if (S_ISLNK(st->st_mode)) a |= FILE_ATTRIBUTE_REPARSE_POINT;
    if (!(st->st_mode & S_IWUSR)) a |= 0x01; /* FILE_ATTRIBUTE_READONLY */
    if (!a) a = FILE_ATTRIBUTE_NORMAL;
    return a;
}

HANDLE CreateFileW(const wchar_t *path, DWORD access, DWORD share, void *sa, DWORD disp, DWORD flags, HANDLE tmpl)
{
    (void)share; (void)sa; (void)tmpl;
    char osp[8192];
    if (!wpath_to_os(path, osp, sizeof(osp))) { SetLastError(ERROR_PATH_NOT_FOUND); return INVALID_HANDLE_VALUE; }

    int want_read = (access & GENERIC_READ) || (access == FILE_READ_ATTRIBUTES) || (access == 0);
    int want_write = (access & GENERIC_WRITE) != 0;
    int oflags = O_RDONLY;
    if (want_write && want_read) oflags = O_RDWR;
    else if (want_write) oflags = O_RDWR; /* allow ftruncate/lseek freely like Win32 GENERIC_WRITE handle */

    switch (disp) {
        case CREATE_NEW: oflags |= O_CREAT | O_EXCL; break;
        case CREATE_ALWAYS: oflags |= O_CREAT | O_TRUNC; break;
        case OPEN_EXISTING: break;
        default: break;
    }

    struct stat st;
    if (lstat(osp, &st) == 0 && S_ISDIR(st.st_mode)) {
#ifdef O_DIRECTORY
        oflags = O_RDONLY | O_DIRECTORY;
#else
        oflags = O_RDONLY;
#endif
    }

    int fd = open(osp, oflags, 0644);
    if (fd < 0) { set_err_from_errno(); return INVALID_HANDLE_VALUE; }

    lp_handle_t *h = (lp_handle_t *)calloc(1, sizeof(lp_handle_t));
    if (!h) { close(fd); SetLastError(14u); return INVALID_HANDLE_VALUE; }
    h->magic = MAGIC_FILE;
    h->fd = fd;
    (void)flags;
    return h;
}

BOOL CloseHandle(HANDLE h)
{
    if (!h || h == INVALID_HANDLE_VALUE) return FALSE;
    lp_handle_t *p = (lp_handle_t *)h;
    if (p->magic == MAGIC_FILE) {
        if (p->fd >= 0) close(p->fd);
        p->fd = -1;
        p->magic = 0;
        free(p);
        return TRUE;
    }
    if (p->magic == MAGIC_DIR) {
        if (p->dir) closedir(p->dir);
        p->dir = NULL;
        p->magic = 0;
        free(p);
        return TRUE;
    }
    if (p->magic == MAGIC_THR) {
        /* Detached threads auto-reap OS thread resources on exit.
         * Handle memory is freed by whichever side (handle close vs thread exit)
         * drops the last reference. Never pthread_join here (double-join crash). */
        long r = __sync_sub_and_fetch(&p->t.refcnt, 1);
        if (r == 0) {
            pthread_mutex_destroy(&p->t.mu);
            pthread_cond_destroy(&p->t.cond);
            free(p);
        }
        return TRUE;
    }
    return FALSE;
}

BOOL ReadFile(HANDLE h, void *buf, DWORD to_read, DWORD *read_out, void *ov)
{
    (void)ov;
    if (read_out) *read_out = 0;
    if (!h || h == INVALID_HANDLE_VALUE || h->magic != MAGIC_FILE) { SetLastError(ERROR_ACCESS_DENIED); return FALSE; }
    if (to_read == 0) return TRUE;
    size_t got = 0;
    while (got < (size_t)to_read) {
        ssize_t r = read(h->fd, (char *)buf + got, (size_t)(to_read - got));
        if (r < 0) {
            if (errno == EINTR) continue;
            set_err_from_errno();
            if (read_out) *read_out = (DWORD)got;
            return FALSE;
        }
        if (r == 0) break;
        got += (size_t)r;
    }
    if (read_out) *read_out = (DWORD)got;
    return TRUE;
}

BOOL WriteFile(HANDLE h, const void *buf, DWORD to_write, DWORD *written_out, void *ov)
{
    (void)ov;
    if (written_out) *written_out = 0;
    if (!h || h == INVALID_HANDLE_VALUE || h->magic != MAGIC_FILE) { SetLastError(ERROR_ACCESS_DENIED); return FALSE; }
    size_t put = 0;
    while (put < (size_t)to_write) {
        ssize_t w = write(h->fd, (const char *)buf + put, (size_t)(to_write - put));
        if (w < 0) {
            if (errno == EINTR) continue;
            set_err_from_errno();
            if (written_out) *written_out = (DWORD)put;
            return FALSE;
        }
        put += (size_t)w;
    }
    if (written_out) *written_out = (DWORD)put;
    return TRUE;
}

BOOL SetFilePointerEx(HANDLE h, LARGE_INTEGER dist, LARGE_INTEGER *new_pos, DWORD method)
{
    if (!h || h == INVALID_HANDLE_VALUE || h->magic != MAGIC_FILE) { SetLastError(ERROR_ACCESS_DENIED); return FALSE; }
    int whence = SEEK_SET;
    if (method == FILE_CURRENT) whence = SEEK_CUR;
    else if (method == FILE_END) whence = SEEK_END;
    off_t r = lseek(h->fd, (off_t)dist.QuadPart, whence);
    if (r < 0) { set_err_from_errno(); return FALSE; }
    if (new_pos) new_pos->QuadPart = (int64_t)r;
    return TRUE;
}

BOOL SetEndOfFile(HANDLE h)
{
    if (!h || h == INVALID_HANDLE_VALUE || h->magic != MAGIC_FILE) { SetLastError(ERROR_ACCESS_DENIED); return FALSE; }
    off_t cur = lseek(h->fd, 0, SEEK_CUR);
    if (cur < 0) { set_err_from_errno(); return FALSE; }
    if (ftruncate(h->fd, cur) != 0) { set_err_from_errno(); return FALSE; }
    return TRUE;
}

BOOL DeleteFileW(const wchar_t *path)
{
    char osp[8192];
    if (!wpath_to_os(path, osp, sizeof(osp))) { SetLastError(ERROR_PATH_NOT_FOUND); return FALSE; }
    if (unlink(osp) != 0) { set_err_from_errno(); return FALSE; }
    return TRUE;
}

BOOL MoveFileExW(const wchar_t *src, const wchar_t *dst, DWORD flags)
{
    char s[8192], d[8192];
    if (!wpath_to_os(src, s, sizeof(s)) || !wpath_to_os(dst, d, sizeof(d))) { SetLastError(ERROR_PATH_NOT_FOUND); return FALSE; }
    if (!(flags & MOVEFILE_REPLACE_EXISTING)) {
        struct stat st;
        if (lstat(d, &st) == 0) { SetLastError(ERROR_ALREADY_EXISTS); return FALSE; }
    }
    if (rename(s, d) != 0) { set_err_from_errno(); return FALSE; }
    return TRUE;
}

BOOL CreateDirectoryW(const wchar_t *path, void *sa)
{
    (void)sa;
    char osp[8192];
    if (!wpath_to_os(path, osp, sizeof(osp))) { SetLastError(ERROR_PATH_NOT_FOUND); return FALSE; }
    if (mkdir(osp, 0755) != 0) { set_err_from_errno(); return FALSE; }
    return TRUE;
}

BOOL RemoveDirectoryW(const wchar_t *path)
{
    char osp[8192];
    if (!wpath_to_os(path, osp, sizeof(osp))) { SetLastError(ERROR_PATH_NOT_FOUND); return FALSE; }
    if (rmdir(osp) != 0) { set_err_from_errno(); return FALSE; }
    return TRUE;
}

DWORD GetFileAttributesW(const wchar_t *path)
{
    char osp[8192];
    struct stat st;
    if (!wpath_to_os(path, osp, sizeof(osp))) return INVALID_FILE_ATTRIBUTES;
    if (lstat(osp, &st) != 0) { set_err_from_errno(); return INVALID_FILE_ATTRIBUTES; }
    return attr_from_stat(&st);
}

BOOL GetFileAttributesExW(const wchar_t *path, int info_level, WIN32_FILE_ATTRIBUTE_DATA *out)
{
    (void)info_level;
    char osp[8192];
    struct stat st;
    if (!out || !wpath_to_os(path, osp, sizeof(osp))) return FALSE;
    if (lstat(osp, &st) != 0) { set_err_from_errno(); return FALSE; }
    out->dwFileAttributes = attr_from_stat(&st);
    uint64_t sz = S_ISREG(st.st_mode) ? (uint64_t)st.st_size : 0;
    out->nFileSizeLow = (DWORD)(sz & 0xFFFFFFFFu);
    out->nFileSizeHigh = (DWORD)(sz >> 32);
    return TRUE;
}

BOOL SetFileAttributesW(const wchar_t *path, DWORD attrs)
{
    (void)attrs;
    char osp[8192];
    if (!wpath_to_os(path, osp, sizeof(osp))) return FALSE;
    if (chmod(osp, 0644) != 0) { set_err_from_errno(); return FALSE; }
    return TRUE;
}

BOOL GetFileInformationByHandle(HANDLE h, BY_HANDLE_FILE_INFORMATION *out)
{
    struct stat st;
    if (!h || h == INVALID_HANDLE_VALUE || h->magic != MAGIC_FILE || !out) return FALSE;
    if (fstat(h->fd, &st) != 0) { set_err_from_errno(); return FALSE; }
    memset(out, 0, sizeof(*out));
    out->dwFileAttributes = attr_from_stat(&st);
    out->dwVolumeSerialNumber = (DWORD)st.st_dev;
    uint64_t ino = (uint64_t)st.st_ino;
    out->nFileIndexLow = (DWORD)(ino & 0xFFFFFFFFu);
    out->nFileIndexHigh = (DWORD)(ino >> 32);
    uint64_t sz = (uint64_t)st.st_size;
    out->nFileSizeLow = (DWORD)(sz & 0xFFFFFFFFu);
    out->nFileSizeHigh = (DWORD)(sz >> 32);
    return TRUE;
}

BOOL GetDiskFreeSpaceExW(const wchar_t *dir, ULARGE_INTEGER *avail, ULARGE_INTEGER *total, ULARGE_INTEGER *free_b)
{
    char osp[8192];
    struct statvfs vfs;
    if (!wpath_to_os(dir, osp, sizeof(osp))) { set_err_from_errno(); return FALSE; }
    if (statvfs(osp, &vfs) != 0) { set_err_from_errno(); return FALSE; }
    uint64_t bs = vfs.f_frsize ? vfs.f_frsize : vfs.f_bsize;
    if (avail) avail->QuadPart = (uint64_t)vfs.f_bavail * bs;
    if (free_b) free_b->QuadPart = (uint64_t)vfs.f_bfree * bs;
    if (total) total->QuadPart = (uint64_t)vfs.f_blocks * bs;
    return TRUE;
}

/* ---------- Directory enumeration ---------- */

static BOOL fill_find_data(const char *full_os_path, const char *name_u8, WIN32_FIND_DATAW *fd)
{
    struct stat st;
    if (lstat(full_os_path, &st) != 0) return FALSE;
    /* Strictly validate UTF-8 names (reject non-UTF-8 / malformed names on POSIX filesystems). */
    int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, name_u8, -1, fd->cFileName, 1024);
    if (n <= 0 || n > 1024) {
        SetLastError(ERROR_NO_UNICODE_TRANSLATION);
        return FALSE;
    }
    fd->dwFileAttributes = attr_from_stat(&st);
    uint64_t sz = S_ISREG(st.st_mode) ? (uint64_t)st.st_size : 0;
    fd->nFileSizeLow = (DWORD)(sz & 0xFFFFFFFFu);
    fd->nFileSizeHigh = (DWORD)(sz >> 32);
    return TRUE;
}

HANDLE FindFirstFileExW(const wchar_t *pattern, int info_level, WIN32_FIND_DATAW *fd, int search_op, void *filter, DWORD flags)
{
    (void)info_level; (void)search_op; (void)filter; (void)flags;
    char pat[8192];
    if (!fd || !wpath_to_os(pattern, pat, sizeof(pat))) { SetLastError(ERROR_PATH_NOT_FOUND); return INVALID_HANDLE_VALUE; }

    char *slash = strrchr(pat, '/');
    char dir_part[8192], name_pat[8192];
    if (slash) {
        size_t dlen = (size_t)(slash - pat);
        if (dlen == 0) { strcpy(dir_part, "/"); }
        else if (dlen >= sizeof(dir_part)) { SetLastError(ERROR_PATH_NOT_FOUND); return INVALID_HANDLE_VALUE; }
        else { memcpy(dir_part, pat, dlen); dir_part[dlen] = 0; }
        snprintf(name_pat, sizeof(name_pat), "%s", slash + 1);
    } else {
        strcpy(dir_part, ".");
        snprintf(name_pat, sizeof(name_pat), "%s", pat);
    }
    if (!name_pat[0]) strcpy(name_pat, "*");

    DIR *d = opendir(dir_part);
    if (!d) { set_err_from_errno(); return INVALID_HANDLE_VALUE; }

    lp_handle_t *h = (lp_handle_t *)calloc(1, sizeof(lp_handle_t));
    if (!h) { closedir(d); SetLastError(14u); return INVALID_HANDLE_VALUE; }
    h->magic = MAGIC_DIR;
    h->dir = d;
    snprintf(h->base, sizeof(h->base), "%s", dir_part);
    snprintf(h->pattern, sizeof(h->pattern), "%s", name_pat);

    while (1) {
        errno = 0;
        struct dirent *e = readdir(d);
        if (!e) {
            closedir(d); free(h);
            SetLastError(ERROR_FILE_NOT_FOUND); /* Win32 FindFirstFile returns ERROR_FILE_NOT_FOUND on initial no-match */
            return INVALID_HANDLE_VALUE;
        }
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
        if (fnmatch(h->pattern, e->d_name, 0) != 0) continue;
        char full[16384];
        if (strlen(h->base) + strlen(e->d_name) + 2 >= sizeof(full)) { closedir(d); free(h); SetLastError(ERROR_PATH_NOT_FOUND); return INVALID_HANDLE_VALUE; }
        strcpy(full, h->base); strcat(full, "/"); strcat(full, e->d_name);
        if (fill_find_data(full, e->d_name, fd)) return h;
        /* Invalid UTF-8 filename: abort enumeration with a non-FILE_NOT_FOUND error so caller rejects it */
        if (GetLastError() == ERROR_NO_UNICODE_TRANSLATION) { closedir(d); free(h); return INVALID_HANDLE_VALUE; }
    }
}

BOOL FindNextFileW(HANDLE h, WIN32_FIND_DATAW *fd)
{
    if (!h || h == INVALID_HANDLE_VALUE || !fd) return FALSE;
    lp_handle_t *p = (lp_handle_t *)h;
    if (p->magic != MAGIC_DIR || !p->dir) { SetLastError(ERROR_NO_MORE_FILES); return FALSE; }
    while (1) {
        errno = 0;
        struct dirent *e = readdir(p->dir);
        if (!e) {
            SetLastError(ERROR_NO_MORE_FILES);
            return FALSE;
        }
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
        if (fnmatch(p->pattern, e->d_name, 0) != 0) continue;
        char full[16384];
        if (strlen(p->base) + strlen(e->d_name) + 2 >= sizeof(full)) { SetLastError(ERROR_PATH_NOT_FOUND); return FALSE; }
        strcpy(full, p->base); strcat(full, "/"); strcat(full, e->d_name);
        if (fill_find_data(full, e->d_name, fd)) return TRUE;
        if (GetLastError() == ERROR_NO_UNICODE_TRANSLATION) return FALSE;
    }
}

BOOL FindClose(HANDLE h)
{
    if (!h || h == INVALID_HANDLE_VALUE) return FALSE;
    lp_handle_t *p = (lp_handle_t *)h;
    if (p->magic == MAGIC_DIR) return CloseHandle(h);
    return FALSE;
}

/* ---------- Critical sections & condition variables ---------- */

void InitializeCriticalSection(CRITICAL_SECTION *cs) { pthread_mutex_init(cs, NULL); }
void DeleteCriticalSection(CRITICAL_SECTION *cs) { pthread_mutex_destroy(cs); }
void EnterCriticalSection(CRITICAL_SECTION *cs) { pthread_mutex_lock(cs); }
void LeaveCriticalSection(CRITICAL_SECTION *cs) { pthread_mutex_unlock(cs); }

static void init_cond_with_clock(pthread_cond_t *cond)
{
    pthread_condattr_t attr;
    pthread_condattr_init(&attr);
#if defined(CLOCK_MONOTONIC) && !defined(__APPLE__)
    pthread_condattr_setclock(&attr, CLOCK_MONOTONIC);
#endif
    pthread_cond_init(cond, &attr);
    pthread_condattr_destroy(&attr);
}

static void cond_deadline_ts(struct timespec *ts, DWORD ms)
{
#if defined(CLOCK_MONOTONIC) && !defined(__APPLE__)
    clock_gettime(CLOCK_MONOTONIC, ts);
#else
    clock_gettime(CLOCK_REALTIME, ts);
#endif
    uint64_t ns = (uint64_t)ts->tv_nsec + (uint64_t)ms * 1000000ull;
    ts->tv_sec += (time_t)(ns / 1000000000ull);
    ts->tv_nsec = (long)(ns % 1000000000ull);
}

void InitializeConditionVariable(CONDITION_VARIABLE *cv)
{
    init_cond_with_clock(cv);
}
void WakeConditionVariable(CONDITION_VARIABLE *cv) { pthread_cond_signal(cv); }
void WakeAllConditionVariable(CONDITION_VARIABLE *cv) { pthread_cond_broadcast(cv); }

BOOL SleepConditionVariableCS(CONDITION_VARIABLE *cv, CRITICAL_SECTION *cs, DWORD ms)
{
    struct timespec ts;
    cond_deadline_ts(&ts, ms);
    int rc = pthread_cond_timedwait(cv, cs, &ts);
    if (rc == ETIMEDOUT) { SetLastError(ERROR_TIMEOUT); return FALSE; }
    return rc == 0 ? TRUE : FALSE;
}

/* ---------- Threads ---------- */

typedef struct {
    LPTHREAD_START_ROUTINE fn;
    void *user_arg;
    lp_handle_t *h;
} thr_run_ctx;

static void *thr_trampoline(void *vp)
{
    thr_run_ctx *ctx = (thr_run_ctx *)vp;
    LPTHREAD_START_ROUTINE fn = ctx->fn;
    void *user_arg = ctx->user_arg;
    lp_handle_t *h = ctx->h;
    free(ctx);
    DWORD rc = fn(user_arg);
    (void)rc;
    pthread_mutex_lock(&h->t.mu);
    h->t.finished = 1;
    pthread_cond_broadcast(&h->t.cond);
    pthread_mutex_unlock(&h->t.mu);
    if (__sync_sub_and_fetch(&h->t.refcnt, 1) == 0) {
        pthread_mutex_destroy(&h->t.mu);
        pthread_cond_destroy(&h->t.cond);
        free(h);
    }
    return NULL;
}

HANDLE CreateThread(void *sa, size_t stack_size, LPTHREAD_START_ROUTINE fn, void *arg, DWORD flags, DWORD *tid)
{
    (void)sa; (void)stack_size; (void)flags;
    lp_handle_t *h = (lp_handle_t *)calloc(1, sizeof(lp_handle_t));
    if (!h) return NULL;
    h->magic = MAGIC_THR;
    h->t.refcnt = 2;
    if (pthread_mutex_init(&h->t.mu, NULL) != 0) { free(h); return NULL; }
    init_cond_with_clock(&h->t.cond);

    thr_run_ctx *ctx = (thr_run_ctx *)malloc(sizeof(thr_run_ctx));
    if (!ctx) {
        pthread_mutex_destroy(&h->t.mu);
        pthread_cond_destroy(&h->t.cond);
        free(h);
        return NULL;
    }
    ctx->fn = fn; ctx->user_arg = arg; ctx->h = h;
    pthread_attr_t tattr;
    pthread_attr_init(&tattr);
    pthread_attr_setdetachstate(&tattr, PTHREAD_CREATE_DETACHED);
    int cr = pthread_create(&h->t.th, &tattr, thr_trampoline, ctx);
    pthread_attr_destroy(&tattr);
    if (cr != 0) {
        free(ctx);
        pthread_mutex_destroy(&h->t.mu);
        pthread_cond_destroy(&h->t.cond);
        free(h);
        return NULL;
    }
    if (tid) *tid = (DWORD)(uintptr_t)h->t.th;
    return h;
}

DWORD WaitForSingleObject(HANDLE h, DWORD ms)
{
    if (!h || h == INVALID_HANDLE_VALUE) return WAIT_TIMEOUT;
    lp_handle_t *p = (lp_handle_t *)h;
    if (p->magic != MAGIC_THR) return WAIT_TIMEOUT;
    pthread_mutex_lock(&p->t.mu);
    int done = p->t.finished;
    if (!done) {
        if (ms == INFINITE) {
            while (!p->t.finished) pthread_cond_wait(&p->t.cond, &p->t.mu);
            done = 1;
        } else {
            struct timespec ts;
            cond_deadline_ts(&ts, ms);
            while (!p->t.finished) {
                int rc = pthread_cond_timedwait(&p->t.cond, &p->t.mu, &ts);
                if (rc == ETIMEDOUT) break;
            }
            done = p->t.finished;
        }
    }
    pthread_mutex_unlock(&p->t.mu);
    if (done) return WAIT_OBJECT_0;
    return WAIT_TIMEOUT;
}

/* ---------- Atomic, timing & system info ---------- */

long InterlockedIncrement(volatile long *val) { return __sync_add_and_fetch(val, 1); }
int64_t InterlockedAdd64(volatile int64_t *val, int64_t add) { return __sync_add_and_fetch(val, add); }

void QueryPerformanceCounter(LARGE_INTEGER *out)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    out->QuadPart = (int64_t)ts.tv_sec * 1000000000LL + (int64_t)ts.tv_nsec;
}
void QueryPerformanceFrequency(LARGE_INTEGER *out) { out->QuadPart = 1000000000LL; }

DWORD GetActiveProcessorCount(DWORD group)
{
    (void)group;
    long n = sysconf(_SC_NPROCESSORS_ONLN);
    return n > 0 ? (DWORD)n : 1u;
}
DWORD GetCurrentProcessId(void) { return (DWORD)getpid(); }

BOOL GlobalMemoryStatusEx(MEMORYSTATUSEX *ms)
{
    if (!ms) return FALSE;
    long pages = sysconf(_SC_PHYS_PAGES);
    long psize = sysconf(_SC_PAGE_SIZE);
    ms->ullTotalPhys = (pages > 0 && psize > 0) ? (uint64_t)pages * (uint64_t)psize : ((uint64_t)2 << 30);
    return TRUE;
}

void *LocalFree(void *p) { free(p); return NULL; }

/* MSVC swprintf treats %s as wide string and %S as narrow string; standard POSIX is the reverse.
 * Rewrite the format string accordingly and forward the untouched va_list to vswprintf. */
int lp_snwprintf(wchar_t *buf, size_t n, const wchar_t *fmt, ...)
{
    if (!fmt) return -1;
    size_t cap = wcslen(fmt) * 3 + 16;
    wchar_t *nf = (wchar_t *)malloc(cap * sizeof(wchar_t));
    if (!nf) return -1;
    size_t j = 0;
    for (size_t i = 0; fmt[i]; i++) {
        if (fmt[i] == L'%') {
            if (fmt[i + 1] == L'%') { nf[j++] = L'%'; nf[j++] = L'%'; i++; continue; }
            nf[j++] = L'%';
            size_t k = i + 1;
            /* Copy flags, width, precision and length modifiers up to conversion specifier */
            while (fmt[k] && wcschr(L"-+ #0'123456789.*hljztLqI", fmt[k]) && !(fmt[k] == L'l' && fmt[k+1] == L'l')) {
                /* Stop length-modifier loop at conversion letter below */
                if (fmt[k] == L'l') { nf[j++] = fmt[k++]; if (fmt[k] == L'l') nf[j++] = fmt[k++]; break; }
                if (fmt[k] == L'h') { nf[j++] = fmt[k++]; if (fmt[k] == L'h') nf[j++] = fmt[k++]; break; }
                nf[j++] = fmt[k++];
            }
            /* Handle any remaining l/L length chars */
            while (fmt[k] == L'l' || fmt[k] == L'L') { nf[j++] = fmt[k++]; }
            wchar_t conv = fmt[k];
            if (conv == 0) break;
            if (conv == L's') {
                /* Check whether an explicit l length modifier was already appended */
                int has_l = (j >= 2 && nf[j - 1] == L'l') || (j >= 2 && nf[j - 2] == L'l' && nf[j - 1] == L'l');
                if (!has_l) nf[j++] = L'l';
                nf[j++] = L's';
            } else if (conv == L'S') {
                nf[j++] = L's';
            } else {
                nf[j++] = conv;
            }
            i = k;
            continue;
        }
        nf[j++] = fmt[i];
    }
    nf[j] = 0;
    va_list ap;
    va_start(ap, fmt);
    int rc = vswprintf(buf, n, nf, ap);
    va_end(ap);
    free(nf);
    return rc;
}

/* ---------- Random & environment ---------- */

int posix_random_bytes(uint8_t *buf, size_t n)
{
    int fd = open("/dev/urandom", O_RDONLY);
    if (fd < 0) return -1;
    size_t got = 0;
    while (got < n) {
        ssize_t r = read(fd, buf + got, n - got);
        if (r < 0) {
            if (errno == EINTR) continue;
            close(fd);
            return -1;
        }
        if (r == 0) { close(fd); return -1; }
        got += (size_t)r;
    }
    close(fd);
    return 0;
}

DWORD GetEnvironmentVariableW(const wchar_t *name, wchar_t *buf, DWORD size)
{
    char name_u8[256];
    if (!name) return 0;
    WideCharToMultiByte(CP_UTF8, 0, name, -1, name_u8, sizeof(name_u8), NULL, NULL);
    const char *val = getenv(name_u8);
    if (!val || !*val) return 0;
    int n = MultiByteToWideChar(CP_UTF8, 0, val, -1, NULL, 0); /* includes NUL */
    if (n <= 1) return 0;
    if ((DWORD)n > size) return (DWORD)(n - 1); /* Win32 returns required size when buffer too small */
    MultiByteToWideChar(CP_UTF8, 0, val, -1, buf, size);
    return (DWORD)(n - 1);
}

/* ---------- UTF-8 argv to single-allocation wide argv ---------- */

wchar_t **posix_utf8_argv_to_wide(int argc, char **argv)
{
    /* Darwin's swprintf %ls conversion depends on LC_CTYPE (fails with EILSEQ on
     * non-ASCII characters in the default C locale). Set LC_CTYPE to UTF-8 only;
     * keep LC_NUMERIC as "C" so printf decimal separators remain '.'. */
    if (MB_CUR_MAX == 1) {
        if (!setlocale(LC_CTYPE, "C.UTF-8")) {
            if (!setlocale(LC_CTYPE, "UTF-8")) {
                setlocale(LC_CTYPE, "en_US.UTF-8");
            }
        }
    }
    if (argc < 0) argc = 0;
    size_t total_bytes = (size_t)(argc + 2) * sizeof(wchar_t *);
    wchar_t **ptrs = (wchar_t **)calloc(1, total_bytes);
    (void)total_bytes;
    if (!ptrs) return NULL;
    /* Allocate string pool separately? Requirement: LocalFree(argv) frees once.
       So compute pool size and allocate ONE block. */
    free(ptrs);

    size_t pool_wchars = 1; /* NUL safety */
    int *counts = (int *)calloc((size_t)(argc > 0 ? argc : 1), sizeof(int));
    if (!counts) return NULL;
    for (int i = 0; i < argc; i++) {
        int n = MultiByteToWideChar(CP_UTF8, 0, argv[i], -1, NULL, 0); /* includes NUL */
        if (n <= 0) n = 1;
        counts[i] = n;
        pool_wchars += (size_t)n;
    }
    size_t ptr_bytes = sizeof(wchar_t *) * (size_t)(argc + 1);
    size_t str_bytes = pool_wchars * sizeof(wchar_t);
    char *base = (char *)malloc(ptr_bytes + str_bytes);
    if (!base) { free(counts); return NULL; }
    wchar_t **wargv = (wchar_t **)base;
    wchar_t *pool = (wchar_t *)(base + ptr_bytes);
    size_t off = 0;
    for (int i = 0; i < argc; i++) {
        wargv[i] = pool + off;
        MultiByteToWideChar(CP_UTF8, 0, argv[i], -1, wargv[i], counts[i]);
        /* Engine internal wide paths use '\\' separators (like Windows argv).
         * Normalize '/' -> '\\' for non-option arguments so routines such as
         * wcsrchr(wsrc, L'\\') in pack/core work identically on POSIX paths. */
        if (i >= 1 && wargv[i][0] != L'-') {
            for (wchar_t *p = wargv[i]; *p; p++) {
                if (*p == L'/') *p = L'\\';
            }
        }
        off += (size_t)counts[i];
    }
    wargv[argc] = NULL;
    free(counts);
    return wargv;
}

#endif /* !_WIN32 */
