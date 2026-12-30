/* zfuse DirectCompute compressor. No SDK/runtime beyond Windows is needed. */
#define COBJMACROS
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <d3d11.h>
#include <dxgi1_2.h>
#include <d3dcompiler.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "zfuse-gpu.h"

#define ZFUSE_SHADER(...) #__VA_ARGS__
static const char shader_source[] =
#include "zfuse-gpu.hlsl.inc"
;
#undef ZFUSE_SHADER
#define PATCH_MAX 4096u
#define PATCH_BYTES (4u+8u*PATCH_MAX)
#define DROP(x) do { if(x) { (x)->lpVtbl->Release(x); (x)=NULL; } } while(0)
#define DX_CHECK(expr) do { HRESULT h_=(expr); if(FAILED(h_)){ \
    fprintf(stderr,"DirectCompute failed at line %d (0x%08lx)\n",__LINE__,(unsigned long)h_); goto fail; } }while(0)

struct ZGpu {
    ID3D11Device *dev;
    ID3D11DeviceContext *ctx;
    ID3D11ComputeShader *index4,*link4,*delta,*profile,*pitch,*spatial,*periods;
    ID3D11Buffer *src,*params,*heads,*chain,*result,*stage;
    ID3D11ShaderResourceView *srv;
    ID3D11UnorderedAccessView *uav[3];
    HMODULE compiler;
    CRITICAL_SECTION lock;
    UINT bytes, buckets;
    int broken;
    ZGpuStats stats;
    double freq;
};

static double clock_s(ZGpu *g) {
    LARGE_INTEGER ticks; QueryPerformanceCounter(&ticks);
    return (double)ticks.QuadPart/g->freq;
}
static void device_name(const DXGI_ADAPTER_DESC1 *d,char *name,int cap){
    if(!WideCharToMultiByte(CP_UTF8,0,d->Description,-1,name,cap,NULL,NULL)) strcpy(name,"GPU");
}
/* Enumerate physical adapters only. An explicit index is never silently
   relabeled as a successful run on WARP or another adapter. */
static IDXGIAdapter1 *choose(int idx,int list,char *name) {
    IDXGIFactory1 *f=NULL;
    IDXGIAdapter1 *best=NULL;
    SIZE_T vram=0;
    if(FAILED(CreateDXGIFactory1(&IID_IDXGIFactory1,(void**)&f))) return NULL;
    for(UINT i=0;i<64;i++){
        IDXGIAdapter1 *a=NULL;
        if(FAILED(IDXGIFactory1_EnumAdapters1(f,i,&a))) break;
        DXGI_ADAPTER_DESC1 d;
        if(FAILED(IDXGIAdapter1_GetDesc1(a,&d)) || (d.Flags & DXGI_ADAPTER_FLAG_SOFTWARE)){
            DROP(a); continue;
        }
        char devname[160]; device_name(&d,devname,sizeof(devname));
        if(list) printf("adapter %u: %s (%llu MiB dedicated)\n",i,devname,
                        (unsigned long long)(d.DedicatedVideoMemory>>20));
        if(idx==(int)i || (idx<0 && (!best || d.DedicatedVideoMemory>vram))){
            DROP(best); best=a; vram=d.DedicatedVideoMemory;
            strcpy(name,devname);
        } else DROP(a);
    }
    DROP(f); return best;
}
int zg_info(void){
    char name[160];
    IDXGIAdapter1 *a=choose(-1,1,name);
    if(!a) return 1;
    printf("selected: %s\n",name); DROP(a); return 0;
}

typedef HRESULT (WINAPI *Compiler)(LPCVOID,SIZE_T,LPCSTR,const D3D_SHADER_MACRO*,
    ID3DInclude*,LPCSTR,LPCSTR,UINT,UINT,ID3DBlob**,ID3DBlob**);
