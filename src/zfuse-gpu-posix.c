/* Non-Windows companion for zfuse-gpu.c.
 * DirectCompute is Windows-only. On Linux/macOS there is no GPU device
 * (zg_open returns NULL), while pure-CPU sparse-delta prediction, inverse
 * transform (needed to decode archives produced on Windows GPUs) and
 * pure-CPU feature analysis are preserved verbatim so that enhanced
 * archives remain format compatible across platforms.
 */
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "zfuse-gpu.h"

#define PATCH_MAX 4096u

struct ZGpu {
    int unused;
};

typedef struct { uint32_t at,add; } Patch;
typedef struct { uint32_t count; Patch patch[PATCH_MAX]; } Residuals;

int zg_info(void){
    printf("DirectCompute GPU acceleration is only available on Windows.\n");
    printf("This build uses the CPU enhanced pipeline.\n");
    return 0;
}

void zg_close(ZGpu *g,ZGpuStats *stats){
    if(stats) memset(stats,0,sizeof(*stats));
    (void)g;
}

ZGpu *zg_open(size_t bytes,int adapter){
    (void)bytes; (void)adapter;
    return NULL; /* no hardware device: caller runs the CPU enhanced pipeline */
}

int zg_links(ZGpu *g,const uint8_t *src,size_t n,uint32_t *links){
    (void)g; (void)src; (void)n; (void)links;
    return 0;
}

static uint32_t get32(const uint8_t *s){ uint32_t x; memcpy(&x,s,4); return x; }
static uint64_t get64(const uint8_t *s){ uint64_t x; memcpy(&x,s,8); return x; }
static void set32(uint8_t *s,uint32_t v){ memcpy(s,&v,4); }
static void set64(uint8_t *s,uint64_t v){ memcpy(s,&v,8); }
static uint32_t frame_crc(const uint8_t *s,size_t len){
    uint32_t crc=~0u;
    for(size_t i=0;i<len;i++){
        if(i==8) i=12;
        if(i>=len) break;
        crc^=s[i];
        for(int b=0;b<8;b++) crc=(crc>>1) ^ (0x82f63b78u & (0u-(crc&1u)));
    }
    return ~crc;
}
static int sample(const uint8_t *s,size_t n,size_t step,int wide){
    /* Sampling decides only whether to attempt coding. Irregularities in
       the rest of the block are represented exactly, or reject this mode. */
    size_t words=n/4;
    if(wide) words&=~(size_t)1;
    if(words<=step*2+256) return 0;
    int errors=0;
    for(unsigned k=0;k<96;k++){
        size_t i=2*step+(words-2*step-1)*k/96;
        if(wide){
            const uint8_t *p=s+4*(i&~(size_t)1);
            if(get64(p)-get64(p-8)!=get64(p-8)-get64(p-16)) errors++;
        }else{
            const uint8_t *p=s+4*i;
            if(get32(p)-get32(p-step*4)!=get32(p-step*4)-get32(p-step*8)) errors++;
        }
        if(errors>3) return 0;
    }
    return 1;
}
static int cpu_residual(Residuals *r,uint32_t i,uint32_t v){
    if(!v) return 1;
    if(r->count==PATCH_MAX) return 0;
    r->patch[r->count++]=(Patch){i,v}; return 1;
}
static int predict_cpu(const uint8_t *s,uint32_t words,uint32_t step,int wide,Residuals *r){
    r->count=0;
    if(wide){
        for(uint32_t i=4;i<words;i+=2){
            const uint8_t *p=s+i*4;
            uint64_t v=get64(p)-2*get64(p-8)+get64(p-16);
            if(v && (!cpu_residual(r,i,(uint32_t)v) || !cpu_residual(r,i+1,(uint32_t)(v>>32)))) return 0;
        }
    }else{
        for(uint32_t i=step*2;i<words;i++){
            const uint8_t *p=s+i*4;
            uint32_t v=get32(p)-2*get32(p-step*4)+get32(p-step*8);
            if(v && !cpu_residual(r,i,v)) return 0;
        }
    }
    return 1;
}
/* This validation is independent of the GPU. An incorrect prediction or a
   missed patch cannot silently create a corrupt archive. */

size_t zg_predict(ZGpu *g,const uint8_t *src,size_t n,size_t start,uint8_t *dst,int *failed){
    (void)g;
    *failed=0;
    if(n<4096 || n>(1u<<24) || start>65535 || start+2048>n) return 0;
    const uint8_t *s=src+start;
    uint32_t step=0;
    int wide=sample(s,n-start,2,1);
    if(wide) step=2;
    else for(uint32_t k=1;k<=64;k++){
        if(sample(s,n-start,k,0)){ step=k; break; }
    }
    if(!step) return 0;
    uint32_t words=(uint32_t)(n-start)/4;
    if(wide) words&=~1u;
    Residuals r;
    if(!predict_cpu(s,words,step,wide,&r)) return 0;
    size_t head=start+step*8,tail=n-start-words*4;
    size_t size=12+head+tail+8u*r.count;
    if(size>=n) return 0;
    dst[0]=3; dst[1]=wide?0:(uint8_t)step;
    dst[2]=(uint8_t)start; dst[3]=(uint8_t)(start>>8);
    set32(dst+4,r.count);
    memcpy(dst+12,src,head); memcpy(dst+12+head,src+n-tail,tail);
    memcpy(dst+12+head+tail,r.patch,8u*r.count);
    set32(dst+8,frame_crc(dst,size));
    return size;
}

