#ifndef ZFUSE_GPU_H
#define ZFUSE_GPU_H
#include <stdint.h>
#include <stddef.h>

/* One device per compression job. The thread that calls zg_close must first
   join all the workers.  Decoding never needs a device. */
typedef struct ZGpu ZGpu;
typedef struct {
    uint64_t links, sparse, inputs, profiles, spatial, bytes_in, bytes_back, errors;
    double device_s;
    char name[160];
} ZGpuStats;

ZGpu *zg_open(size_t block_bytes, int adapter);
void zg_close(ZGpu *g, ZGpuStats *stats);
int zg_info(void);
int zg_features(ZGpu *g,const uint8_t *src,size_t n,unsigned st[6],uint16_t *delta);

/* Links are 1-based offsets (position+1), zero for none. UINT32_MAX marks
   buckets too large for the bounded shader. Repair those in input order. */
int zg_links(ZGpu *g, const uint8_t *src, size_t n, uint32_t *links);

/* A sparse second difference frame stores exact integers, never floats.
   *failed indicates an actual device error, not a poor compression ratio. */
size_t zg_predict(ZGpu *g, const uint8_t *src, size_t n, size_t start,
                  uint8_t *dst, int *failed);
int zg_unpredict(const uint8_t *src, size_t sn, uint8_t *dst, size_t dn);
#endif