static int shader(ZGpu *g,const char *entry,ID3D11ComputeShader **out) {
    ID3DBlob *code=NULL,*log=NULL;
    Compiler compile=NULL;
    FARPROC fp=GetProcAddress(g->compiler,"D3DCompile");
    if(!fp) return 0;
    memcpy(&compile,&fp,sizeof(compile));
    HRESULT h=compile(shader_source,sizeof(shader_source)-1,"zfuse",NULL,NULL,entry,"cs_5_0",
                      D3DCOMPILE_OPTIMIZATION_LEVEL3,0,&code,&log);
    if(FAILED(h) && log) fprintf(stderr,"%s\n",(char*)ID3D10Blob_GetBufferPointer(log));
    if(SUCCEEDED(h)) h=ID3D11Device_CreateComputeShader(g->dev,
        ID3D10Blob_GetBufferPointer(code),ID3D10Blob_GetBufferSize(code),NULL,out);
    DROP(log); DROP(code);
    return SUCCEEDED(h);
}
static int buffer(ZGpu *g,UINT bytes,UINT flags,ID3D11Buffer **out,ID3D11UnorderedAccessView **uav){
    D3D11_BUFFER_DESC d={0};
    d.ByteWidth=bytes; d.BindFlags=flags;
    if(!flags) { d.Usage=D3D11_USAGE_STAGING; d.CPUAccessFlags=D3D11_CPU_ACCESS_READ; }
    else if(flags!=D3D11_BIND_CONSTANT_BUFFER) {
        d.MiscFlags=D3D11_RESOURCE_MISC_BUFFER_STRUCTURED; d.StructureByteStride=4;
    }
    DX_CHECK(ID3D11Device_CreateBuffer(g->dev,&d,NULL,out));
    if(uav) DX_CHECK(ID3D11Device_CreateUnorderedAccessView(g->dev,(ID3D11Resource*)*out,NULL,uav));
    return 1;
fail: return 0;
}
void zg_close(ZGpu *g,ZGpuStats *stats){
    if(!g) return;
    if(stats) *stats=g->stats;
    if(g->ctx) ID3D11DeviceContext_ClearState(g->ctx);
    DROP(g->index4); DROP(g->link4); DROP(g->delta);
    DROP(g->profile);DROP(g->pitch);DROP(g->spatial);DROP(g->periods);
    DROP(g->srv);
    for(int i=0;i<3;i++) DROP(g->uav[i]);
    DROP(g->src); DROP(g->params); DROP(g->heads); DROP(g->chain); DROP(g->result); DROP(g->stage);
    DROP(g->ctx); DROP(g->dev);
    if(g->compiler) FreeLibrary(g->compiler);
    DeleteCriticalSection(&g->lock); free(g);
}
ZGpu *zg_open(size_t bytes,int adapter) {
    if(bytes<(1u<<16) || bytes>(1u<<24) || (bytes&3)) return NULL;
    ZGpu *g=calloc(1,sizeof(*g));
    if(!g) return NULL;
    InitializeCriticalSection(&g->lock);
    LARGE_INTEGER freq; QueryPerformanceFrequency(&freq); g->freq=(double)freq.QuadPart;
    IDXGIAdapter1 *a=choose(adapter,0,g->stats.name);
    if(!a) goto fail;
    D3D_FEATURE_LEVEL fl=D3D_FEATURE_LEVEL_11_0;
    DX_CHECK(D3D11CreateDevice((IDXGIAdapter*)a,D3D_DRIVER_TYPE_UNKNOWN,NULL,0,&fl,1,
                               D3D11_SDK_VERSION,&g->dev,NULL,&g->ctx));
    DROP(a);
    g->compiler=LoadLibraryExW(L"d3dcompiler_47.dll",NULL,LOAD_LIBRARY_SEARCH_SYSTEM32);
    if(!g->compiler || !shader(g,"delta",&g->delta) ||
       !shader(g,"index4",&g->index4) || !shader(g,"link4",&g->link4)||!shader(g,"profile",&g->profile)||
       !shader(g,"pitch",&g->pitch)||!shader(g,"spatial",&g->spatial)||!shader(g,"periods",&g->periods)) goto fail;
    g->bytes=(UINT)bytes;
    g->buckets=1u<<17;
    while(g->buckets<bytes/2 && g->buckets<(1u<<22)) g->buckets*=2;
    if(!buffer(g,16,D3D11_BIND_CONSTANT_BUFFER,&g->params,NULL) ||
       !buffer(g,g->bytes,D3D11_BIND_SHADER_RESOURCE,&g->src,NULL) ||
       !buffer(g,g->buckets*4,D3D11_BIND_UNORDERED_ACCESS,&g->heads,&g->uav[0]) ||
       !buffer(g,g->bytes*4,D3D11_BIND_UNORDERED_ACCESS,&g->chain,&g->uav[1]) ||
       !buffer(g,g->bytes*4,D3D11_BIND_UNORDERED_ACCESS,&g->result,&g->uav[2]) ||
       !buffer(g,g->bytes*4,0,&g->stage,NULL)) goto fail;
    DX_CHECK(ID3D11Device_CreateShaderResourceView(g->dev,(ID3D11Resource*)g->src,NULL,&g->srv));
    ID3D11DeviceContext_CSSetShaderResources(g->ctx,0,1,&g->srv);
    ID3D11DeviceContext_CSSetUnorderedAccessViews(g->ctx,0,3,g->uav,NULL);
    ID3D11DeviceContext_CSSetConstantBuffers(g->ctx,0,1,&g->params);
    return g;
fail: DROP(a); zg_close(g,NULL); return NULL;
}

