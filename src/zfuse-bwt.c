/* zfuse-bwt.c —— 独立的 BWT 块编解码模块
 *
 * 组成：
 *   [1] SA-IS 后缀排序（Nong, Zhang, Chan 2009，线性时间 / O(n) 空间）
 *   [2] BWT 正变换 / 逆变换
 *   [3] 自带 LZMA 式自适应二进制区间编码器（11 位概率、每次移 5 位更新）
 *   [4] 上下文模型：order-1（上一个 BWT 字节）符号树 + 游程长度分桶
 *   [5] zfuse_bwt_encode / zfuse_bwt_decode
 *
 * 本文件不依赖 zfuse-core.c 的任何符号，所有状态都在栈上或每次调用内
 * malloc/free，没有全局可变状态，可被多线程并发调用。
 */
#define _CRT_SECURE_NO_WARNINGS
#include "zfuse-bwt.h"

#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <time.h>

#if defined(__GNUC__)
#  define ZBWT_PREFETCH(p) __builtin_prefetch((const void *)(p))
#else
#  define ZBWT_PREFETCH(p) ((void)0)
#endif

#define ZBWT_MAGIC     "ZBW1"
#define ZBWT_HDR       12u          /* magic(4) + 原长(4) + 主索引(4) */
#define ZBWT_MIN_BLOCK 64u          /* 小于此长度直接返回 0（调用方存原始数据） */
#define ZBWT_MAX_BLOCK 0x1000000u   /* 16 MB */

static void zbwt_put32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8) & 0xFFu);
    p[2] = (uint8_t)((v >> 16) & 0xFFu);
    p[3] = (uint8_t)((v >> 24) & 0xFFu);
}

static uint32_t zbwt_get32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

/* ================= [1] SA-IS 后缀排序 =================
 *
 * zbwt_sais(T, SA, n, K)
 *   T[0..n-1]  整数符号；T[n-1] 必须是唯一最小哨兵 0，其余符号 ∈ [1,K)。
 *   SA[0..n-1] 输出后缀数组（SA[0] == n-1，即哨兵所在位置）。
 * 返回 0 成功，-1 分配失败。
 */
#define ZBWT_S 1
#define ZBWT_L 0

static int zbwt_sais(const int32_t *T, int32_t *SA, int32_t n, int32_t K);

static int zbwt_sais(const int32_t *T, int32_t *SA, int32_t n, int32_t K)
{
    uint8_t *type   = NULL;
    int32_t *lms    = NULL;
    int32_t *sorted = NULL;
    int32_t *recs   = NULL;
    int32_t *recsa  = NULL;
    int32_t *lmsIdx = NULL;
    int32_t *bcnt   = NULL;
    int32_t *bL     = NULL;
    int32_t *bstart = NULL;
    int32_t *bend   = NULL;
    int32_t *work   = NULL;
    int32_t m = 0, name = 0, i, k;
    int32_t sum;

    if (n <= 0) return 0;
    if (n == 1) { SA[0] = 0; return 0; }
    if (n == 2) { SA[0] = (T[0] <= T[1]) ? 0 : 1; SA[1] = 1 - SA[0]; return 0; }

    type   = (uint8_t *)malloc((size_t)n);
    lms    = (int32_t *)malloc(((size_t)n / 2 + 1) * sizeof(int32_t));
    sorted = (int32_t *)malloc(((size_t)n / 2 + 1) * sizeof(int32_t));
    bcnt   = (int32_t *)calloc((size_t)K, sizeof(int32_t));
    bL     = (int32_t *)calloc((size_t)K, sizeof(int32_t));
    bstart = (int32_t *)malloc(((size_t)K + 1) * sizeof(int32_t));
    bend   = (int32_t *)malloc(((size_t)K + 1) * sizeof(int32_t));
    work   = (int32_t *)malloc(((size_t)K + 1) * sizeof(int32_t));
    if (!type || !lms || !sorted || !bcnt || !bL || !bstart || !bend || !work) goto fail;

    /* --- 类型：S 型（后缀小于其后继）/ L 型 --- */
    type[n - 1] = ZBWT_S;
    for (i = n - 2; i >= 0; --i) {
        if (T[i] < T[i + 1])      type[i] = ZBWT_S;
        else if (T[i] > T[i + 1]) type[i] = ZBWT_L;
        else                      type[i] = type[i + 1];
    }
    /* --- LMS 位置（文本序） --- */
    for (i = 1; i < n; ++i)
        if (type[i] == ZBWT_S && type[i - 1] == ZBWT_L) lms[m++] = i;
    if (m == 0) goto fail;   /* 有哨兵时不可能发生 */

    /* --- 桶边界 --- */
    for (i = 0; i < n; ++i) { bcnt[T[i]]++; if (type[i] == ZBWT_L) bL[T[i]]++; }
    sum = 0;
    for (i = 0; i < K; ++i) { bstart[i] = sum; sum += bcnt[i]; bend[i] = sum; }

    /* --- 阶段 1：初始诱导排序 ---
     * 桶内顺序：先是 L 型后缀（从前向后填），再是 S 型后缀（从后向前填）。
     * LMS 后缀先放到 S 型区的尾部作为诱导的种子，S 型诱导会把它们重写到位。 */
    for (i = 0; i < n; ++i) SA[i] = -1;
    /* 初始 LMS 放在 S 型区头部：S 型诱导从尾部回填，头部最后被覆盖，
       这样种子在被读到之前不会被提前写掉 */
    for (i = 0; i < K; ++i) work[i] = bstart[i] + bL[i];
    for (i = 0; i < m; ++i) { int32_t p = lms[i]; SA[work[T[p]]++] = p; }
    for (i = 0; i < K; ++i) work[i] = bstart[i];
    for (i = 0; i < n; ++i) {
        int32_t j = SA[i];
        if (j > 0 && type[j - 1] == ZBWT_L) SA[work[T[j - 1]]++] = j - 1;
    }
    for (i = 0; i < K; ++i) work[i] = bend[i];
    for (i = n - 1; i >= 0; --i) {
        int32_t j = SA[i];
        if (j > 0 && type[j - 1] == ZBWT_S) SA[--work[T[j - 1]]] = j - 1;
    }

    /* --- 按 SA 顺序取出 LMS：此时 LMS 子串已经排好序 --- */
    k = 0;
    for (i = 0; i < n; ++i) {
        int32_t p = SA[i];
        if (p >= 1 && type[p] == ZBWT_S && type[p - 1] == ZBWT_L) sorted[k++] = p;
    }
    if (k != m) goto fail;

    /* --- 给 LMS 子串命名 --- */
    lmsIdx = (int32_t *)malloc((size_t)n * sizeof(int32_t));
    recs   = (int32_t *)malloc((size_t)m * sizeof(int32_t));
    if (!lmsIdx || !recs) goto fail;
    for (i = 0; i < m; ++i) lmsIdx[lms[i]] = i;

    recs[lmsIdx[sorted[0]]] = 0;
    name = 0;
    for (i = 1; i < m; ++i) {
        int32_t l = sorted[i - 1], r = sorted[i];
        int32_t el = (lmsIdx[l] + 1 < m) ? lms[lmsIdx[l] + 1] : n;  /* l 之后的 LMS */
        int32_t er = (lmsIdx[r] + 1 < m) ? lms[lmsIdx[r] + 1] : n;
        /* LMS 子串 = [起点, 下一个 LMS]（含结尾的 LMS 字符） */
        int32_t llen = (el == n) ? 1 : (el - l + 1);
        int32_t rlen = (er == n) ? 1 : (er - r + 1);
        int same = (llen == rlen);
        if (same) {
            int32_t q, lim = llen;
            for (q = 0; q < lim; ++q)
                if (T[l + q] != T[r + q]) { same = 0; break; }
        }
        if (!same) ++name;
        recs[lmsIdx[r]] = name;
    }

    /* --- 名字全不相同则 sorted 即最终序；否则对缩减串递归 --- */
    if (name + 1 < m) {
        recsa = (int32_t *)malloc((size_t)m * sizeof(int32_t));
        if (!recsa) goto fail;
        if (zbwt_sais(recs, recsa, m, name + 1) != 0) goto fail;
        for (i = 0; i < m; ++i) sorted[i] = lms[recsa[i]];
    }

    /* --- 阶段 3：最终诱导排序（LMS 已按最终序放好） --- */
    for (i = 0; i < n; ++i) SA[i] = -1;
    for (i = 0; i < K; ++i) work[i] = bstart[i] + bL[i];   /* S 型区起点 */
    for (i = 0; i < m; ++i) { int32_t p = sorted[i]; SA[work[T[p]]++] = p; }
    for (i = 0; i < K; ++i) work[i] = bstart[i];
    for (i = 0; i < n; ++i) {
        int32_t j = SA[i];
        if (j > 0 && type[j - 1] == ZBWT_L) SA[work[T[j - 1]]++] = j - 1;
    }
    for (i = 0; i < K; ++i) work[i] = bend[i];
    for (i = n - 1; i >= 0; --i) {
        int32_t j = SA[i];
        if (j > 0 && type[j - 1] == ZBWT_S) SA[--work[T[j - 1]]] = j - 1;
    }

    free(type); free(lms); free(sorted); free(recs); free(recsa); free(lmsIdx);
    free(bcnt); free(bL); free(bstart); free(bend); free(work);
    return 0;

fail:
    free(type); free(lms); free(sorted); free(recs); free(recsa); free(lmsIdx);
    free(bcnt); free(bL); free(bstart); free(bend); free(work);
    return -1;
}


/* ZBW5 stores seven additional suffix rows. The last stripe contains
   any remainder. A page-aligned stride makes sampling cheap in SA-IS. */
#define ZBWT_STRIPES 8u
#define ZBWT_HDR5 (ZBWT_HDR + (ZBWT_STRIPES - 1u) * 4u)
static inline unsigned stripe_size(unsigned n){
    return (n/ZBWT_STRIPES)&~4095u;
}

/* SA-IS for ZBW3 and later. Keep the sentinel implicit at n-1. The sign of
   an entry identifies the direction that will induce its predecessor.
   Zero is both an empty slot and the suffix without a predecessor. */
static inline int sa_symbol(const uint8_t *bytes,const int32_t *text,int p){
    return bytes ? (int)bytes[p]+1 : text[p];
}

