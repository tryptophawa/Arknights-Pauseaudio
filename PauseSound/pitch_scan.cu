#include <cuda_runtime.h>
#include <cuda_fp16.h>
#include <cublas_v2.h>
#include <algorithm>
#include <climits>
#include <cmath>

// Host matrices are contiguous row-major. A source row already has unit norm.
constexpr int K = 1024, RAW = 1536, BLOCK = 256;
constexpr int SOURCES = 12288, TEMPLATES = 2048, VARIANTS = 8192;
constexpr int MAX_HITS = 8 * 1024 * 1024;
struct Hit { int sourceIndex, templateIndex, stepIndex; float score; };
static_assert(sizeof(Hit) == 16, "Hit ABI");

__global__ void packSource(const float* x, __half* y, int count) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i < count) y[i] = __float2half_rn(x[i]);
}

__device__ float warpSum(float x) {
    #pragma unroll
    for (int k = 16; k > 0; k >>= 1)
        x += __shfl_down_sync(0xffffffffu, x, k);
    return x;
}

// A block resamples one template at one speed and normalizes the first 1024 samples.
__global__ void interpolate(const float* bank, __half* dst, int first,
                            int steps, float base, float increment) {
    const int row = first + blockIdx.x;
    const float* x = bank + (row / steps) * RAW;
    const float speed = fmaf(float(row % steps), increment, base);
    const int lane = threadIdx.x;
    __shared__ float sums[BLOCK/32];
    float vals[K/BLOCK], norm = 0.0f;
    #pragma unroll
    for (int k = 0; k < K/BLOCK; ++k) {
        const float p = (lane + k*BLOCK) * speed;
        const int i = int(p);
        const float a = x[i], b = x[i+1];
        vals[k] = fmaf(p-i, b-a, a);
        norm = fmaf(vals[k], vals[k], norm);
    }
    norm = warpSum(norm);
    if ((lane & 31) == 0) sums[lane >> 5] = norm;
    __syncthreads();
    if (lane < 32) {
        float total = warpSum(lane < BLOCK/32 ? sums[lane] : 0.f);
        if (lane == 0) sums[0] = total > 1.e-35f ? rsqrtf(total) : 0.f;
    }
    __syncthreads();
    const float gain = sums[0];
    #pragma unroll
    for (int k = 0; k < K/BLOCK; ++k)
        dst[blockIdx.x*K + lane + k*BLOCK] = __float2half_rn(vals[k]*gain);
}

__global__ void collect(const float* corr, int ns, int firstSource, int firstTemplate,
                        int firstVariant, int steps, float floor, Hit* out, int cap,
                        unsigned long long* count) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= ns) return;
    float value = corr[blockIdx.y * ns + i];
    if (value > floor) {
        unsigned long long index = atomicAdd(count, 1ull);
        if (index < static_cast<unsigned long long>(cap)) {
            int r = firstVariant + blockIdx.y;
            out[index] = {firstSource+i, firstTemplate+r/steps, r%steps, value};
        }
    }
}

struct Resources {
    cublasHandle_t handle = nullptr;
    float *src=nullptr, *bank=nullptr, *corr=nullptr;
    __half *a=nullptr, *b=nullptr;
    Hit *hits=nullptr;
    unsigned long long *count=nullptr;
    ~Resources() {
        if (handle) cublasDestroy(handle);
        cudaFree(src); cudaFree(bank); cudaFree(corr); cudaFree(a);
        cudaFree(b); cudaFree(hits); cudaFree(count);
    }
};
#define CHECK(call) do { int code = int(call); if (code) return -(10000*__LINE__+code); } while (0)

