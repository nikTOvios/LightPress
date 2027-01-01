/* CM block codec. Integer inference and updates, SSE2 baseline on x86-64.
   Context states are keyed by previously decoded bytes and the prefix of
   the current byte. No dictionary is shared between archives or blocks. */
#include "zfuse-cm.h"
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <emmintrin.h>
#else
#include "lp_simd.h"
#endif
#include <math.h>
#include "zfuse-cm-tables.inc"

#ifndef ZH
#define ZH 21
#endif
#define ZD 20
typedef struct { uint8_t tag,s[15]; } Node;
typedef struct { uint32_t lo,hi,code; size_t off,cap; const uint8_t *in; uint8_t *out; int bad; } Range;
static inline unsigned step(Range *r,int dec,unsigned bit,uint32_t p){
    uint32_t mid=r->lo+(uint32_t)(((uint64_t)(r->hi-r->lo)*p)>>15);
    if(dec) bit=r->code<=mid;
    r->hi=bit?mid:r->hi;
    r->lo=bit?r->lo:mid+1;
    while((r->lo^r->hi)<0x01000000u){
        if(r->off>=r->cap) {r->bad=1;break;}
        if(dec) r->code=(r->code<<8)|r->in[r->off++];
        else r->out[r->off++]=(uint8_t)(r->lo>>24);
        r->lo<<=8;
        r->hi=(r->hi<<8)|255;
    }
    return bit;
}
static inline unsigned gamma_bit(Range *r,int dec,unsigned bit,uint16_t *p){
    unsigned v=step(r,dec,bit,*p);
    *p=(uint16_t)(*p+(((int)(v*32768)-*p+15)>>5));
    return v;
}
static inline uint32_t run_len(Range *r,int dec,uint32_t len,uint16_t *pm){
    unsigned b=0;
    while(gamma_bit(r,dec,len>=(2u<<b)-1u,&pm[b])){
        if(++b>24){r->bad=1;return 0;}
    }
    uint32_t v=1;
    while(b--){
        v=v*2+gamma_bit(r,dec,((len+1)>>b)&1,&pm[32+b]);
    }
    return v-1;
}
static inline uint32_t get4(const uint8_t *p){uint32_t t; memcpy(&t,p,4);return t;}
static inline uint32_t hash(uint32_t v) {return (v^(v>>16))*0x9e3779b1u;}
static inline uint32_t slot(uint32_t v){return hash(v)>>(32-ZD);}
static inline Node *key(Node *rows,uint32_t h){
    Node *n=&rows[h>>(32-ZH)];
    uint8_t tag=(uint8_t)h;
    if(n->tag!=tag) {memset(n,0,sizeof(*n));n->tag=tag;}
    return n;
}
static inline int dot(__m128i x,__m128i w){
    __m128i v=_mm_madd_epi16(x,w);
    v=_mm_add_epi32(v,_mm_srli_si128(v,8));
    return _mm_cvtsi128_si32(_mm_add_epi32(v,_mm_srli_si128(v,4)));
}
static inline __m128i adjust(__m128i w,__m128i x,int e){
    __m128i g=_mm_mulhi_epi16(x,_mm_set1_epi16((short)e));
    return _mm_adds_epi16(w,_mm_srai_epi16(_mm_add_epi16(g,_mm_set1_epi16(2)),2));
}
static inline uint32_t mix32(uint32_t v){ v^=v>>15; v*=0x7feb352du; return v^(v>>16); }
static inline __attribute__((always_inline)) size_t cm(const uint8_t *src,uint8_t *out,size_t n,Range *r,int dec,int align,int enhanced){
    uint8_t *shorts=calloc(1,65792+16777216+(align?8*65792:0));
    Node *nodes=calloc(1u<<ZH,sizeof(Node));
    uint32_t *last=calloc(1u<<ZD,4);
    if(!shorts||!nodes||!last){free(nodes);free(shorts);free(last);return 0;}
    __m128i w[1024],v[1024];
    for(unsigned i=0;i<1024;i++){
        w[i]=_mm_setr_epi16(448,768,960,960,960,1216,640,1408);
        v[i]=_mm_setzero_si128();
    }
    uint16_t lens[64];
    for(int j=0;j<64;j++) lens[j]=16384;
    uint64_t history=0;
    uint32_t match=0,at=0;
    uint64_t hist2=0;
    unsigned word=0,prior=0,alpha=0;
    /* CM 9/10/11 share one mixer update. The text predictor uses the
       current word (or the last completed word between tokens). */
    const int modern=enhanced==2;
    const unsigned run_threshold=modern?64u:align?48u:enhanced?32u:12u;
    if(!dec && !align)for(unsigned j=0;j<16384;j++) {
        unsigned a=(unsigned)(src[(size_t)j*n/16384]|32);
        alpha+=(a>='a' && a<='z');
    }
    int text=dec?(r->in[1]==2 || r->in[1]==7 || r->in[1]==10):alpha>9000;
    if(!dec)r->out[1]=(uint8_t)(modern?(align?11:9+text):align?4:enhanced?6+text:1+text);
    const int prefix_model=modern && (text || n<(2u<<20));
    const uint8_t *buf=dec?out:src;
    for(uint32_t i=0;i<n;){
        if(r->bad) break;
        if(match>=run_threshold){
            uint32_t k=0;
            if(!dec){while(i+k<n && buf[i+k]==buf[at+k]) k++;}
            k=run_len(r,dec,k,lens);
            if(r->bad || k>n-i){r->bad=1;break;}
            if(dec) for(uint32_t z=0;z<k;z++) out[i+z]=out[at+z];
            for(uint32_t z=0;z<k;z++){
                last[slot((uint32_t)history)]=i;
                if(align)hist2=(hist2<<8)|(history>>56);
                history=(history<<8)|buf[i++];
            }
            match=0;
            if(i==n) break;
        }
        if(!dec && i+12<n){
            unsigned q=get4(buf+i+8);
            __builtin_prefetch(last+slot(__builtin_bswap32(q)),1);
            uint32_t hh=__builtin_bswap32(get4(buf+i+4));
            unsigned bump=(16u+(buf[i+8]>>4))*0x5d588b65u;
            uint32_t hs[4]={mix32((hh&0xffffffu)*131u+1),mix32(hh*137u+2),
                  mix32((hh*149u+(unsigned)buf[i+3]+((unsigned)buf[i+2]<<8))*157u+3),
                  mix32((hh&0xff00ffu)*173u+4)};
            if(align && i>=8){
                hs[3]=mix32((buf[i+4]+buf[i]*256u+buf[i-4]*65536u)*173u+4);
                hs[2]=mix32((buf[i]+buf[i-8]*256u+buf[i+7]*65536u)*157u+3);
            }
            __builtin_prefetch(shorts+65792+((hh&65535)<<8)+(buf[i+8]>>1),1);
            for(int j=0;j<(modern && text?3:4);j++){
                __builtin_prefetch(nodes+(hs[j]>>(32-ZH)),1);
                __builtin_prefetch(nodes+((hs[j]+bump)>>(32-ZH)),1);
            }
        }
        uint32_t h=(uint32_t)history;
        uint32_t ix=slot(h);
        if(i>=4){
            uint32_t prev=last[ix];
            if(!match && prev && get4(buf+prev-4)==get4(buf+i-4)){at=prev;match=4;}
            last[ix]=i;
        }
        unsigned pred=match?buf[at]:0;
        int strength=match==4?256:match==5?384:544;
        /* The longer the confirmed match, the stronger the prior. */
        if(enhanced)
            strength=match==4?184:match==5?304:match==6?448:match<10?640:match<16?896:match<25?1152:1472;
        if(modern && text)strength=strength*3/4;
        uint8_t *a=shorts,*b=a+256+((h&255)<<8),*c=a+65792+((h&65535)<<8);
        uint32_t h3=mix32((h&0xffffffu)*131u+1),h4=mix32(h*137u+2);
        uint32_t h6=mix32((h*149u+(uint32_t)(history>>32&65535))*157u+3);
        uint32_t hs=text?mix32(modern?(word?word:prior)*137u+19:word*137u+prior*317u+19)
                        :mix32((h&0xff00ffu)*173u+4);
        if(align){
            /* Per-position order-0 and order-1 distributions share a
               larger order-2 table. Keep the lane tables disjoint. */
            a=shorts+65792+16777216+65792*(i&7);
            b=a+256+((h&255)<<8);
            /* Sparse histories at strides 4 and 8 complement the local prefix. */
            uint32_t s4=h>>24,s8=(unsigned)(history>>56);
            uint32_t s12=(unsigned)(hist2>>24)&255,s16=(unsigned)(hist2>>56);
            hs=mix32((s4+s8*256+s12*65536)*173u+4);
            h6=mix32((s8+s16*256+(h&255)*65536)*157u+3);
        }
        unsigned byte=dec?0:src[i], prefix=1;
        for(int half=0;half<2;half++){
            uint32_t bump=half?prefix*0x5d588b65u:0u;
            Node *d=key(nodes,h3+bump),*e=key(nodes,h4+bump),*f=key(nodes,h6+bump),*g=key(nodes,hs+bump);
            unsigned idx=1;
            #pragma GCC unroll 4
            for(int j=3;j>=0;j--){
                int shift=j+4*(1-half);
                uint8_t *pd=d->s+idx-1,*pe=e->s+idx-1,*pf=f->s+idx-1,*pg=g->s+idx-1;
                int t=match && (pred>> (1+shift))==(prefix^(128u>>shift));
                int ms=t?((pred>>shift)&1?strength:-strength):0;
                uint8_t sa=a[prefix],sb=b[prefix],sc=c[prefix],sd=*pd,se=*pe,sf=*pf,sg=*pg;
                unsigned order=(sc!=0)+(sd!=0)+(se!=0)+(sf!=0);
                unsigned k=order*128+(t?64:0)+shift*8+((!sg?0:4)|((h&255)>>6));
                if(align)k=order*128+(t?64:0)+shift*8+(i&7);
                unsigned m=align?((i&7)*128+((h&255)>>2)*2+(t!=0)):(h&255)*4+((shift>=4)*2+(t!=0));
                if(prefix_model)k=order*128+(t?64:0)+shift*8+((!sg?0:4)|(prefix&3));
                if(modern)m=(h&255)*4+((h>>8)&3);
                __m128i x=_mm_setr_epi16(stretch[sa],stretch[sb],stretch[sc],stretch[sd],
                                         stretch[se],stretch[sf],stretch[sg],ms);
                int z=dot(x,_mm_adds_epi16(w[k],v[m]))>>13;
                unsigned p=prob[z< -640?0:z>640?1280:z+640];
                unsigned bit=step(r,dec,(byte>>shift)&1,p);
                int err=(int)(bit<<15)-(int)p;
                w[k]=adjust(w[k],x,err);
                v[m]=adjust(v[m],x,modern?err:err>>1);
                const uint8_t *nxt=bit?state1:state0;
                a[prefix]=nxt[sa];b[prefix]=nxt[sb];c[prefix]=nxt[sc];
                *pd=nxt[sd];*pe=nxt[se];*pf=nxt[sf];*pg=nxt[sg];
                prefix=prefix*2+bit; idx=idx*2+bit;
            }
        }
        byte=prefix&255;
        if(dec) out[i]=(uint8_t)byte;
        if(match && byte==pred){match++;at++;}
        else match=0;
        if(text){
            unsigned ch=byte|32u;
            if(ch>='a'&&ch<='z')word=word*131u+ch;
            else if(word){prior=word;word=0;}
        }
        if(align)hist2=(hist2<<8)|(history>>56);
        history=(history<<8)|byte;
        i++;
    }
    free(nodes);free(shorts);free(last);
    return r->bad?0:r->off;
}
size_t zcm_encode(const uint8_t *src,size_t n,uint8_t *dst,size_t cap){
    if(!n || cap<6 || n>(1u<<24))return 0;
    dst[0]=4;dst[1]=1;
    Range r={0,~0u,0,2,cap,NULL,dst,0};
    if(!cm(src,NULL,n,&r,0,0,0)||r.cap-r.off<4) return 0;
    for(int i=0;i<4;i++){dst[r.off++]=(uint8_t)(r.lo>>24);r.lo<<=8;}
    return r.off;
}

