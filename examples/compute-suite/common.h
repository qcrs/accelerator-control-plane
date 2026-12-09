#pragma once
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>
#include <time.h>

static void observation_hold(){
    const char *value=std::getenv("DEMO_OBSERVATION_HOLD_SECONDS");
    if(value){int seconds=std::atoi(value);if(seconds>0){
        std::printf("[INFO] Kernel 已同步 / Kernel synchronized; 会话观察持有 / Session observation hold: %ds (not continuous device computation)\n",seconds);std::fflush(stdout);
        struct timespec duration={seconds,0};nanosleep(&duration,NULL);
    }}
}

#if defined(DEMO_MLU)
#include <bang.h>
#include <cnrt.h>
#define KERNEL __mlu_entry__
#define EACH(i,n) for(int i=taskId;i<(n);i+=taskDim)
#define API(call) do { cnrtRet_t rc=(call); if(rc!=cnrtSuccess) throw std::runtime_error(std::string(#call)+":"+std::to_string((int)rc)); } while(0)
#elif defined(DEMO_COREX)
#include <cuda_runtime.h>
#define KERNEL __global__
#define EACH(i,n) for(int i=blockIdx.x*blockDim.x+threadIdx.x;i<(n);i+=blockDim.x*gridDim.x)
#define API(call) do { cudaError_t rc=(call); if(rc!=cudaSuccess) throw std::runtime_error(std::string(#call)+":"+cudaGetErrorString(rc)); } while(0)
#endif

#if defined(DEMO_MLU) || defined(DEMO_COREX)
struct Runtime {
    std::vector<void*> allocations;
    int launches=0;
#if defined(DEMO_MLU)
    cnrtQueue_t queue=NULL;
    Runtime(){API(cnrtQueueCreate(&queue));}
#else
    cudaStream_t queue=NULL;
    Runtime(){API(cudaStreamCreateWithFlags(&queue,cudaStreamNonBlocking));}
#endif
    template<class T> T *buffer(size_t n,const std::vector<T> *data=NULL){
        void *p=NULL;
#if defined(DEMO_MLU)
        API(cnrtMalloc(&p,n*sizeof(T)));
#else
        API(cudaMalloc(&p,n*sizeof(T)));
#endif
        allocations.push_back(p);
        std::vector<T> initial(n,std::numeric_limits<T>::quiet_NaN());
        const void *src=data ? data->data() : initial.data();
#if defined(DEMO_MLU)
        API(cnrtMemcpy(p,const_cast<void*>(src),n*sizeof(T),cnrtMemcpyHostToDev));
#else
        API(cudaMemcpy(p,src,n*sizeof(T),cudaMemcpyHostToDevice));
#endif
        return static_cast<T*>(p);
    }
    void sync(){
#if defined(DEMO_MLU)
        API(cnrtGetLastError()); API(cnrtQueueSync(queue));
#else
        API(cudaGetLastError()); API(cudaStreamSynchronize(queue));
#endif
    }
    template<class T> std::vector<T> read(const T *p,size_t n){
        sync(); std::vector<T> out(n);
#if defined(DEMO_MLU)
        API(cnrtMemcpy(out.data(),const_cast<T*>(p),n*sizeof(T),cnrtMemcpyDevToHost));
#else
        API(cudaMemcpy(out.data(),p,n*sizeof(T),cudaMemcpyDeviceToHost));
#endif
        return out;
    }
    void finish(){
        sync();
        observation_hold();
        while(!allocations.empty()){
#if defined(DEMO_MLU)
            API(cnrtFree(allocations.back()));
#else
            API(cudaFree(allocations.back()));
#endif
            allocations.pop_back();
        }
#if defined(DEMO_MLU)
        API(cnrtQueueDestroy(queue));
#else
        API(cudaStreamDestroy(queue));
#endif
    }
};
#if defined(DEMO_MLU)
#define LAUNCH(rt,fn,count,...) do { cnrtDim3_t grid={4,1,1}; fn<<<grid,cnrtFuncTypeBlock,(rt).queue>>>(__VA_ARGS__); API(cnrtGetLastError()); ++(rt).launches; } while(0)
#else
#define LAUNCH(rt,fn,count,...) do { fn<<<((count)+127)/128,128,0,(rt).queue>>>(__VA_ARGS__); API(cudaGetLastError()); ++(rt).launches; } while(0)
#endif
#endif