static void dispatch(ZGpu *g,ID3D11ComputeShader *cs,UINT groups){
    ID3D11DeviceContext_CSSetShader(g->ctx,cs,NULL,0);
    ID3D11DeviceContext_Dispatch(g->ctx,groups,1,1);
}
/* The immediate context and staging memory are shared. Hold this lock only
   through the transfer. CPU encoding of earlier frames proceeds concurrently. */
static int compute(ZGpu *g,const uint8_t *src,UINT bytes,UINT step,UINT wide,void *out) {
    if(!g || bytes<16 || bytes>g->bytes || (bytes&3u)) return 0;
    EnterCriticalSection(&g->lock);
    if(g->broken){ LeaveCriticalSection(&g->lock); return 0; }
    double begin=clock_s(g);
    UINT items=step ? bytes/4 : bytes-3;
    UINT args[4]={items,step,wide,g->buckets-1};
    UINT zero[4]={0,0,0,0};
    D3D11_BOX box={0,0,0,bytes,1,1};
    ID3D11DeviceContext_UpdateSubresource(g->ctx,(ID3D11Resource*)g->src,0,&box,src,0,0);
    ID3D11DeviceContext_UpdateSubresource(g->ctx,(ID3D11Resource*)g->params,0,NULL,args,0,0);
    if(step){
        /* Only the append counter has to be cleared. */
        box.right=4;
        ID3D11DeviceContext_UpdateSubresource(g->ctx,(ID3D11Resource*)g->result,0,&box,zero,0,0);
        dispatch(g,g->delta,(items-2*step+255)/256);
    }else{
        ID3D11DeviceContext_ClearUnorderedAccessViewUint(g->ctx,g->uav[0],zero);
        dispatch(g,g->index4,(items+511)/512);
        dispatch(g,g->link4,(items+511)/512);
    }
    box.right=step ? PATCH_BYTES : items*4;
    ID3D11DeviceContext_CopySubresourceRegion(g->ctx,(ID3D11Resource*)g->stage,0,0,0,0,
                                             (ID3D11Resource*)g->result,0,&box);
    D3D11_MAPPED_SUBRESOURCE mapped={0};
    HRESULT hr=ID3D11DeviceContext_Map(g->ctx,(ID3D11Resource*)g->stage,0,D3D11_MAP_READ,0,&mapped);
    if(FAILED(hr)) { g->stats.errors++; g->broken=1; LeaveCriticalSection(&g->lock); return 0; }
    memcpy(out,mapped.pData,box.right);
    ID3D11DeviceContext_Unmap(g->ctx,(ID3D11Resource*)g->stage,0);
    g->stats.inputs++; g->stats.bytes_in+=bytes; g->stats.bytes_back+=box.right;
    if(step) g->stats.sparse++; else g->stats.links++;
    g->stats.device_s+=clock_s(g)-begin;
    LeaveCriticalSection(&g->lock); return 1;
}
int zg_links(ZGpu *g,const uint8_t *src,size_t n,uint32_t *links) {
    if(n<16 || n>(1u<<24)) return 0;
    UINT bytes=(UINT)n&~3u;
    if(!compute(g,src,bytes,0,0,links)) return 0;
    memset(links+bytes-3,0,(n-bytes+3)*sizeof(uint32_t));
    return 1;
}

/* Mode 3: [3, stride (0 = 64-bit pair), prefix u16, count u32, CRC32C u32]
   [prefix][two seed rows][partial tail][count ordered (u32 index,u32 add)].
   CRC covers the encoded bytes except the CRC itself. The encoder additionally
   checks the actual prediction against every source word before committing. */
