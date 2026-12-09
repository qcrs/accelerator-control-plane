#pragma once
#include "device.h"
const int TILE=256;
KERNEL void feature_partials(const float *x,float *partial,int n,int d,int groups){
    EACH(i,groups*d){int group=i/d,feature=i%d,begin=group*TILE,end=begin+TILE;if(end>n)end=n;
        float sum=0,sq=0;
#if defined(DEMO_MLU)
        __nram__ float v[TILE],v2[TILE];int len=end-begin;for(int j=0;j<TILE;++j)v[j]=0;
        __memcpy(v,x+(size_t)feature*n+begin,len*4,GDRAM2NRAM);__bang_mul(v2,v,v,TILE);for(int j=0;j<len;++j){sum+=v[j];sq+=v2[j];}
#else
        for(int j=begin;j<end;++j){float v=x[(size_t)feature*n+j];sum+=v;sq+=v*v;}
#endif
        partial[i*2]=sum;partial[i*2+1]=sq;
    }
}
KERNEL void feature_stats(const float *partial,float *stats,int n,int d,int groups){
    EACH(feature,d){float sum=0,sq=0;for(int g=0;g<groups;++g){sum+=partial[(g*d+feature)*2];sq+=partial[(g*d+feature)*2+1];}
        float mean=sum/n,var=sq/n-mean*mean;stats[feature*2]=mean;stats[feature*2+1]=var>1e-8f?1/sqrtf(var):0;}
}
KERNEL void standardize(float *x,const float *stats,int n,int d){
#if defined(DEMO_MLU)
    __nram__ float v[TILE];int groups=(n+TILE-1)/TILE;
    EACH(i,groups*d){int f=i/groups,start=(i%groups)*TILE,len=n-start;if(len>TILE)len=TILE;
        __memcpy(v,x+(size_t)f*n+start,len*4,GDRAM2NRAM);__bang_sub_scalar(v,v,stats[f*2],TILE);__bang_mul_scalar(v,v,stats[f*2+1],TILE);__memcpy(x+(size_t)f*n+start,v,len*4,NRAM2GDRAM);}
#else
    EACH(i,n*d){int f=i/n;x[i]=(x[i]-stats[f*2])*stats[f*2+1];}
#endif
}
KERNEL void initial_centers(const float *x,float *centers,int n,int d,int k){EACH(i,k*d)centers[i]=x[(size_t)(i%d)*n+i/d];}
KERNEL void assign_points(const float *x,const float *centers,int *labels,float *distance,int n,int d,int k){
#if defined(DEMO_MLU)
    __nram__ float v[32*TILE],diff[TILE],dist[TILE],best[TILE],c[256*32];__nram__ int lab[TILE];
    __memcpy(c,centers,k*d*4,GDRAM2NRAM);
    EACH(tile,(n+TILE-1)/TILE){int begin=tile*TILE,len=n-begin;if(len>TILE)len=TILE;
        for(int f=0;f<d;++f)__memcpy(v+f*TILE,x+(size_t)f*n+begin,len*4,GDRAM2NRAM);
        for(int j=0;j<TILE;++j){best[j]=3.402823466e38f;lab[j]=0;}
        for(int cl=0;cl<k;++cl){for(int j=0;j<TILE;++j)dist[j]=0;
            for(int f=0;f<d;++f){__bang_sub_scalar(diff,v+f*TILE,c[cl*d+f],TILE);__bang_mul(diff,diff,diff,TILE);__bang_add(dist,dist,diff,TILE);}
            for(int j=0;j<len;++j)if(dist[j]<best[j]){best[j]=dist[j];lab[j]=cl;}
        }__memcpy(labels+begin,lab,len*4,NRAM2GDRAM);__memcpy(distance+begin,best,len*4,NRAM2GDRAM);
    }
#else
    EACH(i,n){float best=3.402823466e38f;int label=0;
        for(int c=0;c<k;++c){float sum=0;for(int f=0;f<d;++f){float z=x[(size_t)f*n+i]-centers[c*d+f];sum+=z*z;}if(sum<best){best=sum;label=c;}}
        labels[i]=label;distance[i]=best;}
#endif
}
KERNEL void cluster_partials(const float *x,const int *labels,const float *dist,float *partial,int n,int d,int k,int groups){
#if defined(DEMO_MLU)
    __nram__ float sums[256*33+1],v[TILE];__nram__ int lab[TILE];
    EACH(g,groups){int begin=g*TILE,len=n-begin;if(len>TILE)len=TILE;int stride=k*(d+1)+1;
        for(int j=0;j<stride;++j)sums[j]=0;__memcpy(lab,labels+begin,len*4,GDRAM2NRAM);__memcpy(v,dist+begin,len*4,GDRAM2NRAM);
        for(int j=0;j<len;++j){sums[k*d+lab[j]]+=1;sums[stride-1]+=v[j];}
        for(int f=0;f<d;++f){__memcpy(v,x+(size_t)f*n+begin,len*4,GDRAM2NRAM);for(int j=0;j<len;++j)sums[lab[j]*d+f]+=v[j];}
        __memcpy(partial+(size_t)g*stride,sums,stride*4,NRAM2GDRAM);
    }
#else
    int stride=k*(d+1)+1;
    EACH(i,groups*stride){int g=i/stride,field=i%stride,begin=g*TILE,end=begin+TILE;if(end>n)end=n;float sum=0;
        for(int j=begin;j<end;++j){if(field<k*d){if(labels[j]==field/d)sum+=x[(size_t)(field%d)*n+j];}
            else if(field<k*(d+1))sum+=labels[j]==field-k*d;else sum+=dist[j];}partial[i]=sum;}
#endif
}
KERNEL void update_centers(const float *partial,float *centers,float *monitor,int d,int k,int groups){
    int stride=k*(d+1)+1;
    EACH(field,stride){float sum=0;for(int g=0;g<groups;++g)sum+=partial[(size_t)g*stride+field];
        if(field<k*d){float count=0;for(int g=0;g<groups;++g)count+=partial[(size_t)g*stride+k*d+field/d];float old=centers[field],now=count?sum/count:old;centers[field]=now;monitor[field]=(now-old)*(now-old);}
        else monitor[field]=sum;
    }
}
int main(int argc,char **argv){try{
    Options a(argc,argv);int n=10000,d=8,k=8,iterations=20;
    if(a.profile=="medium"){n=1000000;d=16;k=16;iterations=30;}if(a.profile=="large"){n=5000000;d=32;k=32;iterations=50;}
    if(a.clusters)k=a.clusters;
    std::printf("大规模聚类分析 / Large-scale K-Means: N=%d D=%d K=%d MAX_ITERATIONS=%d SEED=%u\n",n,d,k,iterations,a.seed);
    std::vector<float> input((size_t)n*d);
    for(int f=0;f<d;++f)for(int i=0;i<n;++i){float scale=a.seed==42?0.3f:0.3f+(a.seed%5)*0.2f;
        float noise=deterministic((unsigned)((size_t)f*n+i),a.seed,scale);
        float center=(i%k)*(a.seed==42?6.0f:6.0f+(a.seed%3)*0.2f);
        input[(size_t)f*n+i]=f==0?7.0f:center*(f%2?-1:1)+f*0.125f+noise+((i>k&&i%997==0)?20:0);}
    Device rt;int groups=(n+TILE-1)/TILE,stride=k*(d+1)+1;
    float *x=rt.buffer<float>(input.size(),input.data()),*fp=rt.buffer<float>(groups*d*2),*stats=rt.buffer<float>(d*2),*centers=rt.buffer<float>(k*d),*dist=rt.buffer<float>(n),*partial=rt.buffer<float>((size_t)groups*stride),*monitor=rt.buffer<float>(stride);int *labels=rt.buffer<int>(n);
    input.clear();input.shrink_to_fit();event("kmeans","compute_started",0,iterations);LAUNCH(rt,feature_partials,groups*d,x,fp,n,d,groups);LAUNCH(rt,feature_stats,d,fp,stats,n,d,groups);LAUNCH(rt,standardize,n*d,x,stats,n,d);LAUNCH(rt,initial_centers,k*d,x,centers,n,d,k);
    save_floats(a.out+"/feature_stats.f32",rt.read(stats,d*2));
    std::ofstream convergence((a.out+"/convergence.csv").c_str());convergence<<"iteration,inertia,shift\n";
    bool converged=false;int used=0;double previous=std::numeric_limits<double>::infinity();
    for(int it=0;it<iterations;++it){
        LAUNCH(rt,assign_points,n,x,centers,labels,dist,n,d,k);LAUNCH(rt,cluster_partials,groups*stride,x,labels,dist,partial,n,d,k,groups);LAUNCH(rt,update_centers,stride,partial,centers,monitor,d,k,groups);
        auto m=rt.read(monitor,stride);double shift=0;for(int j=0;j<k*d;++j)shift+=m[j];double inertia=m.back();
        if(!std::isfinite(inertia)||inertia>previous+1e-4*std::max<double>(1.0,previous))throw std::runtime_error("nonfinite/increasing inertia");previous=inertia;used=it+1;
        convergence<<used<<','<<std::setprecision(12)<<inertia<<','<<shift<<'\n';convergence.flush();
        std::printf("迭代 / Iteration %02d 损失 / Inertia %.9g 中心变化 / Shift %.9g\n",used,inertia,shift);event("kmeans","iteration",used,iterations);
        if(shift<=1e-8){converged=true;break;}
    }
    // Labels and distances are recomputed against the final centers.
    LAUNCH(rt,assign_points,n,x,centers,labels,dist,n,d,k);
    auto final_labels=rt.read(labels,n);auto distances=rt.read(dist,n),final_centers=rt.read(centers,k*d);
    event("kmeans","compute_sync_completed",used,used);
    save_floats(a.out+"/distances.f32",distances);save_floats(a.out+"/centroids.f32",final_centers);
    std::ofstream lf((a.out+"/labels.i32").c_str(),std::ios::binary);lf.write((char*)final_labels.data(),n*4);lf.close();
    std::vector<size_t> counts(k,0);double inertia=0;for(int i=0;i<n;++i){if(final_labels[i]<0||final_labels[i]>=k||!std::isfinite(distances[i]))throw std::runtime_error("invalid assignment");++counts[final_labels[i]];inertia+=distances[i];}
    std::ofstream cf((a.out+"/cluster_counts.csv").c_str());cf<<"cluster,count\n";for(int c=0;c<k;++c)cf<<c<<','<<counts[c]<<'\n';
    int launches=rt.launches;rt.finish();std::ofstream metrics((a.out+"/metrics.json").c_str());
    metrics<<"{\"workload\":\"kmeans\",\"backend\":\""<<backend_name()<<"\",\"profile\":\""<<a.profile<<"\",\"samples\":"<<n<<",\"dimensions\":"<<d<<",\"clusters\":"<<k<<",\"maxIterations\":"<<iterations<<",\"iterations\":"<<used<<",\"stopReason\":\""<<(converged?"CONVERGED":"MAX_ITERATIONS")<<"\",\"inertia\":"<<std::setprecision(12)<<inertia<<",\"kernelLaunches\":"<<launches<<",\"assignedSamples\":"<<n<<",\"result\":\"UNVERIFIED\"}\n";
    std::printf("停止原因 / Stop Reason: %s\n已分配样本 / Assigned Samples: %d\nDEVICE_COMPUTATION=COMPLETE\n数值待独立复核 / Awaiting independent verification\n",converged?"CONVERGED":"MAX_ITERATIONS",n);event("kmeans","run_end",1,1);return 0;
}catch(const std::exception &e){std::fprintf(stderr,"FAIL 聚类失败 / K-Means failed: %s\n",e.what());return 1;}}
