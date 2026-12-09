#pragma once
#include "device.h"
#include <unistd.h>
KERNEL void hold_add(const float *a,float *b,int n){EACH(i,n)b[i]=a[i]+1;}
int main(int argc,char **argv){try{
    Options a(argc,argv);Device rt;auto input=data_values(8,42);float *x=rt.buffer<float>(8,input.data()),*y=rt.buffer<float>(8);
    LAUNCH(rt,hold_add,8,x,y,8);auto got=rt.read(y,8);for(int i=0;i<8;++i)if(got[i]!=input[i]+1)throw std::runtime_error("hold kernel numerical mismatch");
    std::puts("HOLD_NUMERICAL=PASS elements=8\n[INFO] 会话持有测试 / Session Hold; kernel completed; this wait is not GPU computation");std::fflush(stdout);
    int seconds=std::getenv("DEMO_HOLD_SECONDS")?std::atoi(std::getenv("DEMO_HOLD_SECONDS")):60;
    auto deadline=std::chrono::steady_clock::now()+std::chrono::seconds(seconds);
    while(std::chrono::steady_clock::now()<deadline&&access((a.out+"/release").c_str(),F_OK)!=0)usleep(100000);
    rt.finish();std::ofstream m((a.out+"/metrics.json").c_str());m<<"{\"workload\":\"session_hold\",\"checkedElements\":8,\"mismatch\":0,\"kernelLaunches\":1,\"result\":\"PASS\"}\n";
    std::puts("HOLD_CLOSED=YES\nRESULT=PASS");return 0;
}catch(const std::exception &e){std::fprintf(stderr,"FAIL %s\n",e.what());return 1;}}