static inline void sa_induce(const uint8_t *bytes,const int32_t *text,
                             int32_t *sa,int n,int K,const int32_t *end,
                             int32_t *cursor,const int32_t *seed,int count,
                             int final,int *primary){
    memset(sa,0,(size_t)n*sizeof(*sa));
    memcpy(cursor,end,(size_t)K*sizeof(*cursor));
    /* The terminator is the last seed in input order and the first
       seed in suffix order. Never read bytes[n-1]. */
    for(int i=count-1;i>=0;i--){
        int j=seed[i];
        int c=j==n-1 ? 0 : sa_symbol(bytes,text,j);
        sa[--cursor[c]]=j;
    }
    memcpy(cursor+1,end,(size_t)(K-1)*sizeof(*cursor));
    /* Byte ranks are positive. Slot -1 absorbs masked-out writes,
       leaving every real bucket untouched. */
    cursor[0]=-1;
    for(int i=0;i<n;i++){
        if(i+40<n){
            int x=sa[i+40];
            if(x>0){
                if(bytes) ZBWT_PREFETCH(bytes+x-1);
                else ZBWT_PREFETCH(text+x-1);
            }
        }
        int j=sa[i];
        sa[i]=final ? -j : (j<0 ? -j : 0);
        if(bytes){
            int valid=j>0;
            int p=(j-1)&-valid;
            int c=(bytes[p]+1)&-valid;
            int s=(p>0) & (bytes[p-(p>0)]+1<c);
            int h=cursor[c];
            cursor[c]+=valid;
            sa[h]=s?-p:p;
        }else if(j>0){
            int p=j-1,c=sa_symbol(bytes,text,p);
            int s=p && sa_symbol(bytes,text,p-1)<c;
            sa[cursor[c]++]=s ? -p : p;
        }
    }
    memcpy(cursor,end,(size_t)K*sizeof(*cursor));
    cursor[0]=-1;
    for(int i=n-1;i>=0;i--){
        if(i>=40){
            int x=sa[i-40];
            if(primary)x=abs(x);
            if(x>0){
                if(bytes) ZBWT_PREFETCH(bytes+x-1);
                else ZBWT_PREFETCH(text+x-1);
            }
        }
        int j=sa[i];
        if(primary){
            /* During the descending pass, sa[i] and all higher slots are
               dead. Use the top quarter of SA for the augmented BWT. */
            uint8_t *column=(uint8_t*)sa+3*(size_t)n;
            /* primary[k] is the row for the suffix at k*stride.
               n includes the sentinel here. The primary row is dropped. */
            unsigned pos=(unsigned)abs(j);
            if(!(pos&4095u)){
                unsigned step=stripe_size((unsigned)n-1);
                if(!pos)primary[0]=i;
                else if(step && pos<step*ZBWT_STRIPES && pos%step==0)
                    primary[pos/step]=i;
            }
            column[i]=bytes[pos-(pos!=0)];
        }else if(final)sa[i]=abs(j);
        if(bytes){
            int valid=j>0;
            int p=(j-1)&-valid;
            int c=(bytes[p]+1)&-valid;
            int l=(p>0) & (bytes[p-(p>0)]+1>c);
            cursor[c]-=valid;
            sa[cursor[c]]=l?-p:p;
        }else if(j>0){
            int p=j-1,c=sa_symbol(bytes,text,p);
            int l=p && sa_symbol(bytes,text,p-1)>c;
            sa[--cursor[c]]=l ? -p : p;
        }
    }
    if(!final)sa[0]=1-n;
}

/* At deep SA-IS levels most ranks become unique. Scatter by the
   first rank and order only the ties, with a linear work budget.
   The reduced string ends in a unique minimum, so the comparison of
   two different suffixes always stops before reading past the end. */
static inline int suffix_less(const int32_t *t,int a,int b,int *budget){
    if(a==b)return 0;
    do{
        if(--*budget<0)return 0;
        a++;b++;
    }while(t[a]==t[b]);
    return t[a]<t[b];
}
static int order_group(const int32_t *t,int32_t *a,int n,int *budget){
    while(n>12){
        int pivot=a[n/2],l=0,r=n-1;
        do{
            while(suffix_less(t,a[l],pivot,budget))l++;
            while(suffix_less(t,pivot,a[r],budget))r--;
            if(*budget<0)return 0;
            if(l<=r){
                int tmp=a[l];a[l++]=a[r];a[r--]=tmp;
            }
        }while(l<=r);
        /* Recurse into the shorter partition only. */
        if(r+1<n-l){
            if(!order_group(t,a,r+1,budget))return 0;
            a+=l;n-=l;
        }else{
            if(!order_group(t,a+l,n-l,budget))return 0;
            n=r+1;
        }
    }
    for(int j=1;j<n;j++){
        int s=a[j],k=j;
        while(k>0 && suffix_less(t,s,a[k-1],budget)){
            a[k]=a[k-1];k--;
        }
        if(*budget<0)return 0;
        a[k]=s;
    }
    return 1;
}
static int order_sparse(const int32_t *t,int32_t *sa,int n,int K,int32_t *begin){
    for(int i=0;i<n;i++)begin[t[i]]++;
    for(int k=1;k<K;k++)begin[k]+=begin[k-1];
    for(int i=n-1;i>=0;i--)sa[--begin[t[i]]]=i;
    int budget=12*n;
    begin[K]=n;
    for(int k=1;k<K;k++){
        int lo=begin[k],count=begin[k+1]-lo;
        if(count>1 && !order_group(t,sa+lo,count,&budget))return 0;
    }
    return 1;
}

static int compact_sa(const uint8_t *bytes,const int32_t *text,
                      int32_t *sa,int n,int K,int *primary){
    if(n==1){sa[0]=0;return 0;}
    int32_t *buf=calloc((size_t)K*2,sizeof(*buf));
    if(buf && text && K>n/2 && n>=4096){
        if(order_sparse(text,sa,n,K,buf)){free(buf);return 0;}
        memset(buf,0,(size_t)K*sizeof(*buf));
    }
    int32_t *list=malloc((size_t)(n/2+1)*sizeof(*list));
    int rc=-1;
    if(!buf||!list)goto done;
    int32_t *end=buf,*cursor=buf+K;
    int m=0,after=0,is_s=1;
    end[0]=1;
    for(int i=n-2;i>=0;i--){
        int x=sa_symbol(bytes,text,i);
        int now=x<after+is_s;
        list[m]=i+1;
        m+=is_s && !now;
        end[x]++;
        after=x;
        is_s=now;
    }
    if(m<1 || m>n/2)goto done;
    for(int i=0;i<m/2;i++){
        int v=list[i];list[i]=list[m-1-i];list[m-1-i]=v;
    }
    for(int i=1;i<K;i++)end[i]+=end[i-1];
    sa_induce(bytes,text,sa,n,K,end,cursor,list,m,0,NULL);
    /* Suffixes at L-to-S transitions are at least two positions apart.
       The back of sa can hold their lengths and then their names. */
    int used=0;
    for(int i=0;i<n;i++){
        int v=sa[i];
        sa[used]=-v; used+=v<0;
    }
    if(used!=m || sa[0]!=n-1)goto done;
    int32_t *names=sa+m;
    for(int i=0;i<m-1;i++)names[list[i]>>1]=list[i+1]-list[i]+1;
    names[(n-1)>>1]=0;
    int last=n-1,prevlen=0,id=0;
    for(int i=1;i<m;i++){
        if(i+24<m){
            int q=sa[i+24];
            ZBWT_PREFETCH(names+(q>>1));
            if(bytes) ZBWT_PREFETCH(bytes+q);
            else ZBWT_PREFETCH(text+q);
        }
        int j=sa[i],len=names[j>>1];
        int distinct=len!=prevlen || j+len==n || last+len==n;
        if(!distinct)
            distinct=bytes ? memcmp(bytes+j,bytes+last,(size_t)len)!=0
                           : memcmp(text+j,text+last,(size_t)len*sizeof(*text))!=0;
        id+=distinct;
        names[j>>1]=id;
        last=j;
        prevlen=len;
    }
    if(id+1<m){
        /* list[i] >= 2*i+1, so names can be compacted left-to-right.
           The reduced string stays outside the child's m-slot output. */
        for(int i=0;i<m;i++)names[i]=names[list[i]>>1];
        if(compact_sa(NULL,names,sa,m,id+1,NULL))goto done;
        for(int i=0;i<m;i++)sa[i]=list[sa[i]];
    }
    memcpy(list,sa,(size_t)m*sizeof(*sa));
    sa_induce(bytes,text,sa,n,K,end,cursor,list,m,1,primary);
    rc=0;
done:
    free(buf);free(list);
    return rc;
}
static int byte_sa(const uint8_t *src,int32_t *sa,int n,int *primary){
    return compact_sa(src,NULL,sa,n,257,primary);
}


/* ================= [2] BWT 正/逆变换 ================= */

/* 生成 BWT 字节列。
 * 增广 SA 的行 0 是哨兵后缀行，它的字符是 src[n-1]；行 prim 是哨兵行
 * （真值为哨兵符号，字节流里跳过，解码时按 prim 插回）。
 * 输出恰好 n 字节。 */
static void zbwt_build_column(const uint8_t *src, size_t n, const int32_t *SA,
                              int32_t prim, uint8_t *out)
{
    size_t i, j = 0;
    out[j++] = src[n - 1];
    for (i = 1; i <= n; ++i) {
        int32_t q;
        if ((int32_t)i == prim) continue;
        q = SA[i];
        if (i + 16u < n) {                     /* 预取，减轻随机访存延迟 */
            int32_t q2 = SA[i + 17];
            if (q2 > 0) ZBWT_PREFETCH(&src[q2 - 1]);
        }
        out[j++] = src[q - 1];
    }
}


/* 逆 BWT。
 * B[]：去掉哨兵行之后的 BWT 字节列（n 字节）。
 * r  ：哨兵行在增广列里的行号（真值符号 = 256，字节流里没有它）。
 * 内部用 tt[i] = (LF(i) << 8) | 字节 的形式；LF(i) = C[sym] + occ[sym]，
 * 其中 C[] 是把哨兵算作最小符号的计数前缀和。 */