static size_t encode_context(const uint8_t *src,size_t n,uint8_t *dst,size_t cap,int lanes,int modern){
    if(!n || cap<6 || n>(1u<<24))return 0;
    dst[0]=4;dst[1]=1;
    Range r={0,~0u,0,2,cap,NULL,dst,0};
    size_t ok;
    if(modern)ok=lanes?cm(src,NULL,n,&r,0,1,2):cm(src,NULL,n,&r,0,0,2);
    else ok=lanes?cm(src,NULL,n,&r,0,1,1):cm(src,NULL,n,&r,0,0,1);
    if(!ok || r.cap-r.off<4)return 0;
    for(int i=0;i<4;i++){dst[r.off++]=(uint8_t)(r.lo>>24);r.lo<<=8;}
    return r.off;
}

/* Near-uniform 16 KiB tiles with few repeated 4-byte words are expensive
   to model. Keep their bytes in this frame and use a bitmap for placement.
   Complete tiles only, so an 8-byte lane always retains its phase. */
enum { CM_TILE=16384 };
static int literal_tile(const uint8_t *s){
    unsigned count[256]={0};
    for(unsigned j=0;j<CM_TILE;j++)count[s[j]]++;
    unsigned chi=0;
    for(unsigned j=0;j<256;j++){
        int d=(int)count[j]-CM_TILE/256;
        chi+=(unsigned)(d*d);
    }
    if(chi>CM_TILE*4u)return 0;
    uint16_t seen[4096]={0};
    unsigned hits=0;
    for(unsigned j=0;j+4<=CM_TILE;j+=2){
        unsigned x=get4(s+j),k=hash(x)>>20;
        unsigned p=seen[k];
        if(p && get4(s+p-1)==x && ++hits>64)return 0;
        seen[k]=(uint16_t)(j+1);
    }
    return 1;
}
static size_t mixed_cm(const uint8_t *src,size_t n,uint8_t *dst,size_t cap,int lanes,int modern){
    if(!lanes || n<CM_TILE*2 || n>(1u<<24) || cap<256)
        return encode_context(src,n,dst,cap,lanes,modern);
    size_t tiles=n/CM_TILE,hdr=2+(tiles+7)/8,raw=0;
    memset(dst+2,0,hdr-2);
    for(size_t t=0;t<tiles;t++){
        if(literal_tile(src+t*CM_TILE)){
            dst[2+t/8]|=(uint8_t)(1u<<(t%8));
            raw+=CM_TILE;
        }
    }
    if(!raw)return encode_context(src,n,dst,cap,1,modern);
    if(raw>=n || hdr+raw+6>cap)return 0;
    uint8_t *tmp=malloc(n-raw);
    if(!tmp)return encode_context(src,n,dst,cap,1,modern);
    dst[0]=4;dst[1]=8;
    size_t lo=0,hi=hdr;
    for(size_t t=0;t<tiles;t++){
        const uint8_t *s=src+t*CM_TILE;
        if((dst[2+t/8]>>(t%8))&1){memcpy(dst+hi,s,CM_TILE);hi+=CM_TILE;}
        else{memcpy(tmp+lo,s,CM_TILE);lo+=CM_TILE;}
    }
    memcpy(tmp+lo,src+tiles*CM_TILE,n%CM_TILE);
    size_t size=encode_context(tmp,n-raw,dst+hi,cap-hi,1,modern);
    free(tmp);
    return size?hi+size:0;
}
size_t zcm_enhanced(const uint8_t *src,size_t n,uint8_t *dst,size_t cap,int lanes){
    return mixed_cm(src,n,dst,cap,lanes,0);
}
size_t zcm_adaptive(const uint8_t *src,size_t n,uint8_t *dst,size_t cap,int lanes){
    return mixed_cm(src,n,dst,cap,lanes,1);
}
static int tile_decode(const uint8_t *src,size_t sn,uint8_t *out,size_t n){
    if(n<CM_TILE*2 || n>(1u<<24))return -1;
    size_t tiles=n/CM_TILE,hdr=2+(tiles+7)/8,raw=0;
    if(sn<hdr+6 || ((tiles%8) && src[hdr-1]>>(tiles%8)))return -1;
    for(size_t t=0;t<tiles;t++)
        if((src[2+t/8]>>(t%8))&1)raw+=CM_TILE;
    if(!raw || raw>=n || hdr+raw+6>sn)return -1;
    const uint8_t *inner=src+hdr+raw;
    /* Allow only the basic lane codec, never a nested tile map. */
    if(inner[0]!=4 || (inner[1]!=4 && inner[1]!=11))return -1;
    uint8_t *tmp=malloc(n-raw);
    if(!tmp)return -1;
    if(zcm_decode(inner,sn-hdr-raw,tmp,n-raw)){free(tmp);return -1;}
    size_t lo=0,hi=hdr;
    for(size_t t=0;t<tiles;t++){
        uint8_t *d=out+t*CM_TILE;
        if((src[2+t/8]>>(t%8))&1){memcpy(d,src+hi,CM_TILE);hi+=CM_TILE;}
        else{memcpy(d,tmp+lo,CM_TILE);lo+=CM_TILE;}
    }
    memcpy(out+tiles*CM_TILE,tmp+lo,n%CM_TILE);
    free(tmp);return 0;
}



