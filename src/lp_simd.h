/* Cross-platform SIMD and bit-scan helpers (POSIX branch only).
 * Windows builds keep using their original <emmintrin.h> / <intrin.h> includes.
 */
#ifndef LP_SIMD_H
#define LP_SIMD_H

#include <stdint.h>

#if defined(__x86_64__) || defined(__i386__) || defined(_M_X64) || defined(_M_IX86)
#include <emmintrin.h>
#elif defined(__aarch64__) || defined(_M_ARM64) || defined(__arm__)
#include "third_party/sse2neon.h"
#else
#error "Unsupported CPU architecture for SIMD helpers"
#endif

#ifndef _WIN32
static inline unsigned char _BitScanReverse(unsigned long *Index, unsigned long Mask)
{
    unsigned int m = (unsigned int)Mask;
    if (!m) return 0;
    *Index = (unsigned long)(31u - (unsigned)__builtin_clz(m));
    return 1;
}
#endif

#endif /* LP_SIMD_H */