static int zbwt_inverse(const uint8_t *B, size_t n, size_t r, uint8_t *dst,
                        const uint32_t *rows)
{
    uint32_t cnt[257], cum[257], occ[257];
    uint32_t *tt;
    size_t i;
    uint32_t s = 0, idx;
    if (n == 0) return 0;
    tt = (uint32_t *)malloc((n + 1) * sizeof(uint32_t));
    if (!tt) return -1;
    for (i = 0; i < 257; ++i) { cnt[i] = 0; occ[i] = 0; }
    for (i = 0; i < n; ++i) cnt[B[i]]++;
    cnt[256] = 1u;                                  /* 哨兵，最小符号 */
    cum[256] = 0u;
    for (i = 0; i < 256; ++i) { cum[i] = s + 1u; s += cnt[i]; }
    /* LF 值域是 [1,n]（哨兵行占掉 0），存 lf-1 后 24 位放得下，
     * n 可以取满 2^24 字节而不会在 (lf<<8) 上溢出。 */
    for (i = 0; i <= n; ++i) {
        uint32_t sym = (i == r) ? 256u : (i < r ? (uint32_t)B[i] : (uint32_t)B[i - 1]);
        uint32_t lf = cum[sym] + occ[sym]++;
        tt[i] = (sym == 256u) ? 0u : (((lf - 1u) << 8) | sym);
    }
    if(rows){
        /* Issue independent LF loads from eight non-overlapping spans.
           Every walk must finish at the start row of its own span. */
        uint32_t q[ZBWT_STRIPES];
        size_t step=stripe_size((unsigned)n);
        for(unsigned k=0;k<ZBWT_STRIPES-1;k++)q[k]=rows[k+1];
        uint32_t last=0;
        for(i=n;i>step*ZBWT_STRIPES;--i){
            uint32_t v=tt[last];
            dst[i-1]=(uint8_t)v;
            last=(v>>8)+1;
        }
        q[ZBWT_STRIPES-1]=last;
        for(i=step;i>0;--i){
#if defined(__GNUC__) && !defined(__clang__)
#pragma GCC unroll 8
#endif
            for(unsigned k=0;k<ZBWT_STRIPES;k++){
                uint32_t v=tt[q[k]];
                dst[k*step+i-1]=(uint8_t)v;
                q[k]=(v>>8)+1;
            }
        }
        free(tt);
        for(unsigned k=0;k<ZBWT_STRIPES;k++)if(q[k]!=rows[k])return -1;
        return 0;
    }
    idx = 0;                                       /* LF(哨兵行) 恒为 0 */
    for (i = n; i > 0; --i) {
        dst[i - 1] = (uint8_t)(tt[idx] & 0xFFu);
        idx = (tt[idx] >> 8) + 1u;
    }
    free(tt);
    return idx==r ? 0 : -1;
}

/* ================= [3] 自适应二进制区间编码器（LZMA 式） ================= */
#define ZBWT_RCBITS  11
#define ZBWT_RCTOTAL (1u << ZBWT_RCBITS)
#define ZBWT_RCINIT  (1u << (ZBWT_RCBITS - 1))
#define ZBWT_RCMOVE  5

typedef struct {
    uint64_t low;
    uint32_t range;
    uint8_t  cache;
    uint64_t cacheSize;
    uint8_t *out;
    size_t   op, cap;
    int      err;
} ZBWT_RCE;

typedef struct {
    uint32_t range, code;
    const uint8_t *in;
    size_t ip, sn;
    int err;
} ZBWT_RCD;

static void zbwt_rce_init(ZBWT_RCE *c, uint8_t *out, size_t cap)
{
    c->low = 0; c->range = 0xFFFFFFFFu; c->cache = 0; c->cacheSize = 1;
    c->out = out; c->op = 0; c->cap = cap; c->err = 0;
}

#if defined(__GNUC__)
#define BWT_INLINE static inline __attribute__((always_inline))
#else
#define BWT_INLINE static inline
#endif
BWT_INLINE void zbwt_rce_shift(ZBWT_RCE *c)
{
    if ((uint32_t)c->low < 0xFF000000u || (uint32_t)(c->low >> 32) != 0) {
        uint8_t carry = (uint8_t)(c->low >> 32);
        uint8_t t = c->cache;
        do {
            if (c->op < c->cap) c->out[c->op++] = (uint8_t)(t + carry);
            else c->err = 1;
            t = 0xFF;
        } while (--c->cacheSize != 0);
        c->cache = (uint8_t)((uint32_t)c->low >> 24);
    }
    c->cacheSize++;
    c->low = (uint64_t)(((uint32_t)c->low) << 8);
}

BWT_INLINE void zbwt_rce_bit(ZBWT_RCE *c, uint16_t *pr, uint32_t bit)
{
    uint32_t bound = (c->range >> ZBWT_RCBITS) * (uint32_t)*pr;
    if (!bit) {
        c->range = bound;
        *pr = (uint16_t)(*pr + ((ZBWT_RCTOTAL - *pr) >> ZBWT_RCMOVE));
    } else {
        c->low += bound;
        c->range -= bound;
        *pr = (uint16_t)(*pr - (*pr >> ZBWT_RCMOVE));
    }
    while (c->range < (1u << 24)) {
        if (!c->range) { c->err = 1; return; }
        c->range <<= 8;
        zbwt_rce_shift(c);
    }
}

static void zbwt_rce_flush(ZBWT_RCE *c)
{
    int i;
    for (i = 0; i < 5; ++i) zbwt_rce_shift(c);
}

/* 位树：高字节在前（MSB first），nb 位 */
BWT_INLINE void zbwt_tree_enc(ZBWT_RCE *c, uint16_t *pr, uint32_t v, int nb)
{
    uint32_t m = 1;
    int i;
    for (i = nb - 1; i >= 0; --i) {
        uint32_t b = (v >> i) & 1u;
        zbwt_rce_bit(c, &pr[m], b);
        m = (m << 1) | b;
    }
}

static void zbwt_rcd_init(ZBWT_RCD *d, const uint8_t *in, size_t sn)
{
    int i;
    d->range = 0xFFFFFFFFu; d->code = 0; d->in = in; d->ip = 0; d->sn = sn; d->err = 0;
    for (i = 0; i < 5; ++i) {
        if (d->ip < sn) d->code = (d->code << 8) | (uint32_t)in[d->ip++];
        else { d->code <<= 8; d->err = 1; }    /* 输入不足 5 字节：不再用 0 冒充码流 */
    }
}

BWT_INLINE uint32_t zbwt_rcd_bit(ZBWT_RCD *d, uint16_t *pr)
{
    uint32_t bound = (d->range >> ZBWT_RCBITS) * (uint32_t)*pr;
    uint32_t bit;
    if (d->code < bound) {
        d->range = bound;
        *pr = (uint16_t)(*pr + ((ZBWT_RCTOTAL - *pr) >> ZBWT_RCMOVE));
        bit = 0;
    } else {
        d->code -= bound;
        d->range -= bound;
        *pr = (uint16_t)(*pr - (*pr >> ZBWT_RCMOVE));
        bit = 1;
    }
    while (d->range < (1u << 24)) {
        d->range <<= 8;
        if (d->ip < d->sn) d->code = (d->code << 8) | (uint32_t)d->in[d->ip++];
        else { d->code <<= 8; d->err = 1; }    /* 码流耗尽：置错误，由解码端拒绝 */
    }
    return bit;
}

static uint32_t zbwt_tree_dec(ZBWT_RCD *d, uint16_t *pr, int nb)
{
    uint32_t m = 1;
    int i;
    for (i = 0; i < nb; ++i) m = (m << 1) | zbwt_rcd_bit(d, &pr[m]);
    return m - (1u << nb);
}

/* ================= [4] 上下文模型 =================
 *
 * sym[ctx][*]：符号的 order-1 上下文二叉树。ctx = 上一个 BWT 字节
 *              （0..255），ctx = 256 表示"没有上文"（块首）。
 * isOne[ctx]：游程长度是否为 1，上下文 = 上一个游程的长度桶。
 * bucket[ctx][*]：游程长度桶号（1..9）的选择树，上下文同上。
 * bits[b][*]：桶内负载位，每个位位置一个独立自适应概率。
 */
#define ZBWT_SYMCTX 257
#define ZBWT_LBCTX  4      /* 长度桶上下文数：上一个桶 0/1/2/>=3 */
#define ZBWT_NLENB  10     /* 桶号空间：0=长度1，1..8=按位宽，9=转义(>256) */

/* ZBW3. Estimate log rank and log run length separately. The first
   context tracks the current neighbourhood; a second tracks each symbol's
   own return interval and the third is a shorter sliding history. */
typedef struct {
    uint16_t base[2][512][25], near[2][128][25], sym[2][256][8][10];
    uint16_t bits[2][16][25][24], global[2][25][24];
    uint16_t hist[2][256];
    uint16_t curve[2][12][65], backs[2][256][8];
    uint16_t group[2][16][25];
    uint32_t trend[2], rankmean, runmean, last;
} RunMix;
typedef struct {
    /* 游程长度：桶号选择 + 桶内负载位，上下文 = 上一个游程的长度桶 */
    uint16_t isOne[ZBWT_LBCTX];
    uint16_t bucket[ZBWT_LBCTX][16];
    uint16_t bits[ZBWT_NLENB][24];
    /* 符号：move-to-front 秩，自适应二叉树，上下文 = 上一个 BWT 字节（order-1） */
    uint16_t mtSym[ZBWT_SYMCTX][256];
    /* move-to-front 状态（数组 + 逆表，移动代价 O(秩)） */
    /* ZBW2: code the rank before the run. A rank close to the front and
       the recent run lengths help predict whether this run is long. */
    uint16_t rlen[128][25], rtail[25][24];
    uint8_t  mt[256];
    uint8_t  mpos[256];
    uint32_t cost,repeat,prev_rank;
    RunMix rm;
    uint32_t nSym;              /* 统计用 */
} ZBWT_MODEL;

static void zbwt_model_init(ZBWT_MODEL *m)
{
    /* 概率数组单独初始化；末尾的 32 位统计计数器 nSym 不能被按 16 位填成 0x04000400 */
    uint16_t *q = (uint16_t *)m;
    size_t n = (size_t)((uint8_t *)&m->mt[0] - (uint8_t *)m) / sizeof(uint16_t);
    size_t i;
    for (i = 0; i < n; ++i) q[i] = (uint16_t)ZBWT_RCINIT;
    for (i = 0; i < 256; ++i) { m->mt[i] = (uint8_t)i; m->mpos[i] = (uint8_t)i; }
    m->cost=m->repeat=m->prev_rank=0;
    m->nSym = 0;
}

/* 把符号 s 移到 MTF 表头。秩太大时不动（惰性 MTF），
 * 这样随机数据不会因为平均秩 ~128 而拖慢编码；两侧规则一致，状态仍然同步。 */
#define ZBWT_MTF_MAXRANK 255
BWT_INLINE void zbwt_mtf_move(ZBWT_MODEL *m, uint32_t s)
{
    uint32_t p = m->mpos[s], i;
    if (p == 0) return;
    if (p > ZBWT_MTF_MAXRANK) return;
    for (i = p; i > 0; --i) {
        m->mt[i] = m->mt[i - 1];
        m->mpos[m->mt[i]] = (uint8_t)i;
    }
    m->mt[0] = (uint8_t)s;
    m->mpos[s] = 0;
}



/* 游程长度桶：0 = 长度 1；b>=1 时 b = ceil(log2(len))（len-1 的位宽）；
 * 9 = 转义桶（len > 256，负载 24 位）。 */
static int zbwt_len_bucket(uint32_t len)
{
    uint32_t v;
    int b = 0;
    if (len <= 1u) return 0;
    if (len > 256u) return 9;
    v = len - 1u;
    while (v) { b++; v >>= 1; }
    return b;
}

