#include <cuda_runtime.h>
#include <cufft.h>
#include <cmath>
// One overlap-save tile yields 12288 valid lags. Templates are energy-normalized.
constexpr int N=16384, F=N/2+1, STEP=12288, ROWS=512;
__global__ void products(const float2* in,const float2* t,float2* out,int first,int total,int nt){
    int j=blockIdx.y*blockDim.x+threadIdx.x;
    int row=first+blockIdx.x;
    if(j>=F || row>=total) return;
    float2 a=in[(row/nt)*F+j], b=t[(row%nt)*F+j];
    out[blockIdx.x*F+j]=make_float2(a.x*b.x+a.y*b.y,a.y*b.x-a.x*b.y);
}
struct Peak {int id, pos; float score;};
__global__ void maxima(const float* cc,const float* energy,const int* sizes,
                       int first,int total,int nt, int nsrc, Peak* dst,int cap,int* count,float floor_){
    int row=first+blockIdx.x;
    if(row>=total) return;
    int id=row%nt, tile=row/nt, k=threadIdx.x, p=blockIdx.y*256+k;
    int len=sizes[id];
    const float* a=cc+blockIdx.x*N;
    const float* e=energy+tile*(N+1);
    float v=a[p];
    float level=fmaxf(floor_,6.15f*rsqrtf((float)len));
    float denom=fmaxf(e[p+len]-e[p],len*0.000001f);
    if(v>0 && v*v>=denom*level*level*(float(N)*N)
       && (p==0||v>a[p-1]) && (p==STEP-1||v>=a[p+1]) && p+tile*STEP<nsrc){
        int ix=atomicAdd(count,1);
        if(ix<cap) dst[ix]={id,p+tile*STEP,v*rsqrtf(denom)/N};
    }
}
struct Buffers {
    cufftHandle plan=0;
    float2 *s=nullptr,*t=nullptr,*prod=nullptr;
    float *cc=nullptr,*en=nullptr;
    int *lens=nullptr,*count=nullptr;
    Peak *dst=nullptr;
    ~Buffers(){if(plan)cufftDestroy(plan);cudaFree(s);cudaFree(t);cudaFree(prod);cudaFree(cc);
       cudaFree(en);cudaFree(lens);cudaFree(count);cudaFree(dst);}
};
#define TRY(expr) do{int r=int(expr); if(r!=0)return -(10000*__LINE__+r);}while(0)
#define UP(dev,host,size) TRY(cudaMalloc(&dev,size)); TRY(cudaMemcpy(dev,host,size,cudaMemcpyHostToDevice))
extern "C" __declspec(dllexport) int scan(const float2* s,const float* e,const float2* t,const int* sizes,
                     int ns,int nt,int nsrc,Peak* dst,int cap,float level){
    Buffers m;
    UP(m.s,s,ns*F*sizeof(float2));
    UP(m.en,e,ns*(N+1)*sizeof(float));
    UP(m.t,t,nt*F*sizeof(float2));
    UP(m.lens,sizes,nt*sizeof(int));
    TRY(cudaMalloc(&m.prod,ROWS*F*sizeof(float2)));
    TRY(cudaMalloc(&m.cc,ROWS*N*sizeof(float)));
    TRY(cudaMalloc(&m.dst,cap*sizeof(Peak)));
    TRY(cudaMalloc(&m.count,sizeof(int)));
    TRY(cudaMemset(m.count,0,sizeof(int)));
    TRY(cufftPlan1d(&m.plan,N,CUFFT_C2R,ROWS));
    for(int i=0;i<ns*nt;i+=ROWS){
        products<<<dim3(ROWS,(F+255)/256),256>>>(m.s,m.t,m.prod,i,ns*nt,nt);
        TRY(cudaGetLastError());
        TRY(cufftExecC2R(m.plan,m.prod,m.cc));
        maxima<<<dim3(ROWS,STEP/256),256>>>(m.cc,m.en,m.lens,i,ns*nt,nt,nsrc,m.dst,cap,m.count,level);
        TRY(cudaGetLastError());
    }
    int found=0;
    TRY(cudaMemcpy(&found,m.count,sizeof(int),cudaMemcpyDeviceToHost));
    if(found>0 && found<=cap)TRY(cudaMemcpy(dst,m.dst,found*sizeof(Peak),cudaMemcpyDeviceToHost));
    return found;
}
