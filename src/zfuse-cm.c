/* CM block codec. Integer inference and updates, SSE2 baseline on x86-64.
   Context states are keyed by previously decoded bytes and the prefix of
   the current byte. No dictionary is shared between archives or blocks. */
#include "zfuse-cm.h"
#include <stdlib.h>
#include <string.h>
#include <emmintrin.h>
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
static inline size_t cm(const uint8_t *src,uint8_t *out,size_t n,Range *r,int dec){
    uint8_t *shorts=calloc(1,256+65536+16777216);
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
    unsigned word=0,prior=0,alpha=0;
    if(!dec)for(unsigned j=0;j<16384;j++) {
        unsigned a=(unsigned)(src[(size_t)j*n/16384]|32);
        alpha+=(a>='a' && a<='z');
    }
    int text=dec?r->in[1]==2:alpha>9000;
    if(!dec)r->out[1]=(uint8_t)(text?2:1);
    const uint8_t *buf=dec?out:src;
    for(uint32_t i=0;i<n;){
        if(r->bad) break;
        if(match>=12){
            uint32_t k=0;
            if(!dec){while(i+k<n && buf[i+k]==buf[at+k]) k++;}
            k=run_len(r,dec,k,lens);
            if(r->bad || k>n-i){r->bad=1;break;}
            if(dec) for(uint32_t z=0;z<k;z++) out[i+z]=out[at+z];
            for(uint32_t z=0;z<k;z++){
                last[slot((uint32_t)history)]=i;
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
            for(int j=0;j<4;j++){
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
        uint8_t *a=shorts,*b=a+256+((h&255)<<8),*c=a+65792+((h&65535)<<8);
        uint32_t h3=mix32((h&0xffffffu)*131u+1),h4=mix32(h*137u+2);
        uint32_t h6=mix32((h*149u+(uint32_t)(history>>32&65535))*157u+3);
        uint32_t hs=text?mix32(word*137u+prior*317u+19):mix32((h&0xff00ffu)*173u+4);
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
                int ms=t?((pred>>shift)&1?1:-1)*(match==4?256:match==5?384:544):0;
                uint8_t sa=a[prefix],sb=b[prefix],sc=c[prefix],sd=*pd,se=*pe,sf=*pf,sg=*pg;
                unsigned order=(sc!=0)+(sd!=0)+(se!=0)+(sf!=0);
                unsigned k=order*128+(t?64:0)+shift*8+((!sg?0:4)|((h&255)>>6));
                unsigned m=(h&255)*4+((shift>=4)*2+(t!=0));
                __m128i x=_mm_setr_epi16(stretch[sa],stretch[sb],stretch[sc],stretch[sd],
                                         stretch[se],stretch[sf],stretch[sg],ms);
                int z=dot(x,_mm_adds_epi16(w[k],v[m]))>>13;
                unsigned p=prob[z< -640?0:z>640?1280:z+640];
                unsigned bit=step(r,dec,(byte>>shift)&1,p);
                int err=(int)(bit<<15)-(int)p;
                w[k]=adjust(w[k],x,err);
                v[m]=adjust(v[m],x,err>>1);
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
        history=(history<<8)|byte;
        i++;
    }
    free(nodes);free(shorts);free(last);
    return r->bad?0:r->off;
}
size_t zcm_encode(const uint8_t *src,size_t n,uint8_t *dst,size_t cap){
    if(cap<6 || n>(1u<<24))return 0;
    dst[0]=4;dst[1]=1;
    Range r={0,~0u,0,2,cap,NULL,dst,0};
    if(!cm(src,NULL,n,&r,0)||r.cap-r.off<4) return 0;
    for(int i=0;i<4;i++){dst[r.off++]=(uint8_t)(r.lo>>24);r.lo<<=8;}
    return r.off;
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
                                unsigned count,unsigned pitch,const uint16_t *gpu){
    struct { int sum,n; } bias[729]={{0,0}};
    uint16_t tree[128][17],suffix[32][17][16];
    for(int j=0;j<128;j++)for(int k=0;k<17;k++)tree[j][k]=16384;
    for(int j=0;j<32;j++)for(int k=0;k<17;k++)for(int l=0;l<16;l++)suffix[j][k][l]=16384;
    const uint16_t *s=dec?out:in;
    for(unsigned i=0;i<count;i++){
        if(r->bad)return 0;
        int a=i?s[i-1]:0, b=i>=pitch?s[i-pitch]:a, c=i>pitch?s[i-pitch-1]:a;
        int u=i>=pitch?s[i-pitch+1]:b;
        int lo=a<b?a:b, hi=a>b?a:b;
        int p=c>hi?lo:c<lo?hi:a+b-c;
        int residual=dec?0:(int16_t)(s[i]-p);
        if(!dec && gpu && (uint16_t)residual!=gpu[i])return 0;
        unsigned ctx=(gradient(u-b)*9u+gradient(b-c))*9u+gradient(c-a);
        int sign=ctx>364?-1:1;
        if(sign<0)ctx=728-ctx;
        int avg=bias[ctx].sum/(bias[ctx].n+1);
        unsigned strength=(unsigned)(abs(c-a)+abs(b-c)+abs(u-b));
        unsigned g=31-__builtin_clz(strength+1u);
        unsigned type=g*4+((a==b)?0:(a==c||b==c)?1:(p==a||p==b)?2:3);
        int d=(int16_t)(sign*residual-avg);
        unsigned v=(unsigned)(2*d)^(unsigned)(d>>31);
        unsigned nb=0;
        while(nb<16 && spatial_bit(r,dec,&tree[type][nb],(v+1)>=(2u<<nb)))nb++;
        unsigned bits=1;
        for(int k=(int)nb-1;k>=0;k--)
            bits=bits*2+spatial_bit(r,dec,&suffix[g][nb][k],((v+1)>>k)&1u);
        if(dec){
            if(bits>65536u)return 0;
            v=bits-1;
            d=(int)(v>>1)^-(int)(v&1u);
            residual=(int16_t)((d+avg)*sign);
            out[i]=(uint16_t)(p+residual);
        }
        bias[ctx].sum+=sign*residual;
        if(++bias[ctx].n==64){bias[ctx].sum/=2;bias[ctx].n/=2;}
    }
    return r->bad?0:r->off;
}
size_t zcm_spatial(const uint8_t *src,size_t n,uint8_t *dst,size_t cap,
                   unsigned pitch,const uint16_t *gpu){
    if(n<16384 || n>(1u<<24) || pitch<16 || pitch>4096 || cap<16) return 0;
    unsigned tail=n&3;
    dst[0]=4;dst[1]=3;dst[2]=(uint8_t)pitch;dst[3]=(uint8_t)(pitch>>8);
    memcpy(dst+4,src+n-tail,tail);
    Range r={0,~0u,0,4u+tail,cap,NULL,dst,0};
    if(!spatial_cm(&r,0,(const uint16_t*)src,NULL,(unsigned)(n-tail)/2,pitch,gpu) || r.cap-r.off<4)return 0;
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
    return spatial_cm(&r,1,NULL,(uint16_t*)dst,(unsigned)(dn-tail)/2,pitch,NULL)==sn && r.code==r.lo ? 0:-1;
}
int zcm_decode(const uint8_t *src,size_t sn,uint8_t *dst,size_t dn){
    if(sn>=2 && src[0]==4 && src[1]==3)return spatial_decode(src,sn,dst,dn);
    if(sn<6||src[0]!=4||(src[1]!=1&&src[1]!=2)||dn>(1u<<24))return -1;
    Range r={0,~0u,0,2,sn,src,NULL,0};
    for(int i=0;i<4;i++)r.code=(r.code<<8)|src[r.off++];
    return cm(NULL,dst,dn,&r,1)==sn && r.code==r.lo?0:-1;
}


/* Periodic record stream. An independent flag per byte lane chooses
   literal storage, a first difference, or a direct context stream.
   The tail never participates in the shuffle. */
static double cost(const unsigned counts[256],unsigned n){
    double s=0;
    for(int i=0;i<256;i++)if(counts[i])s-=counts[i]*log2((double)counts[i]/n);
    return s/n;
}
size_t zcm_record(const uint8_t *src,size_t n,uint8_t *dst,unsigned w){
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
        dst[2+k]=(uint8_t)mode;
        if(mode==2 && count>n-off){free(tmp);return 0;}
        uint8_t *lane=mode==2?dst+off:tmp+used;
        prev=0;
        for(size_t j=0;j<count;j++){
            uint8_t x=src[w*j+k];
            lane[j]=(uint8_t)(mode==1?x-prev:x);prev=x;
        }
        if(mode==2)off+=count;else used+=count;
    }
    size_t cl=used&&off<n?zcm_encode(tmp,used,dst+off,n-off):0;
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
        if(mode>2)return -1;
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
        uint8_t prev=0;
        for(size_t j=0;j<count;j++){
            uint8_t x=(uint8_t)(lane[j]+(mode==1?prev:0));
            out[j*w+k]=x;prev=x;
        }
        if(mode==2)start+=count;else pos+=count;
    }
    free(tmp);
    return 0;
}