/* 编码一个游程 (sym, len)。
 * prevSym = 上一个 BWT 字节（256 = 无上文），既作符号的 order-1 上下文，
 *           也用来决定后续游程的上下文。
 * 长度用桶模型（桶号 + 桶内负载位），上下文 = 上一个游程的长度桶。
 * 符号先做 move-to-front 变换得到秩，再用 order-1（上一个 BWT 字节）
 * 上下文下的自适应二叉树编码。 */
static void zbwt_emit_run(ZBWT_RCE *c, ZBWT_MODEL *m, uint32_t sym, uint32_t len,
                          uint32_t *prevSym, int *prevB)
{
    int ctx = (*prevB < ZBWT_LBCTX) ? *prevB : (ZBWT_LBCTX - 1);
    if (len == 1u) {
        zbwt_rce_bit(c, &m->isOne[ctx], 0);
        *prevB = 0;
    } else {
        int b = zbwt_len_bucket(len);
        uint32_t v;
        int i;
        zbwt_rce_bit(c, &m->isOne[ctx], 1);
        zbwt_tree_enc(c, m->bucket[ctx], (uint32_t)(b - 1), 4);
        if (b <= 8) {
            v = (len - 1u) - (1u << (b - 1));
            for (i = b - 1; i >= 0; --i) zbwt_rce_bit(c, &m->bits[b][i], (v >> i) & 1u);
        } else {
            v = len - 257u;
            for (i = 23; i >= 0; --i) zbwt_rce_bit(c, &m->bits[9][i], (v >> i) & 1u);
        }
        *prevB = (b < ZBWT_LBCTX) ? b : (ZBWT_LBCTX - 1);
    }
    {
        /* 符号先做 move-to-front 变换得到秩 r，再用 order-1 上下文
         * （上一个 BWT 字节）下的自适应二叉树编码。
         * 秩把"字母表收窄"这类结构变成小数值，实测比直接编字节省约 4%。 */
        uint32_t r = m->mpos[sym];
        zbwt_tree_enc(c, m->mtSym[*prevSym], r, 8);
        m->nSym++;
        *prevSym = sym;
        zbwt_mtf_move(m, sym);
    }
}

/* 解码一个游程，与 zbwt_emit_run 完全对称。 */
static void zbwt_dec_run(ZBWT_RCD *d, ZBWT_MODEL *m, uint32_t *sym, uint32_t *len,
                         uint32_t *prevSym, int *prevB)
{
    int ctx = (*prevB < ZBWT_LBCTX) ? *prevB : (ZBWT_LBCTX - 1);
    uint32_t l;
    if (!zbwt_rcd_bit(d, &m->isOne[ctx])) {
        l = 1u;
        *prevB = 0;
    } else {
        int b = (int)zbwt_tree_dec(d, m->bucket[ctx], 4) + 1;
        uint32_t v = 0;
        int i;
        if (b <= 8) {
            for (i = b - 1; i >= 0; --i) v |= (zbwt_rcd_bit(d, &m->bits[b][i]) << i);
            l = v + (1u << (b - 1)) + 1u;
        } else {
            for (i = 23; i >= 0; --i) v |= (zbwt_rcd_bit(d, &m->bits[9][i]) << i);
            l = v + 257u;
        }
        *prevB = (b < ZBWT_LBCTX) ? b : (ZBWT_LBCTX - 1);
    }
    {
        uint32_t r = zbwt_tree_dec(d, m->mtSym[*prevSym], 8);
        uint32_t s = m->mt[r];
        *sym = s;
        *prevSym = s;
        zbwt_mtf_move(m, s);
    }
    *len = l;
}


#ifdef ZBWT_TEST
#include <time.h>
static double zbwt_tsec(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) return 0.0;
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}
#define ZBWT_T0() zbwt_tsec()
#else
#define ZBWT_T0() 0.0
#endif

/* ================= [5] 公开接口 ================= */

/* Fixed integer histories, reset for each independent frame. */
static inline unsigned logbits(uint32_t v){
    unsigned b=0;
    while(v>1){ b++; v>>=1; }
    return b;
}
static inline unsigned rank_ctx(const ZBWT_MODEL *m){
    unsigned scale=logbits(1+(m->cost>>2));
    unsigned runs=m->repeat>=24?3:m->repeat>=8?2:m->repeat>=2?1:0;
    unsigned recent=m->prev_rank<=1?0:m->prev_rank<=3?1:m->prev_rank<=9?2:3;
    return scale*16+runs*4+recent;
}
static inline unsigned run_ctx(const ZBWT_MODEL *m,unsigned rank,int prevB){
    unsigned recent=m->repeat>=24?3:m->repeat>=8?2:m->repeat>=2?1:0;
    unsigned r=rank<=1?0:rank<=3?1:rank<=8?2:rank<=32?3:4;
    return r*16+recent*4+(unsigned)prevB;
}
static inline void history(ZBWT_MODEL *m,unsigned rank,uint32_t len,int *prevB){
    m->cost=m->cost-(m->cost>>2)+(rank<64?rank:64);
    m->repeat=m->repeat-((m->repeat+3)>>2)+(len<32?len-1:31);
    m->prev_rank=rank;
    *prevB=len==1?0:len==2?1:len<=5?2:3;
}
static void emit_v2(ZBWT_RCE *c,ZBWT_MODEL *m,uint32_t sym,uint32_t len,int *prevB){
    unsigned r=m->mpos[sym], b=logbits(len);
    zbwt_tree_enc(c,m->mtSym[rank_ctx(m)],(r-1)&255,8);
    uint16_t *q=m->rlen[run_ctx(m,r,*prevB)];
    for(unsigned i=0;i<b;i++) zbwt_rce_bit(c,q+i,1);
    if(b<24) zbwt_rce_bit(c,q+b,0);
    for(int i=(int)b-1;i>=0;i--) zbwt_rce_bit(c,&m->rtail[b][i],(len>>i)&1);
    history(m,r,len,prevB);
    zbwt_mtf_move(m,sym);
}
static void read_v2(ZBWT_RCD *d,ZBWT_MODEL *m,uint32_t *sym,uint32_t *len,int *prevB){
    unsigned r=(zbwt_tree_dec(d,m->mtSym[rank_ctx(m)],8)+1)&255;
    uint16_t *q=m->rlen[run_ctx(m,r,*prevB)];
    unsigned b=0;
    while(b<24 && zbwt_rcd_bit(d,q+b)) b++;
    uint32_t l=1;
    for(int i=(int)b-1;i>=0;i--) l=2*l+zbwt_rcd_bit(d,&m->rtail[b][i]);
    *len=l; *sym=m->mt[r];
    history(m,r,l,prevB);
    zbwt_mtf_move(m,*sym);
}
static inline void rm_init(RunMix *p){
    memset(p,0,sizeof(*p));
    uint16_t *s=(uint16_t*)p;
    for(size_t j=0;j<offsetof(RunMix,trend)/2;j++)s[j]=16384;
    memset(p->hist,0,sizeof(p->hist));
    for(int t=0;t<2;t++)for(int i=0;i<12;i++)
        for(int j=0;j<65;j++)p->curve[t][i][j]=(uint16_t)(j==0?16:j==64?32752:512*j);
}
static inline unsigned lg(unsigned x){return 31u-__builtin_clz(x|1);}
BWT_INLINE unsigned rm_bit(ZBWT_RCE *c,ZBWT_RCD *d,unsigned b,unsigned p){
    if(c){
        uint32_t bound=(c->range>>15)*p;
        if(!b)c->range=bound;
        else {c->low+=bound;c->range-=bound;}
        while(c->range<(1u<<24)){
            if(!c->range){c->err=1;return 0;}
            c->range<<=8;zbwt_rce_shift(c);
        }
    }else{
        uint32_t bound=(d->range>>15)*p;
        b=d->code>=bound;
        if(!b)d->range=bound;
        else {d->range-=bound;d->code-=bound;}
        while(d->range<(1u<<24)){
            if(!d->range || d->ip>=d->sn){d->err=1;return 0;}
            d->range<<=8; d->code=(d->code<<8)|d->in[d->ip++];
        }
    }
    return b;
}
BWT_INLINE void rm_up(uint16_t *p,int y,int speed){
    int adj=y?-(int)*p:32768-(int)*p;
    *p=(uint16_t)(*p+((adj+((1<<(speed-1))-1))>>speed));
}
static inline unsigned rm_int(RunMix *p,ZBWT_RCE *c,ZBWT_RCD *d,
                               unsigned val,unsigned symbol,unsigned run,unsigned r){
    unsigned z=0, limit=run?24:8;
    unsigned local=lg(p->rankmean+4)-2;
    unsigned broad=lg(p->runmean+4)-2;
    unsigned depth=lg(r);
    unsigned bucket=(run?(depth>6?6:depth):local);
    unsigned scale=bucket*64+((broad>3?3:broad)<<4)+(p->trend[run]&15);
    unsigned rapid=((p->trend[run]&31)<<2)+(run?(r>4?3:r-1):(p->trend[1]&3));
    unsigned hist=p->hist[run][symbol]&7;
    uint16_t *slow=p->base[run][scale],*fast=p->near[run][rapid],*ch=p->sym[run][symbol][hist];
    for(;z<limit;z++){
        uint16_t *q=ch+(z<9?z:9);
        unsigned state=(z>2?2:z)*4+(bucket>3?3:bucket);
        uint16_t *by=p->backs[run][symbol]+(z>7?7:z);
        uint16_t *gg=p->group[run][bucket*2+(broad>0)]+z;
        unsigned prob=(slow[z]*7+fast[z]*3+*q*2+*by*2+*gg*2)>>4;
        unsigned k=prob>>9,f=prob&511;
        uint16_t *curve=p->curve[run][state]+k;
        unsigned adjusted=(curve[0]*(512-f)+curve[1]*f)>>9;
        prob=(prob+3*adjusted)>>2;
        unsigned b=rm_bit(c,d,(val>>(z+1))!=0,prob);
        rm_up(slow+z,b,6);rm_up(fast+z,b,4);rm_up(q,b,5);
        rm_up(by,b,5);rm_up(gg,b,6);
        rm_up(curve+(f>=256),b,8);
        if(!b)break;
    }
    unsigned x=1;
    uint16_t *q=p->bits[run][bucket*2+(broad!=0)][z];
    uint16_t *g=p->global[run][z];
    for(int k=(int)z-1;k>=0;k--){
        unsigned b=rm_bit(c,d,(val>>k)&1,(q[k]*3+g[k])>>2);
        x=2*x+b;rm_up(q+k,b,6);rm_up(g+k,b,8);
    }
    p->hist[run][symbol]=(uint16_t)(2*hist+(z!=0));
    p->trend[run]=p->trend[run]*4+(z<3?z:3);
    if(run)p->runmean=p->runmean-((p->runmean+3)>>2)+(x>32?31:x-1);
    else p->rankmean=p->rankmean-((p->rankmean+3)>>2)+(x>96?96:x);
    return x;
}
static inline void rm_code(ZBWT_MODEL *m,ZBWT_RCE *c,ZBWT_RCD *d,unsigned *symbol,unsigned *len){
    RunMix *p=&m->rm;
    unsigned r=c?((m->mpos[*symbol]+255)&255)+1:0;
    r=rm_int(p,c,d,r,p->last,0,1);
    if(r>256){if(d)d->err=1;*len=0;return;}
    unsigned s=m->mt[r&255];
    *len=rm_int(p,c,d,c?*len:0,s,1,r);
    *symbol=s;
    p->last=s;
    zbwt_mtf_move(m,s);
}