int zg_unpredict(const uint8_t *src,size_t sn,uint8_t *dst,size_t dn){
    if(sn<12 || src[0]!=3 || src[1]>64 || dn<4096 || dn>(1u<<24)) return -1;
    int wide=(src[1]==0);
    uint32_t step=wide?2u:src[1],count=get32(src+4);
    size_t start=src[2]+((size_t)src[3]<<8);
    size_t head=start+step*8;
    if(count>PATCH_MAX || head>dn || start+2048>dn) return -1;
    uint32_t words=(uint32_t)(dn-start)/4;
    if(wide) words&=~1u;
    size_t tail=dn-start-words*4;
    if(12+head+tail+8u*count!=sn || get32(src+8)!=frame_crc(src,sn)) return -1;
    const uint8_t *patch=src+12+head+tail;
    uint32_t next=count?get32(patch):UINT32_MAX;
    uint32_t k=0;
    memcpy(dst,src+12,head); memcpy(dst+dn-tail,src+12+head,tail);
    uint8_t *s=dst+start;
    for(uint32_t i=step*2;i<words;i+=(wide?2:1)){
        uint8_t *p=s+i*4;
        uint64_t v=wide ? 2*get64(p-8)-get64(p-16)
                        : (uint32_t)(2*get32(p-4*step)-get32(p-8*step));
        while(next<=i+(unsigned)wide){
            if(next<i || next>=words || !get32(patch+4)) return -1;
            v+=(uint64_t)get32(patch+4)<<((next-i)*32);
            uint32_t old=next;
            patch+=8; next=++k<count?get32(patch):UINT32_MAX;
            if(next<=old) return -1;
        }
        if(wide) set64(p,v); else set32(p,(uint32_t)v);
    }
    return k==count?0:-1;
}

/* stats[0..3] count printable bytes, letters, digits and nearby 16-bit
   sample pairs. stats[4] holds the inferred row pitch, or zero. */
static unsigned scan_width(const uint16_t *p,unsigned n){
    unsigned width=0,best=~0u;
    for(unsigned w=16;w<=4096;w++){
        unsigned score=0;
        for(unsigned i=0;i<1024;i++){
            unsigned j=4096+i*((n-4096)/1024);
            unsigned d=(unsigned)abs((int)p[j]-(int)p[j-w]);
            score+=31-__builtin_clz(d+1);
        }
        if(score<best){best=score;width=w;}
    }
    return width;
}

static unsigned period_best(const unsigned *score){
    unsigned peak=0;
    for(unsigned t=1;t<128;t++)if(score[t]>score[peak])peak=t;
    unsigned base=score[0]>score[1]?score[0]:score[1];
    for(unsigned k=2;k<8;k++) if(k!=peak && score[k]>base)base=score[k];
    /* A high floor at short distances is common in padded machine code.
       Shuffle only on a distinct narrow peak over the short-lag floor. */
    return peak>=2 && score[peak]>1024 && score[peak]>base+768 && score[peak]>base*3 ? peak+1:0;
}

int zg_features(ZGpu *g,const uint8_t *src,size_t n,unsigned st[6],uint16_t *delta){
    unsigned bytes=(unsigned)n&~3u,items=bytes/4;
    if(n<16384 || n>(1u<<24))return 0;
    memset(st,0,6*sizeof(unsigned));
    (void)g; (void)delta;
    for(unsigned i=0;i<bytes;i++){
        unsigned c=src[i];
        st[0]+=c-32<95 || c==9 || c==10 || c==13;
        st[1]+=(c|32)-97<26;st[2]+=c-48<10;
    }
    const uint16_t *s=(const uint16_t*)src;
    for(unsigned j=0;j<items*2;j++)
        st[3]+=(uint16_t)(s[j]-s[j?j-1:0]+256)<512;
    if(st[3]*100u>=items*2u*95u)st[4]=scan_width(s,items*2);
    else if(st[0]<bytes/2){
        unsigned scores[128]={0};
        for(unsigned k=0;k<8192;k++){
            unsigned j=128+(unsigned)((uint64_t)k*(bytes-128u)/8192);
            for(unsigned t=0;t<128;t++)scores[t]+=src[j]==src[j-t-1];
        }
        st[5]=period_best(scores);
    }
    return 1;
}