/* Spatial payload. Each residual is checked against the raw samples
   before emission. Decoding needs only the pitch in the frame header. */
static inline unsigned gradient(int x){
    int a=abs(x),q=(a>0)+(a>=3)+(a>=9)+(a>=28);
    return (unsigned)(x<0?4-q:4+q);
}
static inline unsigned spatial_bit(Range *r,int dec,uint16_t *p,unsigned bit){
    unsigned v=step(r,dec,bit,*p);
    *p=(uint16_t)(*p+(((int)(v*32768)-*p+31)>>6));
    return v;
}
static inline size_t spatial_cm(Range *r,int dec,const uint16_t *in,uint16_t *out,
                                unsigned count,unsigned pitch,const uint16_t *gpu,int enhanced){
    struct { int sum,n; } bias[729]={{0,0}};
    /* Normalized least-mean-squares correction. All history, including
       the error ring, depends only on already reconstructed samples. */
    int weights[16][8]={{0}};
    int errors[8192]={0};
    uint16_t tree[1024][17],suffix[32][17][16][8];
    for(int j=0;j<1024;j++)for(int k=0;k<17;k++)tree[j][k]=16384;
    for(int j=0;j<32;j++)for(int k=0;k<17;k++)for(int l=0;l<16;l++)for(int z=0;z<8;z++)suffix[j][k][l][z]=16384;
    const uint16_t *s=dec?out:in;
    for(unsigned i=0;i<count;i++){
        if(r->bad)return 0;
        int a=i?s[i-1]:0, b=i>=pitch?s[i-pitch]:a, c=i>pitch?s[i-pitch-1]:a;
        int u=i>=pitch?s[i-pitch+1]:b;
        int lo=a<b?a:b, hi=a>b?a:b;
        int p=c>hi?lo:c<lo?hi:a+b-c;
        int residual=dec?0:(int16_t)(s[i]-p);
        if(!dec && gpu && (uint16_t)residual!=gpu[i])return 0;
        int x[8]={0},delta=0;
        unsigned norm=64;
        int l1=errors[(i-1)&8191],l2=errors[(i-pitch)&8191];
        unsigned shape=(a==b)?0:(a==c||b==c)?1:(p==a||p==b)?2:3;
        int *w=weights[shape+4*(abs(a-c)>2*abs(b-c)?1:abs(b-c)>2*abs(a-c)?2:0)];
        if(enhanced && i>=2*pitch+1){
            int v[8]={a-p,b-p,c-p,u-p,s[i-2]-p,s[i-2*pitch]-p,l1,l2};
            int sum=0;
            for(int k=0;k<8;k++){
                int d=v[k]<-512?-512:v[k]>512?512:v[k];
                x[k]=d;norm+=(unsigned)(d*d);sum+=w[k]*d;
            }
            delta=(sum+2048)>>12;
            if(!dec)residual=(int16_t)(residual-delta);
        }
        unsigned ctx=(gradient(u-b)*9u+gradient(b-c))*9u+gradient(c-a);
        int sign=ctx>364?-1:1;
        if(sign<0)ctx=728-ctx;
        int avg=bias[ctx].sum/(bias[ctx].n+1);
        unsigned strength=(unsigned)(abs(c-a)+abs(b-c)+abs(u-b));
        unsigned g=31-__builtin_clz(strength+1u);
        unsigned type=g*4+((a==b)?0:(a==c||b==c)?1:(p==a||p==b)?2:3);
        unsigned err=(unsigned)(abs(l1)+abs(l2)+abs(errors[(i-pitch-1)&8191])+abs(errors[(i-pitch+1)&8191]));
        unsigned scale=31-__builtin_clz(1+err);
        if(enhanced){
            type=shape+4*(scale>10?10:scale)+44*(g>14?14:g);
            g=31-__builtin_clz(1+strength+err);
        }
        int d=(int16_t)(sign*residual-avg);
        unsigned v=(unsigned)(2*d)^(unsigned)(d>>31);
        unsigned nb=0;
        while(nb<16 && spatial_bit(r,dec,&tree[type][nb],(v+1)>=(2u<<nb)))nb++;
        unsigned bits=1;
        for(int k=(int)nb-1;k>=0;k--)
            bits=bits*2+spatial_bit(r,dec,&suffix[g][nb][k][enhanced?(bits&7):0],((v+1)>>k)&1u);
        if(dec){
            if(bits>65536u)return 0;
            v=bits-1;
            d=(int)(v>>1)^-(int)(v&1u);
            residual=(int16_t)((d+avg)*sign);
            out[i]=(uint16_t)(p+residual+delta);
        }
        errors[i&8191]=residual;
        if(enhanced){
            const int lr=48;
            int corr=(int16_t)residual;
            if(corr>256)corr=256;
            if(corr< -256)corr=-256;
            for(int k=0;k<8;k++){
                int t=w[k]+(corr*lr*x[k])/(int)norm;
                w[k]=t<-4096?-4096:t>4096?4096:t;
            }
        }
        bias[ctx].sum+=sign*residual;
        if(++bias[ctx].n==64){bias[ctx].sum/=2;bias[ctx].n/=2;}
    }
    return r->bad?0:r->off;
}
size_t zcm_spatial(const uint8_t *src,size_t n,uint8_t *dst,size_t cap,
                   unsigned pitch,const uint16_t *gpu,int enhanced){
    if(n<16384 || n>(1u<<24) || pitch<16 || pitch>4096 || cap<16) return 0;
    unsigned tail=n&3;
    dst[0]=4;dst[1]=enhanced?5:3;dst[2]=(uint8_t)pitch;dst[3]=(uint8_t)(pitch>>8);
    memcpy(dst+4,src+n-tail,tail);
    Range r={0,~0u,0,4u+tail,cap,NULL,dst,0};
    if(!spatial_cm(&r,0,(const uint16_t*)src,NULL,(unsigned)(n-tail)/2,pitch,gpu,enhanced) || r.cap-r.off<4)return 0;
    for(int i=0;i<4;i++){dst[r.off++]=(uint8_t)(r.lo>>24);r.lo<<=8;}
    return r.off;
}
static int spatial_decode(const uint8_t *src,size_t sn,uint8_t *dst,size_t dn){
    unsigned tail=dn&3;
    if(sn<8+tail || dn<16384 || dn>(1u<<24))return -1;
    unsigned pitch=src[2]+src[3]*256u;
    if(pitch<16 || pitch>4096)return -1;
    memcpy(dst+dn-tail,src+4,tail);
    Range r={0,~0u,0,4u+tail,sn,src,NULL,0};
    for(int i=0;i<4;i++)r.code=(r.code<<8)|src[r.off++];
    return spatial_cm(&r,1,NULL,(uint16_t*)dst,(unsigned)(dn-tail)/2,pitch,NULL,src[1]==5)==sn && r.code==r.lo ? 0:-1;
}
int zcm_decode(const uint8_t *src,size_t sn,uint8_t *dst,size_t dn){
    if(sn>=2 && src[0]==4 && src[1]==8)return tile_decode(src,sn,dst,dn);
    if(sn>=2 && src[0]==4 && (src[1]==3 || src[1]==5))return spatial_decode(src,sn,dst,dn);
    if(!dn||sn<6||src[0]!=4||(src[1]<1 || src[1]>11)||dn>(1u<<24))return -1;
    Range r={0,~0u,0,2,sn,src,NULL,0};
    for(int i=0;i<4;i++)r.code=(r.code<<8)|src[r.off++];
    size_t used;
    if(src[1]==11)used=cm(NULL,dst,dn,&r,1,1,2);
    else if(src[1]>=9)used=cm(NULL,dst,dn,&r,1,0,2);
    else if(src[1]==4)used=cm(NULL,dst,dn,&r,1,1,1);
    else if(src[1]>=6)used=cm(NULL,dst,dn,&r,1,0,1);
    else used=cm(NULL,dst,dn,&r,1,0,0);
    return used==sn && r.code==r.lo?0:-1;
}