/* ZBW4 and ZBW5: an integer logistic mixer conditioned on recent ranks, run
   lengths and symbol pairs. Inputs are P(0) in log odds. No trained
   parameters or dictionaries are needed across frame boundaries. */
#ifdef _WIN32
#include <emmintrin.h>
#else
#include "lp_simd.h"
#endif
#include "zfuse-cm-tables.inc"
typedef struct {
    uint16_t pair[2][16384][4];
    uint16_t joint[2][4096][6];
    uint16_t recent[2][256][8];
    uint16_t tail[2][16][5][16];
    int16_t logit[4096];
    __m128i w[2][128],v[2][128];
    unsigned second;
} BWMix;
static void bw_init(BWMix *t){
    uint16_t *q=(uint16_t*)t;
    for(size_t i=0;i<offsetof(BWMix,logit)/2;i++)q[i]=16384;
    unsigned k=0;
    for(unsigned i=0;i<4096;i++){
        while(k<1280 && prob[k]<i*8+4)k++;
        t->logit[i]=(int16_t)((int)k-640);
    }
    for(int j=0;j<2;j++)for(int i=0;i<128;i++){
        t->w[j][i]=_mm_setr_epi16(3328,1408,768,512,1024,384,512,256);
        t->v[j][i]=_mm_setzero_si128();
    }
    t->second=0;
}
BWT_INLINE __m128i bw_adjust(__m128i w,__m128i x,int e){
    __m128i a=_mm_mulhi_epi16(x,_mm_set1_epi16((short)e));
    return _mm_adds_epi16(w,_mm_srai_epi16(_mm_add_epi16(a,_mm_set1_epi16(2)),2));
}
BWT_INLINE unsigned bw_int(BWMix *t,RunMix *p,ZBWT_RCE *c,ZBWT_RCD *d,
                            unsigned val,unsigned symbol,unsigned run,unsigned r,int modern){
    unsigned z=0,limit=run?24:8;
    unsigned local=lg(p->rankmean+4)-2,broad=lg(p->runmean+4)-2;
    unsigned bucket=run?(lg(r)>6?6:lg(r)):local;
    unsigned scale=bucket*64+((broad>3?3:broad)<<4)+(p->trend[run]&15);
    unsigned rapid=((p->trend[run]&31)<<2)+(run?(r>4?3:r-1):(p->trend[1]&3));
    unsigned hist=p->hist[run][symbol]&7;
    uint16_t *slow=p->base[run][scale],*fast=p->near[run][rapid],*ch=p->sym[run][symbol][hist];
    uint16_t *duo=t->pair[run][((run?p->last:t->second)*257u+symbol)&16383u];
    uint16_t *combo=t->joint[run][(p->trend[0]&63)+64*(p->trend[1]&63)];
    uint16_t *shorter=t->recent[run][(p->trend[run]&15)+16*(p->trend[!run]&15)];
    for(;z<limit;z++){
        uint16_t *q=ch+(z<9?z:9);
        uint16_t *by=p->backs[run][symbol]+(z>7?7:z);
        uint16_t *gg=p->group[run][bucket*2+(broad>0)]+z;
        uint16_t *aa=combo+(z<5?z:5);
        uint16_t *bb=duo+(z<3?z:3);
        uint16_t *cc=shorter+(z<7?z:7);
        const int16_t *logit=t->logit;
        __m128i x=_mm_setr_epi16(logit[slow[z]>>3],logit[fast[z]>>3],
              logit[*q>>3],logit[*by>>3],logit[*gg>>3],logit[*aa>>3],
              logit[*bb>>3],logit[*cc>>3]);
        unsigned state=(z<3?z:3)*32+bucket*4+(broad<3?broad:3);
        unsigned phase=(z<3?z:3)*32+(hist<<2)+(p->trend[run]&3);
        __m128i *w=t->w[run]+state,*v=t->v[run]+phase;
        __m128i m=_mm_madd_epi16(x,_mm_adds_epi16(*w,*v));
        m=_mm_add_epi32(m,_mm_srli_si128(m,8));
        int score=_mm_cvtsi128_si32(_mm_add_epi32(m,_mm_srli_si128(m,4)))>>13;
        unsigned pr=prob[score< -640?0:score>640?1280:score+640];
        unsigned b=rm_bit(c,d,(val>>(z+1))!=0,pr);
        int e=(b?0:32768)-(int)pr;
        /* ZBW5 gives both predictors the same gradient and shortens
           the memory of the two symbol-specific counters. */
        *w=bw_adjust(*w,x,e);
        *v=bw_adjust(*v,x,modern?e:e>>1);
        rm_up(slow+z,b,6);rm_up(fast+z,b,4);rm_up(q,b,5);
        rm_up(by,b,modern?4:5);rm_up(gg,b,6);rm_up(aa,b,5);rm_up(bb,b,modern?4:5);rm_up(cc,b,5);
        if(!b)break;
    }
    unsigned x=1;
    uint16_t *q=p->bits[run][bucket*2+(broad!=0)][z];
    uint16_t *g=p->global[run][z];
    for(int k=(int)z-1;k>=0;k--){
        unsigned pr=(q[k]*3+g[k])>>2;
        /* A short suffix benefits from the already decoded prefix. */
        uint16_t *tail=NULL;
        if(z<=4){
            tail=t->tail[run][bucket*2+(broad!=0)][z]+(x&15);
            pr=(pr+*tail)>>1;
        }
        unsigned b=rm_bit(c,d,(val>>k)&1,pr);
        if(tail)rm_up(tail,b,6);
        x=2*x+b;rm_up(q+k,b,6);rm_up(g+k,b,8);
    }
    p->hist[run][symbol]=(uint16_t)(2*hist+(z!=0));
    p->trend[run]=p->trend[run]*4+(z<3?z:3);
    if(run)p->runmean=p->runmean-((p->runmean+3)>>2)+(x>32?31:x-1);
    else p->rankmean=p->rankmean-((p->rankmean+3)>>2)+(x>96?96:x);
    return x;
}
BWT_INLINE void bw_code(BWMix *t,ZBWT_MODEL *m,ZBWT_RCE *c,ZBWT_RCD *d,unsigned *symbol,unsigned *len,int modern){
    RunMix *p=&m->rm;
    unsigned r=c?((m->mpos[*symbol]+255)&255)+1:0;
    r=bw_int(t,p,c,d,r,p->last,0,1,modern);
    if(r>256){if(d)d->err=1;*len=0;return;}
    unsigned s=m->mt[r&255];
    *len=bw_int(t,p,c,d,c?*len:0,s,1,r,modern);
    *symbol=s;t->second=p->last;p->last=s;
    zbwt_mtf_move(m,s);
}



typedef struct { ZBWT_MODEL base; BWMix mix; } BWTWork;
static inline void write_run(int version,ZBWT_MODEL *m,ZBWT_RCE *c,
                             unsigned sym,unsigned len,unsigned *prevSym,int *prevB){
    if(version==3)bw_code(&((BWTWork*)m)->mix,m,c,NULL,&sym,&len,0);
    else if(version==2)rm_code(m,c,NULL,&sym,&len);
    else if(version==1)emit_v2(c,m,sym,len,prevB);
    else zbwt_emit_run(c,m,sym,len,prevSym,prevB);
}

static size_t encode_common(const uint8_t *src, size_t n, uint8_t *dst, size_t cap,int v2)
{
    int32_t *T = NULL, *SA = NULL;
    uint8_t *col = NULL;
    ZBWT_MODEL *m = NULL;
    ZBWT_RCE c;
    size_t i, total;
    int32_t N, prim = -1;
    int rows[ZBWT_STRIPES]={0};
    uint32_t prevSym, cur = 0, run = 0;
    uint32_t nrun = 0;
    int prevB = 0;
    double t0 = 0.0, t1 = 0.0, t2 = 0.0, t3 = 0.0, t4 = 0.0;
    (void)t0; (void)t1; (void)t2; (void)t3; (void)t4;   /* 非 ZBWT_TEST 构建只用于免告警 */

    if (!src || !dst) return 0;
    if (n < ZBWT_MIN_BLOCK || n > ZBWT_MAX_BLOCK) return 0;
    if(v2==4 && !stripe_size((unsigned)n))v2=3;
    size_t header=v2==4?ZBWT_HDR5:ZBWT_HDR;
    if (cap < header + 16u) return 0;

    N = (int32_t)n + 1;                       /* 含唯一最小哨兵 */
    int32_t *storage = (int32_t *)malloc(((size_t)N+1) * sizeof(int32_t));
    if(!storage)return 0;
    SA=storage+1; /* byte induction uses a single discard slot at SA[-1] */
    t0 = ZBWT_T0();
    if(v2>=2){
        if(byte_sa(src,SA,N,rows)!=0){free(storage); return 0;}
        prim=rows[0];
    }else{
        T=(int32_t *)malloc((size_t)N*sizeof(int32_t));
        if(!T){free(storage);return 0;}
        for(i=0;i<n;++i) T[i]=(int32_t)src[i]+1;
        T[n]=0;
        if(zbwt_sais(T,SA,N,257)!=0){free(T);free(storage);return 0;}
        free(T);
    }
    t1 = ZBWT_T0();

    /* r = 增广 SA 中"后缀从 0 开始"那一行的行号，也就是哨兵行的位置 */
    if(v2<2){
        for(i=0;i<(size_t)N;i++)
            if(!SA[i]){prim=(int32_t)i;break;}
    }
    if (prim <= 0 || prim >= N) { free(storage); return 0; }

    if(v2==4){
        for(unsigned k=1;k<ZBWT_STRIPES;k++){
            if(rows[k]<=0 || rows[k]>=N){free(storage);return 0;}
            zbwt_put32(dst+ZBWT_HDR+4*(k-1),(uint32_t)rows[k]);
        }
    }
    m = (ZBWT_MODEL *)malloc(v2>=3?sizeof(BWTWork):sizeof(ZBWT_MODEL));
    if (!m) { free(storage); return 0; }
    zbwt_model_init(m);

    if(v2>=2)rm_init(&m->rm);
    if(v2>=3)bw_init(&((BWTWork*)m)->mix);
    memcpy(dst, v2==4?"ZBW5":v2==3?"ZBW4":v2==2?"ZBW3":v2?"ZBW2":ZBWT_MAGIC, 4);
    zbwt_put32(dst + 4, (uint32_t)n);
    zbwt_put32(dst + 8, (uint32_t)prim);
    zbwt_rce_init(&c, dst + header, cap - header);

    /* ZBW3 及以后版本已在末次诱导排序中写好 BWT 列，早期格式按 SA 另行生成。
     * 增广列有 n+1 行：行 0 是哨兵后缀（字符 = src[n-1]），行 prim 是哨兵行
     * （真值是哨兵符号，解码时按 prim 插回）。字节流里跳过哨兵行，故恰好 n 字节。 */
    t2 = ZBWT_T0();
    if(v2>=2){
        col=(uint8_t*)SA+3*(size_t)N;
        memmove(col+prim,col+prim+1,n-(size_t)prim);
    }else{
        col=(uint8_t*)malloc(n);
        if(!col){free(m);free(storage);return 0;}
        zbwt_build_column(src,n,SA,prim,col);
    }
    t3 = ZBWT_T0();

    if(v2==4){
        for(i=0;i<n && !c.err;){
            size_t first=i;
            unsigned sym=col[i++];
            while(i<n && col[i]==sym)i++;
            unsigned len=(unsigned)(i-first);
            bw_code(&((BWTWork*)m)->mix,m,&c,NULL,&sym,&len,1);
            nrun++;
        }
    }else{
        prevSym = 256u;
        for (i = 0; i < n; ++i) {
            uint8_t s = col[i];
            if (run && s != cur) {
                write_run(v2,m,&c,cur,run,&prevSym,&prevB);
                run = 0;
                nrun++;
            }
            cur = s;
            run++;
            if (c.err) break;
        }
        if (!c.err && run) { write_run(v2,m,&c,cur,run,&prevSym,&prevB); nrun++; }
    }
    t4 = ZBWT_T0();
    if (c.err) { free(m); if(v2<2)free(col); free(storage); return 0; }
    zbwt_rce_flush(&c);
    if (c.err) { free(m); if(v2<2)free(col); free(storage); return 0; }

    total = header + c.op;
#ifdef ZBWT_TEST
    fprintf(stderr, "    [统计] 游程 %u 个 (平均 %.2f) 符号 %u 个  SA=%.3fs 列=%.3fs 熵=%.3fs\n",
            nrun, n ? (double)n / (double)nrun : 0.0, m->nSym,
            t1 - t0, t3 - t2, t4 - t3);
#endif
    free(m);
    if(v2<2)free(col);
    free(storage);
    if (total >= n) return 0;                  /* 压不小：交给调用方存原始数据 */
    return total;
}

