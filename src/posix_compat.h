/* POSIX compatibility layer for the LightPress native engine (Linux / macOS).
 *
 * Maps the small Win32 surface used by zfuse-core.c and zfuse-pack.c onto POSIX
 * files, directories, pthreads and condition variables.
 *
 * This header is included ONLY when _WIN32 is not defined, so Windows builds
 * are completely unaffected and produce identical bytes.
 */
#ifndef LP_POSIX_COMPAT_H
#define LP_POSIX_COMPAT_H

#ifndef _WIN32

#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <wchar.h>
#include <wctype.h>
#include <pthread.h>
#include <dirent.h>
#include <unistd.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/time.h>
#include <sys/statvfs.h>
#include <termios.h>
#include <fnmatch.h>
#include <errno.h>
#include <time.h>
#include <limits.h>
#include <stdarg.h>
#include <math.h>

#ifdef __cplusplus
extern "C" {
#endif

#define WINAPI
#define CALLBACK

typedef uint32_t DWORD;
typedef long LONG;
typedef int32_t BOOL;
typedef uint16_t WORD;
typedef int64_t LONGLONG;
typedef uint64_t ULONGLONG;
typedef unsigned long ULONG;
typedef unsigned int UINT;
typedef unsigned char UCHAR;
typedef unsigned char BYTE;
typedef void *LPVOID;
typedef const void *LPCVOID;
typedef char CHAR;
typedef wchar_t WCHAR;
typedef DWORD *LPDWORD;

#ifndef TRUE
#define TRUE 1
#endif
#ifndef FALSE
#define FALSE 0
#endif

typedef DWORD (WINAPI *LPTHREAD_START_ROUTINE)(LPVOID);

/* Opaque handle wrapper (file fd, directory DIR*, or thread state). */
typedef struct lp_handle_t {
    uint32_t magic;
    int fd;
    DIR *dir;
    char base[8192];
    char pattern[8192];
    struct {
        pthread_t th;
        pthread_mutex_t mu;
        pthread_cond_t cond;
        int finished;
        volatile long refcnt;
    } t;
} lp_handle_t;

typedef lp_handle_t *HANDLE;
typedef HANDLE *PHANDLE;

#define INVALID_HANDLE_VALUE ((HANDLE)(intptr_t)-1)
#define INVALID_FILE_ATTRIBUTES ((DWORD)-1)

#define GENERIC_READ            0x80000000u
#define GENERIC_WRITE           0x40000000u
#define FILE_READ_ATTRIBUTES    0x0080u
#define FILE_SHARE_READ         0x00000001u
#define FILE_SHARE_WRITE        0x00000002u
#define FILE_SHARE_DELETE       0x00000004u

#define CREATE_NEW              1
#define CREATE_ALWAYS           2
#define OPEN_EXISTING           3

#define FILE_ATTRIBUTE_NORMAL   0x00000080u
#define FILE_ATTRIBUTE_DIRECTORY 0x00000010u
#define FILE_ATTRIBUTE_REPARSE_POINT 0x00000400u

#define FILE_FLAG_BACKUP_SEMANTICS 0x02000000u
#define FILE_FLAG_SEQUENTIAL_SCAN  0x08000000u

#define MOVEFILE_REPLACE_EXISTING  0x00000001u

#define FILE_BEGIN   0
#define FILE_CURRENT 1
#define FILE_END     2

#define FindExInfoBasic 1
#define FindExSearchNameMatch 0
#define FIND_FIRST_EX_LARGE_FETCH 1

#define INFINITE 0xFFFFFFFFu
#define WAIT_OBJECT_0 0x00000000u
#define WAIT_TIMEOUT  0x00000102u
#define ALL_PROCESSOR_GROUPS 0xFFFFu

#define MAX_PATH 260
#define GetFileExInfoStandard 0
#define CP_UTF8 65001u
#define MB_ERR_INVALID_CHARS 0x00000080u

/* Windows-style error codes returned by GetLastError() */
#define ERROR_FILE_NOT_FOUND     2u
#define ERROR_PATH_NOT_FOUND     3u
#define ERROR_ACCESS_DENIED      5u
#define ERROR_NO_MORE_FILES      18u
#define ERROR_FILE_EXISTS        80u
#define ERROR_ALREADY_EXISTS     183u
#define ERROR_TIMEOUT            258u

typedef struct { int64_t QuadPart; } LARGE_INTEGER;
typedef struct { uint64_t QuadPart; } ULARGE_INTEGER;

typedef pthread_mutex_t CRITICAL_SECTION;
typedef pthread_cond_t CONDITION_VARIABLE;

typedef struct {
    DWORD dwFileAttributes;
    DWORD dwVolumeSerialNumber;
    DWORD nFileSizeHigh;
    DWORD nFileSizeLow;
    DWORD nFileIndexHigh;
    DWORD nFileIndexLow;
} BY_HANDLE_FILE_INFORMATION;

typedef struct {
    DWORD dwFileAttributes;
    DWORD nFileSizeHigh;
    DWORD nFileSizeLow;
    wchar_t cFileName[1024];
} WIN32_FIND_DATAW;

typedef struct {
    DWORD dwFileAttributes;
    DWORD nFileSizeHigh;
    DWORD nFileSizeLow;
} WIN32_FILE_ATTRIBUTE_DATA;

typedef struct {
    DWORD dwLength;
    uint64_t ullTotalPhys;
} MEMORYSTATUSEX;

/* File & path APIs */
HANDLE CreateFileW(const wchar_t *path, DWORD access, DWORD share, void *sa, DWORD disp, DWORD flags, HANDLE tmpl);
BOOL CloseHandle(HANDLE h);
BOOL ReadFile(HANDLE h, void *buf, DWORD to_read, DWORD *read_out, void *ov);
BOOL WriteFile(HANDLE h, const void *buf, DWORD to_write, DWORD *written_out, void *ov);
BOOL SetFilePointerEx(HANDLE h, LARGE_INTEGER dist, LARGE_INTEGER *new_pos, DWORD method);
BOOL SetEndOfFile(HANDLE h);
BOOL DeleteFileW(const wchar_t *path);
BOOL MoveFileExW(const wchar_t *src, const wchar_t *dst, DWORD flags);
BOOL CreateDirectoryW(const wchar_t *path, void *sa);
BOOL RemoveDirectoryW(const wchar_t *path);
DWORD GetFileAttributesW(const wchar_t *path);
BOOL GetFileAttributesExW(const wchar_t *path, int info_level, WIN32_FILE_ATTRIBUTE_DATA *out);
BOOL SetFileAttributesW(const wchar_t *path, DWORD attrs);
BOOL GetFileInformationByHandle(HANDLE h, BY_HANDLE_FILE_INFORMATION *out);
DWORD GetFullPathNameW(const wchar_t *path, DWORD cap, wchar_t *out, wchar_t **fname_part);
BOOL GetDiskFreeSpaceExW(const wchar_t *dir, ULARGE_INTEGER *avail, ULARGE_INTEGER *total, ULARGE_INTEGER *free_b);

HANDLE FindFirstFileExW(const wchar_t *pattern, int info_level, WIN32_FIND_DATAW *fd, int search_op, void *filter, DWORD flags);
BOOL FindNextFileW(HANDLE h, WIN32_FIND_DATAW *fd);
BOOL FindClose(HANDLE h);

DWORD GetLastError(void);
void SetLastError(DWORD err);

/* Encoding & string helpers */
int MultiByteToWideChar(UINT cp, DWORD flags, const char *src, int cb, wchar_t *dst, int cch);
int WideCharToMultiByte(UINT cp, DWORD flags, const wchar_t *src, int cch, char *dst, int cb, const char *def, BOOL *used_def);
static inline int lp_wcsicmp(const wchar_t *a, const wchar_t *b)
{
    while (*a && *b) {
        wint_t ca = towlower((wint_t)*a);
        wint_t cb = towlower((wint_t)*b);
        if (ca != cb) return (ca < cb) ? -1 : 1;
        a++; b++;
    }
    if (*a == *b) return 0;
    return *a ? 1 : -1;
}
#define _wcsicmp lp_wcsicmp
int lp_snwprintf(wchar_t *buf, size_t n, const wchar_t *fmt, ...);
#define _snwprintf lp_snwprintf
#define ERROR_NO_UNICODE_TRANSLATION 1113u

/* Threads, sync, timing, system info */
void InitializeCriticalSection(CRITICAL_SECTION *cs);
void DeleteCriticalSection(CRITICAL_SECTION *cs);
void EnterCriticalSection(CRITICAL_SECTION *cs);
void LeaveCriticalSection(CRITICAL_SECTION *cs);
void InitializeConditionVariable(CONDITION_VARIABLE *cv);
void WakeConditionVariable(CONDITION_VARIABLE *cv);
void WakeAllConditionVariable(CONDITION_VARIABLE *cv);
BOOL SleepConditionVariableCS(CONDITION_VARIABLE *cv, CRITICAL_SECTION *cs, DWORD ms);

HANDLE CreateThread(void *sa, size_t stack_size, LPTHREAD_START_ROUTINE fn, void *arg, DWORD flags, DWORD *tid);
DWORD WaitForSingleObject(HANDLE h, DWORD ms);

long InterlockedIncrement(volatile long *val);
int64_t InterlockedAdd64(volatile int64_t *val, int64_t add);
void QueryPerformanceCounter(LARGE_INTEGER *out);
void QueryPerformanceFrequency(LARGE_INTEGER *out);
DWORD GetActiveProcessorCount(DWORD group);
DWORD GetCurrentProcessId(void);
BOOL GlobalMemoryStatusEx(MEMORYSTATUSEX *ms);
void *LocalFree(void *p);

/* Crypto / environment / console helpers (non-Windows) */
DWORD GetEnvironmentVariableW(const wchar_t *name, wchar_t *buf, DWORD size);
int posix_random_bytes(uint8_t *buf, size_t n);

/* Wide argv helper: single allocation, freed by LocalFree(argv). */
wchar_t **posix_utf8_argv_to_wide(int argc, char **argv);

#ifdef __cplusplus
}
#endif

#endif /* !_WIN32 */
#endif /* LP_POSIX_COMPAT_H */
