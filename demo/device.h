#pragma once
#include "../examples/compute-suite/common.h"
#include <cstring>
#include <sstream>

// Large inputs use bounded copies through the existing public API.
struct Device {
    std::vector<void*> allocations;
    int launches=0;
#if defined(DEMO_MLU)
    cnrtQueue_t queue=NULL;
    Device(){API(cnrtQueueCreate(&queue));}
#else
    cudaStream_t queue=NULL;
    Device(){API(cudaStreamCreateWithFlags(&queue,cudaStreamNonBlocking));}
#endif
    template<class T> void upload(T *dst,const T *src,size_t n){
        const size_t chunk=2097152; // 8 MiB; both existing protocols allow 64 MiB.
        for(size_t i=0;i<n;i+=chunk){size_t count=std::min(chunk,n-i);
#if defined(DEMO_MLU)
            API(cnrtMemcpy(dst+i,const_cast<T*>(src+i),count*sizeof(T),cnrtMemcpyHostToDev));
#else
            API(cudaMemcpyAsync(dst+i,src+i,count*sizeof(T),cudaMemcpyHostToDevice,queue));
#endif
        }
#if !defined(DEMO_MLU)
        // Source storage remains alive until all uploads on this stream finish.
        API(cudaStreamSynchronize(queue));
#endif
    }
    template<class T> T *buffer(size_t n,const T *src=NULL){
        void *p=NULL;
#if defined(DEMO_MLU)
        API(cnrtMalloc(&p,n*sizeof(T)));
#else
        API(cudaMalloc(&p,n*sizeof(T)));
#endif
        allocations.push_back(p);if(src)upload((T*)p,src,n);return (T*)p;
    }
    void sync(){
#if defined(DEMO_MLU)
        API(cnrtGetLastError());API(cnrtQueueSync(queue));
#else
        API(cudaGetLastError());API(cudaStreamSynchronize(queue));
#endif
    }
    template<class T> std::vector<T> read(const T *p,size_t n){
        sync();std::vector<T> out(n);const size_t chunk=2097152;
        for(size_t i=0;i<n;i+=chunk){size_t count=std::min(chunk,n-i);
#if defined(DEMO_MLU)
            API(cnrtMemcpy(out.data()+i,const_cast<T*>(p+i),count*sizeof(T),cnrtMemcpyDevToHost));
#else
            API(cudaMemcpy(out.data()+i,p+i,count*sizeof(T),cudaMemcpyDeviceToHost));
#endif
        }return out;
    }
    void finish(){sync();observation_hold();for(void *p:allocations){
#if defined(DEMO_MLU)
        API(cnrtFree(p));
#else
        API(cudaFree(p));
#endif
        }allocations.clear();
#if defined(DEMO_MLU)
        API(cnrtQueueDestroy(queue));
#else
        API(cudaStreamDestroy(queue));
#endif
    }
};
#undef LAUNCH
#if defined(DEMO_MLU)
#define LAUNCH(rt,fn,count,...) do { cnrtDim3_t grid={(unsigned)std::min(64,std::max(1,(int)(count))),1,1};fn<<<grid,cnrtFuncTypeBlock,(rt).queue>>>(__VA_ARGS__);API(cnrtGetLastError());++(rt).launches;} while(0)
#else
#define LAUNCH(rt,fn,count,...) do {fn<<<std::min(65535,((count)+127)/128),128,0,(rt).queue>>>(__VA_ARGS__);API(cudaGetLastError());++(rt).launches;}while(0)
#endif
static float deterministic(unsigned i,unsigned seed,float scale=1){
    unsigned v=i+seed*747796405u;v=(v^(v>>16))*2246822519u;v=(v^(v>>13))*3266489917u;v^=v>>16;
    return ((int)(v%2049)-1024)*(scale/1024.0f);
}
static std::vector<float> data_values(size_t n,unsigned seed,float scale=1){
    std::vector<float> v(n);for(size_t i=0;i<n;++i)v[i]=deterministic((unsigned)i,seed,scale);return v;
}
static void event(const char *experiment,const char *stage,int completed,int total){
    const char *id=std::getenv("DEMO_RUN_ID");
    double now=std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
    std::printf("DEMO_EVENT {\"schemaVersion\":1,\"runId\":\"%s\",\"backend\":\"%s\",\"experiment\":\"%s\",\"stage\":\"%s\",\"completed\":%d,\"total\":%d,\"timestamp\":%.6f}\n",id?id:"native",backend_name(),experiment,stage,completed,total,now);std::fflush(stdout);
}
static std::vector<float> read_floats(const std::string &path,size_t n){
    std::ifstream f(path.c_str(),std::ios::binary);std::vector<float> v(n);
    f.read((char*)v.data(),n*sizeof(float));if(!f||f.peek()!=EOF)throw std::runtime_error("reference shape: "+path);return v;
}
struct Options {
    std::string profile="smoke",out,reference;unsigned seed=42;int hold=0,clusters=0;
    Options(int argc,char **argv){for(int i=1;i<argc;++i){std::string k=argv[i];if(++i==argc)throw std::runtime_error("missing option value");
        if(k=="--profile")profile=argv[i];else if(k=="--out")out=argv[i];else if(k=="--reference")reference=argv[i];
        else if(k=="--seed")seed=positive(argv[i],1000000);else if(k=="--clusters")clusters=positive(argv[i],256);else if(k=="--hold")hold=positive(argv[i],3600);else throw std::runtime_error("unknown option: "+k);
        }if(out.empty())throw std::runtime_error("--out required");if(profile!="smoke"&&profile!="medium"&&profile!="large")throw std::runtime_error("unknown profile");}
};