size_t zfuse_bwt_encode(const uint8_t *src, size_t n, uint8_t *dst, size_t cap){
    return encode_common(src,n,dst,cap,0);
}
size_t zfuse_bwt_encode2(const uint8_t *src, size_t n, uint8_t *dst, size_t cap){
    return encode_common(src,n,dst,cap,1);
}
size_t zfuse_bwt_encode3(const uint8_t *src, size_t n, uint8_t *dst, size_t cap){
    return encode_common(src,n,dst,cap,2);
}

size_t zfuse_bwt_encode4(const uint8_t *src, size_t n, uint8_t *dst, size_t cap){
    return encode_common(src,n,dst,cap,3);
}

size_t zfuse_bwt_encode5(const uint8_t *src, size_t n, uint8_t *dst, size_t cap){
    return encode_common(src,n,dst,cap,4);
}

int zfuse_bwt_decode(const uint8_t *src, size_t sn, uint8_t *dst, size_t dn)
{
    ZBWT_MODEL *m = NULL;
    uint8_t *B = NULL;
    ZBWT_RCD d;
    uint32_t n, r, prevSym = 256u;
    int prevB = 0;
    size_t pos = 0;
    double d0 = 0.0, d1 = 0.0, d2 = 0.0;
    (void)d0; (void)d1; (void)d2;

    if (!src || !dst) return -1;
    if (dn == 0 || dn > ZBWT_MAX_BLOCK) return -1;
    if (sn < ZBWT_HDR + 5u) return -1;
    int v2=memcmp(src,"ZBW5",4)==0?4:memcmp(src,"ZBW4",4)==0?3:memcmp(src,"ZBW3",4)==0?2:memcmp(src,"ZBW2",4)==0;
    if (!v2 && memcmp(src, ZBWT_MAGIC, 4) != 0) return -1;
    n = zbwt_get32(src + 4);
    if ((size_t)n != dn) return -1;
    r = zbwt_get32(src + 8);                  /* 哨兵行在增广列里的行号 */
    if (!r || (size_t)r > dn) return -1;
    uint32_t rows[ZBWT_STRIPES];
    size_t header=v2==4?ZBWT_HDR5:ZBWT_HDR;
    if(v2==4){
        if(sn<header+5 || !stripe_size(n))return -1;
        rows[0]=r;
        for(unsigned k=1;k<ZBWT_STRIPES;k++){
            uint32_t row=zbwt_get32(src+ZBWT_HDR+4*(k-1));
            if(!row || row>n)return -1;
            for(unsigned j=0;j<k;j++)if(row==rows[j])return -1;
            rows[k]=row;
        }
    }

    m = (ZBWT_MODEL *)malloc(v2>=3?sizeof(BWTWork):sizeof(ZBWT_MODEL));
    B = (uint8_t *)malloc(dn);
    if (!m || !B) { free(m); free(B); return -1; }
    zbwt_model_init(m);

    if(v2>=2)rm_init(&m->rm);
    if(v2>=3)bw_init(&((BWTWork*)m)->mix);
    zbwt_rcd_init(&d, src + header, sn - header);
    if (d.err) { free(m); free(B); return -1; }

    d0 = ZBWT_T0();
    while (pos < dn) {
        uint32_t sym=0, len=0, i;
        if(v2>=3)bw_code(&((BWTWork*)m)->mix,m,NULL,&d,&sym,&len,v2==4);
        else if(v2==2)rm_code(m,NULL,&d,&sym,&len);
        else if(v2) read_v2(&d,m,&sym,&len,&prevB);
        else zbwt_dec_run(&d, m, &sym, &len, &prevSym, &prevB);
        if (d.err) { free(m); free(B); return -1; }
        if (len == 0u || (size_t)len > dn - pos) { free(m); free(B); return -1; }
        for (i = 0; i < len; ++i) B[pos + i] = (uint8_t)sym;
        pos += len;
    }
    if (d.err) { free(m); free(B); return -1; }
    d1 = ZBWT_T0();

    if (zbwt_inverse(B, dn, (size_t)r, dst, v2==4?rows:NULL) != 0) { free(m); free(B); return -1; }
    d2 = ZBWT_T0();
#ifdef ZBWT_TEST
    fprintf(stderr, "    [解码] 熵解码=%.3fs 逆BWT=%.3fs\\n", d1 - d0, d2 - d1);
#endif
    free(m);
    free(B);
    return 0;
}

/* ================= [6] 自测（-DZBWT_TEST） ================= */
#ifdef ZBWT_TEST

static double zbwt_now(void)
{
#if defined(CLOCK_MONOTONIC)
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) == 0)
        return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
#endif
    return (double)clock() / (double)CLOCKS_PER_SEC;
}

static uint32_t g_rng = 0x9E3779B9u;
static uint32_t zbwt_rnd32(void)
{
    uint32_t x = g_rng;
    x ^= x << 13; x ^= x >> 17; x ^= x << 5;
    g_rng = x;
    return x;
}

/* 英文词表：按常用度排序（前 60 个是最高频词） */
static const char *ZBWT_WORDS[] = {
    "the","of","and","to","a","in","that","is","was","he","for","it","with","as",
    "his","on","be","at","by","this","had","not","are","but","from","or","have",
    "an","they","which","one","you","were","her","all","she","there","would","their",
    "we","him","been","has","when","who","will","more","no","if","out","so","said",
    "what","up","its","about","into","than","them","can","only","other","new",
    "some","could","time","these","two","may","then","first","any","my","now",
    "such","like","our","over","man","me","even","most","made","after","also","did",
    "many","before","must","through","back","years","where","much","your","way",
    "well","down","should","because","each","just","those","people","how","too",
    "little","state","good","very","make","world","still","own","see","men","work",
    "long","get","here","between","both","life","being","under","never","day","same",
    "another","know","while","last","might","us","great","old","year","off","come",
    "since","against","go","came","right","used","take","three","states","house",
    "group","seem","night","walk","white","sea","began","grow","took","river","car",
    "four","carry","state","once","book","hear","stop","without","second","later",
    "miss","idea","enough","eat","face","watch","far","real","almost","let","above",
    "girl","sometimes","mountain","cut","young","talk","soon","list","song",
    "leave","family","body","music","color","stand","sun","question","fish",
    "area","mark","dog","horse","birds","problem","complete","room","knew","since",
    "ever","piece","told","usually","didn't","eyes","find","going","look","asked",
    "later","town","head","story","saw","school","story","try","kind","hand",
    "picture","again","change","off","spell","air","away","animal","house","point",
    "page","letter","mother","answer","found","study","still","learn","should",
    "america","world","high","every","near","add","food","between","own","below",
    "country","plant","last","school","father","keep","tree","never","start","city",
    "earth","eye","light","thought","head","under","story","saw","left","few",
    "while","along","might","close","something","seem","next","hard","open","example",
    "begin","life","always","those","paper","together","got","group","often","run",
    "important","until","children","side","feet","car","mile","night","walk","white",
    "sea","began","grow","took","river","carry","state","once","book","hear",
    "compression","algorithm","suffix","array","transform","entropy","coding",
    "decoder","encoder","binary","stream","buffer","block","index","symbol",
    "probability","interval","model","context","length","byte","order","radix",
    "memory","thread","process","system","file","data","library","module",
    "function","class","object","string","list","loop","value","name","type",
    "return","print","import","except","finally","yield","async","await","self",
    "None","True","False","python","source","version","release","license","readme",
    "install","windows","mingw","compiler","folder","directory","archive","package"
};
#define ZBWT_NWORDS (sizeof(ZBWT_WORDS) / sizeof(ZBWT_WORDS[0]))

/* 生成英文文本：Zipf 分布的词 + 句子结构 */
static void zbwt_gen_text(uint8_t *buf, size_t n)
{
    size_t p = 0;
    while (p < n) {
        int nw = 4 + (int)(zbwt_rnd32() % 9u);
        int w;
        for (w = 0; w < nw && p < n; ++w) {
            /* Zipf：u^3 偏置，小下标（高频词）出现更多 */
            uint32_t r = zbwt_rnd32();
            double u = (double)(r >> 8) / 16777216.0;
            size_t idx = (size_t)(u * u * u * (double)ZBWT_NWORDS);
            const char *w2;
            if (idx >= ZBWT_NWORDS) idx = ZBWT_NWORDS - 1;
            w2 = ZBWT_WORDS[idx];
            while (*w2 && p < n) buf[p++] = (uint8_t)*w2++;
            if (p < n) buf[p++] = ' ';
        }
        if (p < n) { buf[p++] = '.'; }
        if (p < n) buf[p++] = '\n';
    }
}