// Return the full count even if cap is smaller. Up to cap hits are copied.
// Ordering is unspecified. A negative result means invalid input or a CUDA error.
extern "C" __declspec(dllexport) int pitchScan(
    const float* sourceRows, int ns, const float* templates, int nt, int steps,
    float minSpeed, float increment, float threshold, Hit* out, int cap) {
    if (ns<0 || nt<0 || steps<=0 || cap<0 || (cap && !out)) return -1;
    if (!ns || !nt) return 0;
    if (!sourceRows || !templates || !std::isfinite(threshold)) return -2;
    const float last = std::fma(float(steps-1), increment, minSpeed);
    // 1023 * 1.5 = 1534.5, leaving both samples for linear interpolation.
    if (!(minSpeed>0 && minSpeed<=1.5f && last>0 && last<=1.5f)
        || !std::isfinite(increment) || steps > INT_MAX/TEMPLATES) return -3;
    Resources m;
    CHECK(cublasCreate(&m.handle));
    const int srcSize = std::min(ns,SOURCES), tplSize = std::min(nt,TEMPLATES);
    const bool flush = cap > MAX_HITS;
    const int rows = std::min(tplSize*steps, flush ? std::min(MAX_HITS/srcSize,VARIANTS) : VARIANTS);
    const int capacity = std::min(cap,MAX_HITS);
    // Maximum device allocations: 384 MiB scores, 100 MiB inputs and 128 MiB hits.
    CHECK(cudaMalloc(&m.src, srcSize*K*sizeof(float)));
    CHECK(cudaMalloc(&m.a, srcSize*K*sizeof(__half)));
    CHECK(cudaMalloc(&m.bank, tplSize*RAW*sizeof(float)));
    CHECK(cudaMalloc(&m.b, rows*K*sizeof(__half)));
    CHECK(cudaMalloc(&m.corr, srcSize*rows*sizeof(float)));
    if (capacity) CHECK(cudaMalloc(&m.hits, capacity*sizeof(Hit)));
    CHECK(cudaMalloc(&m.count, sizeof(*m.count)));
    CHECK(cudaMemset(m.count, 0, sizeof(*m.count)));
    const float one=1.f, zero=0.f;
    unsigned long long total=0;
    auto download = [&]() -> int {
        unsigned long long found=0;
        CHECK(cudaMemcpy(&found, m.count, sizeof(found), cudaMemcpyDeviceToHost));
        int copy = int(std::min(found, (unsigned long long)(cap-std::min(total,(unsigned long long)cap))));
        if (copy) CHECK(cudaMemcpy(out+total, m.hits, copy*sizeof(Hit), cudaMemcpyDeviceToHost));
        total += found;
        if (total > INT_MAX) return -4;
        if (flush) CHECK(cudaMemset(m.count,0,sizeof(*m.count)));
        return 0;
    };
    for (int s=0; s<ns;) {
        int n=std::min(ns-s,srcSize);
        CHECK(cudaMemcpy(m.src,sourceRows+size_t(s)*K,n*K*sizeof(float),cudaMemcpyHostToDevice));
        packSource<<<(n*K+BLOCK-1)/BLOCK,BLOCK>>>(m.src,m.a,n*K);
        CHECK(cudaGetLastError());
        for (int t=0; t<nt;) {
            int q=std::min(nt-t,tplSize);
            CHECK(cudaMemcpy(m.bank,templates+size_t(t)*RAW,q*RAW*sizeof(float),cudaMemcpyHostToDevice));
            for (int v=0; v<q*steps;) {
                int b=std::min(rows,q*steps-v);
                interpolate<<<b,BLOCK>>>(m.bank,m.b,v,steps,minSpeed,increment);
                CHECK(cudaGetLastError());
                // cuBLAS reads row-major inputs as column-major K by n and K by b.
                CHECK(cublasGemmEx(m.handle,CUBLAS_OP_T,CUBLAS_OP_N,n,b,K,&one,
                    m.a,CUDA_R_16F,K,m.b,CUDA_R_16F,K,&zero,m.corr,CUDA_R_32F,n,
                    CUBLAS_COMPUTE_32F,CUBLAS_GEMM_DEFAULT_TENSOR_OP));
                collect<<<dim3((n+BLOCK-1)/BLOCK,b),BLOCK>>>(
                    m.corr,n,s,t,v,steps,threshold,m.hits,capacity,m.count);
                CHECK(cudaGetLastError());
                if (flush) { int rc=download(); if(rc) return rc; }
                v+=b;
            }
            t+=q;
        }
        s+=n;
    }
    if (!flush) { int rc=download(); if(rc) return rc; }
    return int(total);
}