struct Checks {
    size_t elements=0,mismatch=0;
    double maximum=0;
    std::ofstream csv;
    explicit Checks(const std::string &out):csv((out+"/stage_checks.csv").c_str()){
        if(!csv) throw std::runtime_error("cannot open stage_checks.csv");
        csv<<"stage,elements,max_abs_error,mismatch\n";
    }
    void compare(const std::string &name,const std::vector<float>& ref,
                 const std::vector<float>& got,double atol=1e-4,double rtol=1e-4){
        if(ref.size()!=got.size())throw std::runtime_error(name+": shape mismatch");
        double error=0;size_t bad=0;
        for(size_t i=0;i<ref.size();++i){
            double e=std::fabs((double)ref[i]-got[i]);
            if(!std::isfinite(ref[i])||!std::isfinite(got[i]))e=std::numeric_limits<double>::infinity();
            if(e>error)error=e;
            bad+=e>atol+rtol*std::fabs((double)ref[i]);
        }
        elements+=ref.size();mismatch+=bad;if(error>maximum)maximum=error;
        csv<<name<<','<<ref.size()<<','<<error<<','<<bad<<'\n';csv.flush();
        std::printf("STAGE=%s ELEMENTS=%zu MAX_ABS_ERROR=%.9g MISMATCH=%zu\n",name.c_str(),ref.size(),error,bad);
        std::fflush(stdout);
    }
};

static int positive(const char *text,int maximum){
    char *end=NULL;long n=std::strtol(text,&end,10);
    if(!text[0]||*end||n<1||n>maximum)throw std::runtime_error("invalid positive dimension");
    return (int)n;
}
static unsigned next_random(unsigned &state){state^=state<<13;state^=state>>17;state^=state<<5;return state;}
static std::vector<float> values(size_t n,unsigned &state,float scale=1){
    std::vector<float> out(n);
    for(size_t i=0;i<n;++i)out[i]=((int)(next_random(state)%2049)-1024)/1024.0f*scale;
    return out;
}
static void save_floats(const std::string &path,const std::vector<float>& data){
    std::ofstream f(path.c_str(),std::ios::binary);
    if(!f)throw std::runtime_error("cannot write "+path);
    f.write(reinterpret_cast<const char*>(data.data()),data.size()*sizeof(float));
    if(!f)throw std::runtime_error("failed writing "+path);
}
static void gray_image(const std::string &path,const std::vector<float>& data,int w,int h,float scale=1){
    std::ofstream f(path.c_str(),std::ios::binary);
    if(!f)throw std::runtime_error("cannot write "+path);
    f<<"P5\n"<<w<<' '<<h<<"\n255\n";
    for(size_t i=0;i<data.size();++i){
        unsigned char v=(unsigned char)std::max<float>(0,std::min<float>(255,data[i]*scale));
        f.write(reinterpret_cast<const char*>(&v),1);
    }
}
static const char *backend_name(){
#if defined(DEMO_MLU)
    return "MLU";
#elif defined(DEMO_COREX)
    return "COREX";
#else
    return "CPU_REFERENCE_ONLY";
#endif
}
static void summary(const std::string &out,const char *workload,const Checks &c,int launches,
                    const std::string &dimensions){
    std::ofstream f((out+"/metrics.json").c_str());
    if(!f)throw std::runtime_error("cannot write metrics.json");
    f<<"{\"workload\":\""<<workload<<"\",\"backend\":\""<<backend_name()
     <<"\",\"checkedElements\":"<<c.elements<<",\"mismatch\":"<<c.mismatch
     <<",\"maxAbsError\":";
    if(std::isfinite(c.maximum))f<<c.maximum;else f<<"null";
    f<<",\"kernelLaunches\":"<<launches
     <<",\"dimensions\":\""<<dimensions<<"\",\"result\":\""<<(c.mismatch?"FAIL":"PASS")<<"\"}\n";
    std::printf("WORKLOAD=%s\nBACKEND=%s\nDIMENSIONS=%s\nCHECKED_ELEMENTS=%zu\nMISMATCH=%zu\nMAX_ABS_ERROR=%.9g\nKERNELS=%d\nRESULT=%s\n",
                workload,backend_name(),dimensions.c_str(),c.elements,c.mismatch,c.maximum,launches,c.mismatch?"FAIL":"PASS");
}