static int zbwt_test_case(const char *name, const uint8_t *data, size_t n)
{
    size_t cap = n + n / 8 + 4096;
    uint8_t *buf = (uint8_t *)malloc(cap);
    uint8_t *out = (uint8_t *)malloc(n ? n : 1);
    double t0, t1, t2, enc_mbs, dec_mbs = 0.0;
    size_t cl;
    const char *st = "OK";
    int ok = 1;

    if (!buf || !out) { free(buf); free(out); printf("内存不足\n"); return 0; }
    t0 = zbwt_now();
    cl = zfuse_bwt_encode(data, n, buf, cap);
    t1 = zbwt_now();
    if (cl == 0) {
        st = "不压缩(返回0)";           /* 调用方存原始数据，往返依然正确 */
    } else {
        if (zfuse_bwt_decode(buf, cl, out, n) != 0) { st = "解码失败"; ok = 0; }
        else if (memcmp(data, out, n) != 0) { st = "数据不一致"; ok = 0; }
    }
    t2 = zbwt_now();
    enc_mbs = (t1 > t0) ? (double)n / (t1 - t0) / 1e6 : 0.0;
    if (cl != 0) dec_mbs = (t2 > t1) ? (double)n / (t2 - t1) / 1e6 : 0.0;
    printf("%-10s n=%9zu  压缩后=%9zu  比=%7.3fx  编码=%8.2f MB/s  解码=%8.2f MB/s  %s\n",
           name, n, cl, cl ? (double)n / (double)cl : 0.0, enc_mbs, dec_mbs, st);
    free(buf);
    free(out);
    return ok;
}


/* 与朴素后缀排序对照，验证 SA-IS */
static const int32_t *g_cmp_T;
static int32_t g_cmp_n;
static int zbwt_cmp_suffix(const void *a, const void *b)
{
    int32_t x = *(const int32_t *)a, y = *(const int32_t *)b;
    while (x < g_cmp_n && y < g_cmp_n) {
        if (g_cmp_T[x] != g_cmp_T[y]) return g_cmp_T[x] < g_cmp_T[y] ? -1 : 1;
        x++; y++;
    }
    if (x < g_cmp_n) return -1;
    if (y < g_cmp_n) return 1;
    return 0;
}

static int zbwt_test_sa(const uint8_t *data, size_t n)
{
    int32_t N = (int32_t)n + 1;
    int32_t *T   = (int32_t *)malloc((size_t)N * sizeof(int32_t));
    int32_t *SA  = (int32_t *)malloc((size_t)N * sizeof(int32_t));
    int32_t *ref = (int32_t *)malloc((size_t)N * sizeof(int32_t));
    int ok = 1;
    size_t i;
    if (!T || !SA || !ref) { free(T); free(SA); free(ref); return 0; }
    for (i = 0; i < n; ++i) T[i] = (int32_t)data[i] + 1;
    T[n] = 0;
    if (zbwt_sais(T, SA, N, 257) != 0) {
        ok = 0;
    } else {
        for (i = 0; i < (size_t)N; ++i) ref[i] = (int32_t)i;
        g_cmp_T = T; g_cmp_n = N;
        qsort(ref, (size_t)N, sizeof(int32_t), zbwt_cmp_suffix);
        for (i = 0; i < (size_t)N; ++i) {
            if (ref[i] != SA[i]) {
                printf("    SA 不符 @%zu: 得到 %d 期望 %d\n", i, SA[i], ref[i]);
                ok = 0;
                break;
            }
        }
    }
    free(T); free(SA); free(ref);
    return ok;
}


/* 按块处理一个真实文件：块大小 bsz，累计压缩比与速度，并逐块校验 */
static int zbwt_test_file(const char *path, size_t bsz)
{
    FILE *f = fopen(path, "rb");
    uint8_t *in, *cmp, *dec;
    size_t total_in = 0, total_out = 0;
    double t0, t1, enc_mbs = 0.0, dec_mbs = 0.0;
    int ok = 1;

    if (!f) { printf("打不开 %s\n", path); return 0; }
    in  = (uint8_t *)malloc(bsz);
    cmp = (uint8_t *)malloc(bsz + bsz / 8 + 4096);
    dec = (uint8_t *)malloc(bsz);
    if (!in || !cmp || !dec) { fclose(f); free(in); free(cmp); free(dec); return 0; }
    t0 = zbwt_now();
    for (;;) {
        size_t got = fread(in, 1, bsz, f);
        size_t cl;
        if (got == 0) break;
        cl = zfuse_bwt_encode(in, got, cmp, got + got / 8 + 4096);
        total_out += (cl == 0) ? got : cl;
        total_in += got;
        if (got < bsz) break;
    }
    if (ferror(f)) { printf("  读取错误\n"); ok = 0; }
    t1 = zbwt_now();
    fclose(f);
    enc_mbs = (t1 > t0) ? (double)total_in / (t1 - t0) / 1e6 : 0.0;
    /* 再跑一遍：包括末尾不足一块，分别记录实际解码字节与原样回退字节 */
    {
        FILE *g = fopen(path, "rb");
        if (!g) { printf("  重开失败\n"); ok = 0; }
        else {
            double tdec = 0.0;
            size_t raw_stored = 0, dec_bytes = 0;
            for (;;) {
                size_t got = fread(in, 1, bsz, g);
                size_t cl;
                if (got == 0) break;
                cl = zfuse_bwt_encode(in, got, cmp, got + got / 8 + 4096);
                if (cl == 0) {
                    raw_stored += got;          /* 回退原样：由调用方直接存 */
                } else {
                    double ta = zbwt_now();
                    if (zfuse_bwt_decode(cmp, cl, dec, got) != 0 || memcmp(in, dec, got) != 0) {
                        printf("  块往返失败 (n=%zu)\n", got);
                        ok = 0;
                    }
                    tdec += zbwt_now() - ta;
                    dec_bytes += got;
                }
                if (got < bsz) break;
            }
            if (ferror(g)) { printf("  读取错误\n"); ok = 0; }
            fclose(g);
            dec_mbs = (tdec > 0.0) ? (double)dec_bytes / tdec / 1e6 : 0.0;
            printf("    [校验] 实际解码 %zu 字节，原样回退 %zu 字节（合计 %zu）\n",
                   dec_bytes, raw_stored, dec_bytes + raw_stored);
            if (dec_bytes + raw_stored != total_in) ok = 0;
        }
    }
    printf("文件 %s: 原始=%zu 压缩后=%zu 比=%.3fx 编码=%.2f MB/s 解码=%.2f MB/s %s\n",
           path, total_in, total_out,
           total_out ? (double)total_in / (double)total_out : 0.0, enc_mbs, dec_mbs,
           ok ? "OK" : "失败");
    free(in); free(cmp); free(dec);
    return ok;
}


/* 导出第一个块的 BWT 列，供离线分析各熵模型的上限 */
static int zbwt_dump_column(const char *inpath, const char *outpath, size_t bsz)
{
    FILE *f = fopen(inpath, "rb");
    uint8_t *in, *col;
    int32_t *T, *SA;
    size_t n, i;
    int32_t prim = -1, N;
    FILE *g;
    if (!f) { printf("打不开 %s\n", inpath); return 0; }
    in = (uint8_t *)malloc(bsz);
    n = fread(in, 1, bsz, f);
    fclose(f);
    N = (int32_t)n + 1;
    T  = (int32_t *)malloc((size_t)N * sizeof(int32_t));
    SA = (int32_t *)malloc((size_t)N * sizeof(int32_t));
    col = (uint8_t *)malloc(n);
    if (!T || !SA || !col) { free(in); free(T); free(SA); free(col); return 0; }
    for (i = 0; i < n; ++i) T[i] = (int32_t)in[i] + 1;
    T[n] = 0;
    if (zbwt_sais(T, SA, N, 257) != 0) { printf("sa 失败\n"); return 0; }
    for (i = 0; i < (size_t)N; ++i) if (SA[i] == 0) { prim = (int32_t)i; break; }
    zbwt_build_column(in, n, SA, prim, col);
    g = fopen(outpath, "wb");
    if (!g) { printf("写不了 %s\n", outpath); return 0; }
    fwrite(col, 1, n, g);
    fclose(g);
    printf("已导出 %zu 字节 BWT 列到 %s\n", n, outpath);
    free(in); free(T); free(SA); free(col);
    return 1;
}

/* 分层诊断：分别检查 BWT 层（SA→L→逆变换）与熵编解码层。返回 1 表示全部正确。 */
static int zbwt_debug_case(const char *tag, const uint8_t *data, size_t n)
{
    int ok = 1;
    int32_t N = (int32_t)n + 1;
    int32_t *T   = (int32_t *)malloc((size_t)N * sizeof(int32_t));
    int32_t *SA  = (int32_t *)malloc((size_t)N * sizeof(int32_t));
    uint32_t *tt = (uint32_t *)malloc((size_t)n * sizeof(uint32_t));
    uint8_t *Lex = (uint8_t *)malloc(n);
    uint8_t *exp = (uint8_t *)malloc(n);
    uint8_t *out = (uint8_t *)malloc(n);
    size_t cap = n + n / 8 + 4096;
    uint8_t *buf = (uint8_t *)malloc(cap);
    size_t i, cl, bad_bwt = 0, bad_rt = 0, bad_enc = 0;
    int32_t prim = -1;

    if (!T || !SA || !tt || !Lex || !exp || !out || !buf) { ok = 0; goto done; }
    for (i = 0; i < n; ++i) T[i] = (int32_t)data[i] + 1;
    T[n] = 0;
    if (zbwt_sais(T, SA, N, 257) != 0) { printf("  sa 失败\n"); ok = 0; goto done; }
    for (i = 0; i < (size_t)N; ++i) if (SA[i] == 0) { prim = (int32_t)i; break; }
    for (i = 0; i < n; ++i) { int32_t q = SA[i + 1]; Lex[i] = (uint8_t)(q ? data[q - 1] : data[n - 1]); }

    zbwt_build_column(data, n, SA, prim, Lex);
    if (zbwt_inverse(Lex, n, (size_t)prim, exp, NULL) != 0) { printf("  逆变换失败\n"); ok = 0; goto done; }
    for (i = 0; i < n; ++i) if (exp[i] != data[i]) { bad_bwt = i + 1; break; }

    cl = zfuse_bwt_encode(data, n, buf, cap);
    if (cl != 0 && zfuse_bwt_decode(buf, cl, out, n) == 0) {
        for (i = 0; i < n; ++i) if (out[i] != exp[i]) { bad_rt = i + 1; break; }
    } else {
        bad_enc = 1;
    }
    if (bad_bwt || bad_rt || bad_enc) ok = 0;
    printf("  DBG tag=%s n=%zu bwt_bad=%zu rt_bad=%zu enc=%s prim=%d hdr=%u\n",
           tag, n, bad_bwt, bad_rt, bad_enc ? "fail" : "ok", (int)prim,
           (cl ? (int)zbwt_get32(buf + 8) : -1));
    printf("    col[0..7]:");
    for (i = 0; i < 8 && i < n; ++i) printf(" %02X", Lex[i]);
    printf("\n    exp[0..7]:");
    for (i = 0; i < 8 && i < n; ++i) printf(" %02X", exp[i]);
    printf("\n    out[0..7]:");
    for (i = 0; i < 8 && i < n; ++i) printf(" %02X", out[i]);
    printf("\n");
    if (bad_bwt) {
        printf("    data[0..15]: ");
        for (i = 0; i < 16 && i < n; ++i) printf("%02X ", data[i]);
        printf("\n    exp [0..15]: ");
        for (i = 0; i < 16 && i < n; ++i) printf("%02X ", exp[i]);
        printf("\n    Lex [0..15]: ");
        for (i = 0; i < 16 && i < n; ++i) printf("%02X ", Lex[i]);
        printf("\n");
    }
done:
    free(T); free(SA); free(tt); free(Lex); free(exp); free(out); free(buf);
    return ok;
}

