#pragma once
#include "math_kernels.h"
struct Layer {float *qkv,*o,*gate,*up,*down,*g1,*g2,*k,*v;};
int main(int argc,char **argv){try{
    Options a(argc,argv);int s=128,h=256,heads=4,ff=1024,layers=1,steps=8;
    if(a.profile=="medium"){s=512;h=512;heads=8;ff=2048;layers=2;steps=32;}
    if(a.profile=="large"){s=1024;h=1024;heads=16;ff=4096;layers=4;steps=128;}
    if(a.reference.empty())throw std::runtime_error("--reference required (independent CPU files)");
    int cap=s+steps;Device rt;Checks checks(a.out);std::vector<Layer> ls;
    auto load=[&](std::string name,size_t count){std::vector<float> v=read_floats(a.reference+"/"+name+".f32",count);return rt.buffer<float>(count,v.data());};
    for(int l=0;l<layers;++l){std::string p="layer"+std::to_string(l)+"-";Layer w;
        w.qkv=load(p+"qkv",h*3*h);w.o=load(p+"o",h*h);w.gate=load(p+"gate",h*ff);w.up=load(p+"up",h*ff);w.down=load(p+"down",ff*h);w.g1=load(p+"g1",h);w.g2=load(p+"g2",h);
        std::vector<float> zero((size_t)cap*h,0);w.k=rt.buffer<float>(zero.size(),zero.data());w.v=rt.buffer<float>(zero.size(),zero.data());ls.push_back(w);
    }
    float *x=load("input",s*h),*norm=rt.buffer<float>(s*h),*qkv=rt.buffer<float>(s*3*h),*q=rt.buffer<float>(s*h),*p=rt.buffer<float>((size_t)heads*s*cap),*att=rt.buffer<float>(s*h),*proj=rt.buffer<float>(s*h),*gate=rt.buffer<float>(s*ff),*up=rt.buffer<float>(s*ff),*activation=rt.buffer<float>(s*ff);
    std::vector<float> decode_input=read_floats(a.reference+"/decode-input.f32",steps*h),decoded;
    auto check=[&](std::string name,const float *ptr,size_t count){checks.compare(name,read_floats(a.reference+"/"+name+".f32",count),rt.read(ptr,count),2e-4,2e-4);};
    std::ofstream cachecsv((a.out+"/kv_cache_checks.csv").c_str());cachecsv<<"step,layer,valid_length,capacity,verified\n";
    std::ofstream layercsv((a.out+"/layer_summary.csv").c_str());layercsv<<"phase,step,layer,rows,kernel_launches\n";
    event("transformer","compute_started",0,steps+1);
    for(int step=-1;step<steps;++step){int rows=step<0?s:1,start=step<0?0:s+step,length=start+rows;
        if(step>=0)rt.upload(x,decode_input.data()+step*h,h);
        for(int l=0;l<layers;++l){Layer &w=ls[l];std::string tag=(step<0?"prefill":"decode"+std::to_string(step))+"-L"+std::to_string(l)+"-";
            normalize(rt,x,w.g1,norm,rows,h);if(a.profile=="smoke")check(tag+"norm1",norm,rows*h);
            gemm(rt,norm,w.qkv,qkv,rows,3*h,h);if(a.profile=="smoke")check(tag+"qkv",qkv,rows*3*h);
            LAUNCH(rt,cache_rope,rows*h/2,qkv,q,w.k,w.v,rows,h,heads,cap,start);
            if(a.profile=="smoke"){check(tag+"cache-k",w.k,(size_t)cap*h);check(tag+"cache-v",w.v,(size_t)cap*h);}
            LAUNCH(rt,scores,heads*rows*length,q,w.k,p,rows,h,heads,cap,start,length);
            softmax(rt,p,heads*rows,length);
            if(a.profile=="smoke")check(tag+"prob",p,heads*rows*length);
            if(step<0&&l==layers-1){auto head=rt.read(p,(size_t)s*s);save_floats(a.out+"/attention_head0.f32",head);}
            LAUNCH(rt,attend,rows*h,p,w.v,att,rows,h,heads,cap,length);
            if(a.profile=="smoke")check(tag+"attention",att,rows*h);
            gemm(rt,att,w.o,proj,rows,h,h);LAUNCH(rt,residual,rows*h,x,proj,rows*h);
            normalize(rt,x,w.g2,norm,rows,h);if(a.profile=="smoke")check(tag+"norm2",norm,rows*h);
            gemm(rt,norm,w.gate,gate,rows,ff,h);gemm(rt,norm,w.up,up,rows,ff,h);
            LAUNCH(rt,swiglu,rows*ff,gate,up,activation,rows*ff);if(a.profile=="smoke")check(tag+"swiglu",activation,rows*ff);
            gemm(rt,activation,w.down,proj,rows,h,ff);LAUNCH(rt,residual,rows*h,x,proj,rows*h);
            if(a.profile=="smoke")check(tag+"output",x,rows*h);
            layercsv<<(step<0?"prefill":"decode")<<','<<step<<','<<l<<','<<rows<<','<<rt.launches<<'\n';layercsv.flush();
            event("transformer",step<0?"prefill_layer_submitted":"decode_layer_submitted",step<0?l+1:step*layers+l+1,step<0?layers:steps*layers);
        }
        if(step<0){auto v=rt.read(x,s*h);save_floats(a.out+"/prefill.f32",v);checks.compare("prefill",read_floats(a.reference+"/prefill.f32",s*h),v,2e-4,2e-4);}
        else {auto v=rt.read(x,h);decoded.insert(decoded.end(),v.begin(),v.end());}
        event("transformer","step_sync_completed",step+2,steps+1);
        for(int l=0;l<layers;++l)cachecsv<<step<<','<<l<<','<<length<<','<<cap<<",final full cache comparison\n";
    }
    checks.compare("decode-all-steps",read_floats(a.reference+"/decode.f32",steps*h),decoded,2e-4,2e-4);save_floats(a.out+"/decode.f32",decoded);
    for(int l=0;l<layers;++l){for(int v=0;v<2;++v){std::string name="cache-L"+std::to_string(l)+(v?"-v":"-k");auto actual=rt.read(v?ls[l].v:ls[l].k,(size_t)cap*h);checks.compare(name,read_floats(a.reference+"/"+name+".f32",(size_t)cap*h),actual,2e-4,2e-4);save_floats(a.out+"/"+name+".f32",actual);}}
    event("transformer","compute_sync_completed",steps+1,steps+1);
    int launches=rt.launches;rt.finish();
    std::ofstream shapes((a.out+"/tensor_shapes.json").c_str());shapes<<"{\"sequence\":"<<s<<",\"hidden\":"<<h<<",\"heads\":"<<heads<<",\"intermediate\":"<<ff<<",\"layers\":"<<layers<<",\"decode\":"<<steps<<",\"cacheLayout\":\"heads,capacity,head_dim\",\"cacheCapacity\":"<<cap<<"}\n";
    summary(a.out,"transformer",checks,launches,a.profile);std::puts("资源释放 / Resources freed; 同步完成 / Synchronization completed");event("transformer","run_end",1,1);return checks.mismatch?1:0;
}catch(const std::exception &e){std::fprintf(stderr,"FAIL 计算失败 / Computation failed: %s\n",e.what());return 1;}}