typedef struct { uint32_t at,add; } Patch;
typedef struct { uint32_t count; Patch patch[PATCH_MAX]; } Residuals;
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
static int cmp_patch(const void *a,const void *b){
    const Patch *x=a,*y=b;
    return (x->at>y->at)-(x->at<y->at);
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
static int check_patches(const uint8_t *s,uint32_t words,uint32_t step,int wide,const Residuals *r){
    uint32_t k=0;
    if(wide){
        for(uint32_t i=4;i<words;i+=2){
            const uint8_t *p=s+4*i;
            uint64_t v=get64(p)-2*get64(p-8)+get64(p-16);
            if(!v) continue;
            for(int b=0;b<2;b++,v>>=32) if((uint32_t)v){
                if(k>=r->count || r->patch[k].at!=i+b || r->patch[k].add!=(uint32_t)v) return 0;
                k++;
            }
        }
    }else{
        for(uint32_t i=step*2;i<words;i++){
            const uint8_t *p=s+4*i;
            uint32_t v=get32(p)-2*get32(p-4*step)+get32(p-8*step);
            if(!v) continue;
            if(k>=r->count || r->patch[k].at!=i || r->patch[k].add!=v) return 0;
            k++;
        }
    }
    return k==r->count;
}
size_t zg_predict(ZGpu *g,const uint8_t *src,size_t n,size_t start,uint8_t *dst,int *failed){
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
    if(g){
        if(!compute(g,s,words*4,step,wide,&r)){ *failed=1; return 0; }
        if(r.count>PATCH_MAX) return 0;
        if(r.count>1) qsort(r.patch,r.count,sizeof(Patch),cmp_patch);
        if(!check_patches(s,words,step,wide,&r)){ *failed=1; return 0; }
    }else if(!predict_cpu(s,words,step,wide,&r)) return 0;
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
static int read_words(ZGpu *g,void *dst,UINT bytes){
    D3D11_BOX box={0,0,0,bytes,1,1};
    ID3D11DeviceContext_CopySubresourceRegion(g->ctx,(ID3D11Resource*)g->stage,0,0,0,0,
                                             (ID3D11Resource*)g->result,0,&box);
    D3D11_MAPPED_SUBRESOURCE mapped={0};
    HRESULT hr=ID3D11DeviceContext_Map(g->ctx,(ID3D11Resource*)g->stage,0,D3D11_MAP_READ,0,&mapped);
    if(FAILED(hr))return 0;
    memcpy(dst,mapped.pData,bytes);
    ID3D11DeviceContext_Unmap(g->ctx,(ID3D11Resource*)g->stage,0);
    g->stats.bytes_back+=bytes;
    return 1;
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
    if(!g){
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
    if(bytes>g->bytes)return 0;
    EnterCriticalSection(&g->lock);
    if(g->broken){LeaveCriticalSection(&g->lock);return 0;}
    double begin=clock_s(g);
    unsigned tmp[4096],groups=(items+4095u)/4096u;
    UINT args[4]={items,0,0,0};
    D3D11_BOX box={0,0,0,bytes,1,1};
    ID3D11DeviceContext_UpdateSubresource(g->ctx,(ID3D11Resource*)g->src,0,&box,src,0,0);
    ID3D11DeviceContext_UpdateSubresource(g->ctx,(ID3D11Resource*)g->params,0,NULL,args,0,0);
    dispatch(g,g->profile,groups);
    if(!read_words(g,tmp,groups*16))goto fail;
    for(unsigned k=0;k<groups;k++){
        for(unsigned t=0;t<4;t++){
            if(tmp[4*k+t]>16384)goto fail;
            st[t]+=tmp[4*k+t];
        }
    }
    g->stats.profiles++;
    if(st[3]*100u>=items*2u*95u){
        dispatch(g,g->pitch,4096-15);
        if(!read_words(g,tmp,(4096-15)*4))goto fail;
        unsigned best=~0u;
        for(unsigned t=0;t<4096-15;t++){
            if(tmp[t]<best){best=tmp[t];st[4]=t+16;}
        }
        if(!st[4])goto fail;
        args[1]=st[4];
        ID3D11DeviceContext_UpdateSubresource(g->ctx,(ID3D11Resource*)g->params,0,NULL,args,0,0);
        dispatch(g,g->spatial,(items+255u)/256u);
        if(!read_words(g,delta,bytes))goto fail;
        g->stats.spatial++;
    }else if(st[0]<bytes/2){
        dispatch(g,g->periods,128);
        if(!read_words(g,tmp,128*4))goto fail;
        for(unsigned j=0;j<128;j++)if(tmp[j]>8192)goto fail;
        st[5]=period_best(tmp);
    }
    g->stats.inputs++; g->stats.bytes_in+=bytes;
    g->stats.device_s+=clock_s(g)-begin;
    LeaveCriticalSection(&g->lock);return 1;
fail:
    g->stats.errors++;g->broken=1;
    LeaveCriticalSection(&g->lock);return 0;
}
