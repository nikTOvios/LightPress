#ifndef ZFUSE_CM_H
#define ZFUSE_CM_H
#include <stddef.h>
#include <stdint.h>
size_t zcm_encode(const uint8_t *src,size_t n,uint8_t *dst,size_t cap);
size_t zcm_enhanced(const uint8_t *src,size_t n,uint8_t *dst,size_t cap,int lanes);
int zcm_decode(const uint8_t *src,size_t sn,uint8_t *dst,size_t dn);
size_t zcm_spatial(const uint8_t *src,size_t n,uint8_t *dst,size_t cap,unsigned pitch,const uint16_t *gpu,int enhanced);
size_t zcm_record(const uint8_t *src,size_t n,uint8_t *dst,unsigned w,int enhanced);
int zcm_columns(const uint8_t *src,size_t sn,uint8_t *out,size_t n);
#endif