/* Periodic records. Lane modes: 0 literal CM, 1 byte difference,
   2 raw, 3..10 conditional difference with a prior field, 11 borrow.
   The tail never participates in the shuffle. */
static double cost(const unsigned counts[256],unsigned n){
    double s=0;
    for(int i=0;i<256;i++)if(counts[i])s-=counts[i]*log2((double)counts[i]/n);
    return s/n;
}
size_t zcm_record(const uint8_t *src,size_t n,uint8_t *dst,unsigned w,int enhanced){
    if(w<3 || w>128 || n<16384 || n>(1u<<24))return 0;
    size_t count=n/w,rem=n-count*w;
    uint8_t *tmp=malloc(n);
    if(!tmp)return 0;
    dst[0]=6;dst[1]=(uint8_t)w;
    memcpy(dst+2+w,src+w*count,rem);
    size_t off=2+w+rem,used=0;
    for(unsigned k=0;k<w;k++){
        unsigned a[256]={0},b[256]={0};
        uint8_t prev=0;
        for(size_t j=0;j<count;j++){
            uint8_t x=src[w*j+k];
            ++a[x];++b[(uint8_t)(x-prev)];prev=x;
        }
        double ra=cost(a,(unsigned)count),rb=cost(b,(unsigned)count);
        unsigned mode=ra>7.98 && rb>7.98?2:rb+.08<ra;
        /* A predictor keyed by an earlier field can exploit records with
           strongly dependent columns. Test bounded candidates on a prefix.
           Only a one-byte mode is stored. The decoder builds its own table. */
        if(enhanced && k && ra>0.15){
            size_t sample=count<16384?count:16384;
            double best=ra<rb?ra:rb;
            unsigned span=k<8?k:8;
            for(unsigned gap=1;gap<=span;gap++){
                unsigned hist[256]={0};
                uint8_t lut[256]={0};
                for(size_t j=0;j<sample;j++){
                    size_t p=j*w+k;
                    uint8_t key=src[p-gap],x=src[p];
                    hist[(uint8_t)(x-lut[key])]++;
                    lut[key]=x;
                }
                double h=cost(hist,(unsigned)sample);
                if(h+.12<best){best=h;mode=2+gap;}
            }
            /* Propagate the borrow from a preceding little-endian byte. */
            if(rb+.08<ra){
                unsigned hist[256]={0};
                hist[src[k]]++;
                for(size_t j=1;j<sample;j++){
                    size_t p=j*w+k;
                    unsigned borrow=src[p-1]<src[p-w-1];
                    hist[(uint8_t)(src[p]-src[p-w]-borrow)]++;
                }
                if(cost(hist,(unsigned)sample)+.02<best)mode=11;
            }
        }

        dst[2+k]=(uint8_t)mode;
        if(mode==2 && count>n-off){free(tmp);return 0;}
        uint8_t *lane=mode==2?dst+off:tmp+used;
        if(mode>=3 && mode<=10){
            uint8_t lut[256]={0};
            for(size_t j=0;j<count;j++){
                size_t p=w*j+k;
                uint8_t key=src[p-(mode-2)],x=src[p];
                lane[j]=(uint8_t)(x-lut[key]);
                lut[key]=x;
            }
        }else if(mode==11){
            lane[0]=src[k];
            for(size_t j=1;j<count;j++){
                size_t p=j*w+k;
                lane[j]=(uint8_t)(src[p]-src[p-w]-(src[p-1]<src[p-w-1]));
            }
        }else{
            prev=0;
            for(size_t j=0;j<count;j++){
                uint8_t x=src[w*j+k];
                lane[j]=(uint8_t)(mode==1?x-prev:x);prev=x;
            }
        }

        if(mode==2)off+=count;else used+=count;
    }
    size_t cl=0;
    if(used && off<n)
        cl=enhanced?mixed_cm(tmp,used,dst+off,n-off,0,enhanced==2)
                   :zcm_encode(tmp,used,dst+off,n-off);
    free(tmp);
    return cl?off+cl:0;
}
int zcm_columns(const uint8_t *src,size_t sn,uint8_t *out,size_t n){
    if(sn<8 || n<16384 || n>(1u<<24) || src[1]<3 || src[1]>128)return -1;
    size_t w=src[1],count=n/w,rem=n-count*w;
    if(sn<=2+w+rem)return -1;
    size_t start=2+w+rem,off=start,used=0;
    for(size_t k=0;k<w;k++){
        unsigned mode=src[2+k];
        if(mode>11 || (mode==11 && k==0) || (mode>=3 && mode<=10 && mode-2>k))return -1;
        if(mode==2)off+=count;else used+=count;
    }
    if(!used || off>=sn)return -1;
    uint8_t *tmp=malloc(used);
    if(!tmp)return -1;
    if(zcm_decode(src+off,sn-off,tmp,used)){free(tmp);return -1;}
    memcpy(out+count*w,src+2+w,rem);
    size_t pos=0;
    for(size_t k=0;k<w;k++){
        unsigned mode=src[2+k];
        const uint8_t *lane=mode==2?src+start:tmp+pos;
        if(mode>=3 && mode<=10){
            uint8_t lut[256]={0};
            for(size_t j=0;j<count;j++){
                size_t p=w*j+k;
                uint8_t key=out[p-(mode-2)];
                out[p]=lut[key]=(uint8_t)(lane[j]+lut[key]);
            }
        }else if(mode==11){
            out[k]=lane[0];
            for(size_t j=1;j<count;j++){
                size_t p=j*w+k;
                out[p]=(uint8_t)(lane[j]+out[p-w]+(out[p-1]<out[p-w-1]));
            }
        }else{
            uint8_t prev=0;
            for(size_t j=0;j<count;j++){
                uint8_t x=(uint8_t)(lane[j]+(mode==1?prev:0));
                out[j*w+k]=x;prev=x;
            }
        }

        if(mode==2)start+=count;else pos+=count;
    }
    free(tmp);
    return 0;
}