/* 多模式 × 多尺寸的往返矩阵，定位首个失配 */
static int zbwt_test_matrix(void)
{
    static const size_t szs[] = {64,100,257,1000,4096,20000,100000,1000000,4000000};
    static const char *pats[] = {"随机","全同","周期","文本"};
    size_t si, pi;
    int ok = 1;
    for (pi = 0; pi < 4; ++pi) {
        for (si = 0; si < sizeof(szs)/sizeof(szs[0]); ++si) {
            size_t n = szs[si], j;
            size_t cap = n + n / 8 + 4096;
            uint8_t *data = (uint8_t *)malloc(n);
            uint8_t *buf  = (uint8_t *)malloc(cap);
            uint8_t *out  = (uint8_t *)malloc(n);
            size_t cl;
            if (!data || !buf || !out) { free(data); free(buf); free(out); return 0; }
            for (j = 0; j < n; ++j) data[j] = (uint8_t)(zbwt_rnd32() >> 11);
            if (pi == 1) memset(data, 'x', n);
            if (pi == 2) { for (j = 0; j < n; ++j) data[j] = (uint8_t)("abcabcabcabcxyz"[j % 15]); }
            if (pi == 3) zbwt_gen_text(data, n);
            cl = zfuse_bwt_encode(data, n, buf, cap);
            if (cl != 0) {
                if (zfuse_bwt_decode(buf, cl, out, n) != 0) {
                    printf("  %s n=%zu 解码失败\n", pats[pi], n);
                    ok = 0;
                } else {
                    for (j = 0; j < n; ++j) {
                        if (data[j] != out[j]) {
                            printf("  %s n=%zu 失配 @%zu (0x%02X != 0x%02X) 压缩后=%zu\n",
                                   pats[pi], n, j, data[j], out[j], cl);
                            ok = 0;
                            break;
                        }
                    }
                }
            }
            free(data); free(buf); free(out);
        }
    }
    printf("往返矩阵测试: %s\n", ok ? "通过" : "失败");
    return ok;
}

/* 边界尺寸：编码返回 0 或逐字节还原都算正确；截断码流必须被拒绝 */
static int zbwt_test_small(void)
{
    static const size_t sizes[] = {0,1,2,3,4,5,7,8,15,16,17,31,32,63,64,65,100,255,256,1000,4095,4096,65537};
    size_t i;
    int ok = 1, tr_checks = 0;
    for (i = 0; i < sizeof(sizes)/sizeof(sizes[0]); ++i) {
        size_t n = sizes[i];
        size_t cap = n + n / 8 + 4096;
        uint8_t *data = (uint8_t *)malloc(n ? n : 1);
        uint8_t *buf  = (uint8_t *)malloc(cap);
        uint8_t *out  = (uint8_t *)malloc(n ? n : 1);
        size_t j, cl;
        if (!data || !buf || !out) { free(data); free(buf); free(out); return 0; }
        /* 确定的可压缩样本（随机数据多数会回退原样，截断分支进不去） */
        for (j = 0; j < n; ++j) data[j] = (uint8_t)("abcdefgh abcdefgh abcxy"[j % 24]);
        cl = zfuse_bwt_encode(data, n, buf, cap);
        if (cl != 0) {
            if (zfuse_bwt_decode(buf, cl, out, n) != 0 || memcmp(data, out, n) != 0) {
                printf("小尺寸 n=%zu 往返失败\n", n);
                ok = 0;
            }
        }
        /* 截断的码流必须被拒绝（不再靠补 0 蒙混过关） */
        if (cl > 16 && n > 0) {
            size_t half = cl / 2;
            tr_checks++;
            if (zfuse_bwt_decode(buf, half, out, n) == 0) {
                printf("小尺寸 n=%zu 截断到 %zu 字节未被拒绝\n", n, half);
                ok = 0;
            }
        }
        free(data); free(buf); free(out);
    }
    printf("边界尺寸测试: %s（截断拒绝检查 %d 次）\n", ok ? "通过" : "失败", tr_checks);
    return ok;
}

int main(int argc, char **argv)
{
    size_t N = 8u << 20;                 /* 每类 8 MB */
    uint8_t *data = (uint8_t *)malloc(N);
    int ok = 1;
    if (!data) { printf("内存不足\n"); return 1; }

    printf("=== zfuse-bwt 自测（块大小 %zu 字节）===\n\n", N);

    /* 1) 随机数据 */
    {
        size_t i;
        for (i = 0; i < N; ++i) data[i] = (uint8_t)(zbwt_rnd32() >> 11);
        ok &= zbwt_test_case("随机", data, N);
    }
    /* 2) 全相同字节 */
    {
        memset(data, 'A', N);
        ok &= zbwt_test_case("全相同", data, N);
    }
    /* 3) 周期重复（1 KB 图案循环） */
    {
        size_t i;
        uint8_t pat[1024];
        for (i = 0; i < sizeof(pat); ++i) pat[i] = (uint8_t)(zbwt_rnd32() >> 13);
        for (i = 0; i < N; ++i) data[i] = pat[i & 1023u];
        ok &= zbwt_test_case("周期重复", data, N);
    }
    /* 4) 英文文本 */
    {
        zbwt_gen_text(data, N);
        ok &= zbwt_test_case("英文文本", data, N);
    }
    /* 5) 真实文件：按块压缩（对齐 zfuse 的块模型），累计压缩比 */
    if (argc > 2 && strcmp(argv[1], "--dump") == 0) {
        zbwt_dump_column(argv[2], argv[3], 2u << 20);
        return 0;
    }
    if (argc > 1) {
        size_t bsz = 2u << 20;
        if (argc > 2) bsz = (size_t)strtoul(argv[2], NULL, 10);
        ok &= zbwt_test_file(argv[1], bsz);
    }

    /* SA-IS 与朴素后缀排序对照 */
    {
        static const size_t szs[] = {1,2,3,5,17,64,100,257,1000,4096,7000};
        size_t si, j;
        int saok = 1;
        uint8_t *d2 = (uint8_t *)malloc(8192);
        for (si = 0; si < sizeof(szs)/sizeof(szs[0]); ++si) {
            size_t n = szs[si];
            for (j = 0; j < n; ++j) d2[j] = (uint8_t)(zbwt_rnd32() >> 11);
            saok &= zbwt_test_sa(d2, n);
            memset(d2, 'x', n);
            saok &= zbwt_test_sa(d2, n);
            for (j = 0; j < n; ++j) d2[j] = (uint8_t)("abcabcabcabc"[j % 12]);
            saok &= zbwt_test_sa(d2, n);
            zbwt_gen_text(d2, n);
            saok &= zbwt_test_sa(d2, n);
        }
        free(d2);
        printf("\nSA-IS 对照测试: %s\n", saok ? "通过" : "失败");
        ok &= saok;
    }

    {
        uint8_t *dt = (uint8_t *)malloc(100000);
        if (!dt) ok = 0;
        else {
            zbwt_gen_text(dt, 257);
            ok &= zbwt_debug_case("文本257", dt, 257);
            zbwt_gen_text(dt, 1000);
            ok &= zbwt_debug_case("文本1000", dt, 1000);
            free(dt);
        }
    }
    {
        size_t bn = 16777216;
        uint8_t *bd = (uint8_t *)malloc(bn);
        if (bd) {
            zbwt_gen_text(bd, bn);
            ok &= zbwt_debug_case("big16M", bd, bn);
            free(bd);
        } else ok = 0;
    }
    /* 16 MiB 上限相邻尺寸：≤上限必须能往返，>上限必须干净回退 0 */
    {
        static const size_t ns[] = {0x1000000u - 16384u, 0x1000000u, 0x1000000u + 1u};
        uint8_t *bd = (uint8_t *)malloc(0x1000000u + 1u);
        uint8_t *bb = (uint8_t *)malloc(0x1000000u + (0x1000000u / 8) + 4096u);
        if (bd && bb) {
            for (int k = 0; k < 3; ++k) {
                size_t n = ns[k], j;
                for (j = 0; j < n; ++j) bd[j] = (uint8_t)("limit test pattern 0123456789\n"[j % 32]);
                size_t cl = zfuse_bwt_encode(bd, n, bb, n + n / 8 + 4096);
                if (k < 2) {
                    int good = (cl != 0);
                    if (good) {
                        uint8_t *oo = (uint8_t *)malloc(n);
                        if (!oo || zfuse_bwt_decode(bb, cl, oo, n) != 0 || memcmp(bd, oo, n) != 0) good = 0;
                        free(oo);
                    }
                    printf("上限测试 n=%zu 编码=%s\n", n, good ? "通过" : "失败");
                    if (!good) ok = 0;
                } else {
                    int good = (cl == 0);
                    printf("上限测试 n=%zu 超限回退=%s\n", n, good ? "通过" : "失败");
                    if (!good) ok = 0;
                }
            }
        } else ok = 0;
        free(bd); free(bb);
    }

    printf("\n");
    ok &= zbwt_test_matrix();
    ok &= zbwt_test_small();
    printf("\n总结果: %s\n", ok ? "全部通过" : "存在失败");
    free(data);
    return ok ? 0 : 1;
}

#endif /* ZBWT_TEST */
