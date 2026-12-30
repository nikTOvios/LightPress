/* This file is HLSL, stringified once for a self-contained executable.
   At most 16 MiB per dispatch.  No cross-group synchronization is required. */
ZFUSE_SHADER(
cbuffer Args : register(b0) { uint items; uint stride; uint wide; uint mask; };
StructuredBuffer<uint> data : register(t0);
RWStructuredBuffer<uint> heads : register(u0);
RWStructuredBuffer<uint> chain : register(u1);
RWStructuredBuffer<uint> result : register(u2);

uint load4(uint i) {
    uint shift = (i & 3u) * 8u;
    uint v = data[i >> 2];
    if (shift) v = (v >> shift) | (data[(i >> 2) + 1u] << (32u - shift));
    return v;
}
uint bucket(uint x) {
    x ^= x >> 16;
    x *= 0x7feb352du;
    x ^= x >> 15;
    return x & mask;
}

/* Build unordered buckets in parallel.  Avoid the two hottest atomics
   in binary/VM images: the host chains those keys in order. */
[numthreads(512,1,1)]
void index4(uint i : SV_DispatchThreadID) {
    if (i >= items) return;
    uint x = load4(i);
    if (x == 0u || x == 0xffffffffu) return;
    uint prev;
    InterlockedExchange(heads[bucket(x)],i+1u,prev);
    chain[i] = prev;
}

/* Read only after index4 finishes. Exhausting a bucket finds the exact
   nearest earlier match even though the list order varies. A hard cap
   bounds work for arbitrarily skewed input. */
[numthreads(512,1,1)]
void link4(uint i : SV_DispatchThreadID) {
    if (i >= items) return;
    uint x = load4(i);
    if (x == 0u || x == 0xffffffffu) { result[i] = 0xffffffffu; return; }
    uint p = heads[bucket(x)], best = 0u;
    [loop] for (uint k=0u; p && k<16u; ++k) {
        if (p<=i && p>best && load4(p-1u)==x) best=p;
        p=chain[p-1u];
    }
    result[i] = p ? 0xffffffffu : best;
}

/* Unsigned modular second difference. wide=1 treats adjacent words as
   little-endian 64-bit integers, including carry across the two lanes. */
[numthreads(256,1,1)]
void delta(uint i : SV_DispatchThreadID) {
    i += 2u*stride;
    if (i >= items) return;
    uint a=data[i], b=data[i-stride], c=data[i-2u*stride];
    uint v=(a-b)-(b-c);
    if (wide && (i & 1u)) {
        uint x=data[i-1u], y=data[i-1u-stride], z=data[i-1u-2u*stride];
        v = v - uint(x<y) + uint(y<z) - uint(x-y<y-z);
    }
    if (v) {
        uint slot;
        InterlockedAdd(result[0],1u,slot);
        if (slot<4096u) {
            result[1u+2u*slot]=i;
            result[2u+2u*slot]=v;
        }
    }
}

/* Each group characterizes 16 KiB. Four counters replace a 4x match
   array on routes that do not need LZ links. */
groupshared uint4 shared4[256];
uint word16(uint i) { return (data[i>>1] >> ((i&1u)*16u)) & 65535u; }
[numthreads(256,1,1)]
void profile(uint k:SV_GroupIndex, uint3 gid:SV_GroupID) {
    uint4 counts=0;
    uint stop=min(items,(gid.x+1u)*4096u);
    for(uint j=gid.x*4096u+k;j<stop;j+=256u){
        uint u=data[j],prev=j?(data[j-1u]>>16):(u&65535u);
        counts.w+=uint(((u-prev+256u)&65535u)<512u);
        counts.w+=uint((((u>>16)-u+256u)&65535u)<512u);
        [unroll] for(uint m=0;m<4u;++m){
            uint x=(u>>(m*8u))&255u;
            counts.x+=uint(x-32u<95u || x==9u || x==10u || x==13u);
            counts.y+=uint((x|32u)-97u<26u);
            counts.z+=uint(x-48u<10u);
        }
    }
    shared4[k]=counts;
    GroupMemoryBarrierWithGroupSync();
    [unroll] for(uint t=128u;t>0;t>>=1u){
        if(k<t)shared4[k]+=shared4[k+t];
        GroupMemoryBarrierWithGroupSync();
    }
    if(k==0u){
        result[gid.x*4u]=shared4[0].x;
        result[gid.x*4u+1u]=shared4[0].y;
        result[gid.x*4u+2u]=shared4[0].z;
        result[gid.x*4u+3u]=shared4[0].w;
    }
}

/* Probe all lags 16..4096 on a shared set of 1024 sample positions.
   No source width, file name or file type is supplied to these kernels. */
groupshared uint shared1[256];
[numthreads(256,1,1)]
void pitch(uint k:SV_GroupIndex, uint3 gid:SV_GroupID) {
    uint lag=gid.x+16u, score=0;
    [unroll] for(uint t=0;t<4u;t++){
        uint j=4096u+(k+256u*t)*((items*2u-4096u)/1024u);
        int d=int(word16(j))-int(word16(j-lag));
        score+=uint(firstbithigh(uint(abs(d))+1u));
    }
    shared1[k]=score;
    GroupMemoryBarrierWithGroupSync();
    [unroll] for(uint m=128u;m>0;m>>=1u){
        if(k<m)shared1[k]+=shared1[k+m];
        GroupMemoryBarrierWithGroupSync();
    }
    if(k==0u)result[gid.x]=shared1[0];
}
uint pixelDelta(uint j) {
    int a=j?int(word16(j-1u)):0,b=j>=stride?int(word16(j-stride)):a;
    int c=j>stride?int(word16(j-stride-1u)):a;
    int med=clamp(a+b-c,min(a,b),max(a,b));
    return (word16(j)-uint(med))&65535u;
}
[numthreads(256,1,1)]
void spatial(uint k:SV_DispatchThreadID){
    if(k<items)result[k]=pixelDelta(k*2u)|(pixelDelta(k*2u+1u)<<16);
}

/* One group per byte stride. The same 8192 positions are compared for
   every stride so scores can be compared across arbitrary input sizes. */
uint byteAt(uint at){return (data[at>>2]>>((at&3u)*8u))&255u;}
[numthreads(256,1,1)]
void periods(uint k:SV_GroupIndex,uint3 gid:SV_GroupID){
    uint d=gid.x+1u,n=items*4u-128u,total=0;
    [unroll] for(uint t=0;t<32u;t++){
        uint j=128u+((k+256u*t)*(n/8192u)+((k+256u*t)*(n%8192u))/8192u);
        total+=uint(byteAt(j)==byteAt(j-d));
    }
    shared1[k]=total;
    GroupMemoryBarrierWithGroupSync();
    [unroll] for(uint z=128u;z>0;z>>=1u){
        if(k<z)shared1[k]+=shared1[k+z];
        GroupMemoryBarrierWithGroupSync();
    }
    if(k==0)result[gid.x]=shared1[0];
}
)
