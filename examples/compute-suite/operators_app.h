#pragma once
#include "common.h"

#if defined(DEMO_MLU) || defined(DEMO_COREX)
KERNEL void op_normalize(const float *x,const float *gamma,const float *beta,float *out,
                         int rows,int width,int layer_norm){
    EACH(row,rows){
        float mean=0,total=0;
        if(layer_norm){for(int col=0;col<width;++col)mean+=x[row*width+col];mean/=width;}
        for(int col=0;col<width;++col){float v=x[row*width+col]-mean;total+=v*v;}
        float inverse=1.0f/sqrtf(total/width+1e-5f);
        for(int col=0;col<width;++col)out[row*width+col]=(x[row*width+col]-mean)*inverse*gamma[col]+(layer_norm?beta[col]:0);
    }
}
KERNEL void op_silu(const float *x,float *y,int count){
    EACH(i,count){float v=x[i];y[i]=v/(1.0f+expf(-v));}
}
KERNEL void op_gemm(const float *a,const float *b,float *c,int m,int n,int k){
    EACH(i,m*n){
        int row=i/n,col=i%n;float sum=0;
        for(int inner=0;inner<k;++inner)sum+=a[row*k+inner]*b[inner*n+col];
        c[i]=sum;
    }
}
KERNEL void op_swiglu(const float *gate_up,float *out,int rows,int hidden){
    EACH(i,rows*hidden){
        int row=i/hidden,col=i%hidden;float gate=gate_up[row*2*hidden+col];
        out[i]=(gate/(1.0f+expf(-gate)))*gate_up[row*2*hidden+hidden+col];
    }
}
KERNEL void op_rope(const float *input,const float *cosine,const float *sine,float *output,
                    int groups,int seq,int width){
    EACH(i,groups*seq*(width/2)){
        int pair=i%(width/2),position=(i/(width/2))%seq;
        float a=input[2*i],b=input[2*i+1],c=cosine[position*(width/2)+pair],s=sine[position*(width/2)+pair];
        output[2*i]=a*c-b*s;output[2*i+1]=a*s+b*c;
    }
}
KERNEL void op_attention_scores(const float *q,const float *k,float *out,int groups,int seq,
                                int width,float scale){
    EACH(i,groups*seq*seq){
        int col=i%seq,row=(i/seq)%seq,group=i/(seq*seq);float dot=0;
        if(col>row){out[i]=-1e20f;continue;}
        for(int d=0;d<width;++d)dot+=q[(group*seq+row)*width+d]*k[(group*seq+col)*width+d];
        out[i]=dot*scale;
    }
}
KERNEL void op_softmax(const float *x,float *out,int rows,int columns){
    EACH(row,rows){
        float maximum=-3.402823466e+38F;
        for(int col=0;col<columns;++col)if(x[row*columns+col]>maximum)maximum=x[row*columns+col];
        float total=0;
        for(int col=0;col<columns;++col){float v=expf(x[row*columns+col]-maximum);out[row*columns+col]=v;total+=v;}
        for(int col=0;col<columns;++col)out[row*columns+col]/=total;
    }
}
KERNEL void op_attention_values(const float *p,const float *v,float *out,int groups,int seq,int width){
    EACH(i,groups*seq*width){
        int d=i%width,row=(i/width)%seq,group=i/(seq*width);float sum=0;
        for(int key=0;key<seq;++key)sum+=p[(group*seq+row)*seq+key]*v[(group*seq+key)*width+d];
        out[i]=sum;
    }
}
#endif

static std::vector<float> cpu_normalize(const std::vector<float>& x,const std::vector<float>& gamma,
                                      const std::vector<float>& beta,int width,bool layer){
    std::vector<float> out(x.size());
    for(size_t start=0;start<x.size();start+=width){
        double mean=0,variance=0;
        if(layer){for(int d=0;d<width;++d)mean+=x[start+d];mean/=width;}
        for(int d=0;d<width;++d){double v=(double)x[start+d]-mean;variance+=v*v;}
        double inverse=1/std::sqrt(variance/width+1e-5);
        for(int d=0;d<width;++d)out[start+d]=(float)(((double)x[start+d]-mean)*inverse*gamma[d]+(layer?beta[d]:0));
    }
    return out;
}
static std::vector<float> cpu_gemm(const std::vector<float>& a,const std::vector<float>& b,int m,int n,int k){
    std::vector<float> out(m*n);
    for(int row=0;row<m;++row)for(int col=0;col<n;++col){
        double sum=0;for(int d=0;d<k;++d)sum+=(double)a[row*k+d]*b[d*n+col];
        out[row*n+col]=(float)sum;
    }
    return out;
}
static std::vector<float> cpu_softmax(const std::vector<float>& x,int columns){
    std::vector<float> out(x.size());
    for(size_t start=0;start<x.size();start+=columns){
        double maximum=x[start];for(int c=1;c<columns;++c)maximum=std::max<double>(maximum,x[start+c]);
        double total=0;for(int c=0;c<columns;++c)total+=std::exp((double)x[start+c]-maximum);
        for(int c=0;c<columns;++c)out[start+c]=(float)(std::exp((double)x[start+c]-maximum)/total);
    }
    return out;
}
static std::vector<float> cpu_rope(const std::vector<float>& x,const std::vector<float>& cosine,
                                 const std::vector<float>& sine,int seq,int width){
    std::vector<float> out(x.size());
    for(size_t i=0;i<x.size();i+=2){
        size_t token=(i/width)%seq,pair=(i%width)/2;double c=cosine[token*(width/2)+pair],s=sine[token*(width/2)+pair];
        out[i]=(float)(x[i]*c-x[i+1]*s);out[i+1]=(float)(x[i]*s+x[i+1]*c);
    }
    return out;
}
int main(int argc,char **argv){
    try{
        std::string profile="medium",out;unsigned seed=42;
        for(int i=1;i<argc;++i){
            std::string key=argv[i];if(i+1==argc)throw std::runtime_error("missing argument");const char *v=argv[++i];
            if(key=="--profile")profile=v;else if(key=="--out")out=v;
            else if(key=="--seed")seed=(unsigned)positive(v,1000000);else throw std::runtime_error("unknown option "+key);
        }
        if(out.empty())throw std::runtime_error("--out is required");
        int nr=1024,nw=512,m=128,d=128,hidden=256,batch=1,heads=4,seq=128,hd=32;
        if(profile=="smoke"){nr=17;nw=64;m=17;d=32;hidden=64;batch=1;heads=2;seq=17;hd=16;}
        else if(profile=="large"){nr=2048;nw=1024;m=256;d=128;hidden=256;batch=2;heads=4;seq=256;hd=32;}
        else if(profile!="medium")throw std::runtime_error("profile must be smoke, medium or large");
        int groups=batch*heads,features=groups*seq*hd,scores=groups*seq*seq;
        std::vector<float> x=values(nr*nw,seed),gamma=values(nw,seed,0.25f),beta=values(nw,seed,0.1f);
        for(int i=0;i<nw;++i){gamma[i]+=1;x[i]=0;x[nw+i]=0.125f;}
        std::vector<float> rms_ref=cpu_normalize(x,gamma,beta,nw,false),ln_ref=cpu_normalize(x,gamma,beta,nw,true),silu_ref(x.size());
        for(size_t i=0;i<x.size();++i)silu_ref[i]=(float)((double)x[i]/(1+std::exp(-(double)x[i])));
        std::vector<float> a=values(m*d,seed),up_w=values(d*2*hidden,seed,0.125f),down_w=values(hidden*d,seed,0.125f);
        std::vector<float> gate_ref=cpu_gemm(a,up_w,m,2*hidden,d),swiglu_ref(m*hidden);
        for(int row=0;row<m;++row)for(int c=0;c<hidden;++c){
            double gate=gate_ref[row*2*hidden+c];swiglu_ref[row*hidden+c]=(float)((gate/(1+std::exp(-gate)))*gate_ref[row*2*hidden+hidden+c]);
        }
        std::vector<float> ffn_ref=cpu_gemm(swiglu_ref,down_w,m,d,hidden);
        std::vector<float> q=values(features,seed),k=values(features,seed),v=values(features,seed);
        std::vector<float> cosine(seq*hd/2),sine(seq*hd/2);
        for(int t=0;t<seq;++t)for(int pair=0;pair<hd/2;++pair){
            double angle=t/std::pow(10000.0,(2.0*pair)/hd);
            cosine[t*(hd/2)+pair]=(float)std::cos(angle);sine[t*(hd/2)+pair]=(float)std::sin(angle);
        }
        std::vector<float> rq=cpu_rope(q,cosine,sine,seq,hd),rk=cpu_rope(k,cosine,sine,seq,hd),score_ref(scores);
        float scale=(float)(1/std::sqrt((double)hd));
        for(int group=0;group<groups;++group)for(int row=0;row<seq;++row)for(int col=0;col<seq;++col){
            double dot=0;for(int c=0;c<hd&&col<=row;++c)dot+=(double)rq[(group*seq+row)*hd+c]*rk[(group*seq+col)*hd+c];
            score_ref[(group*seq+row)*seq+col]=col>row?-1e20f:(float)(dot*scale);
        }
        std::vector<float> prob_ref=cpu_softmax(score_ref,seq),attention_ref(features);
        for(int group=0;group<groups;++group)for(int row=0;row<seq;++row)for(int c=0;c<hd;++c){
            double sum=0;for(int col=0;col<seq;++col)sum+=(double)prob_ref[(group*seq+row)*seq+col]*v[(group*seq+col)*hd+c];
            attention_ref[(group*seq+row)*hd+c]=(float)sum;
        }
        // Extreme logits independently exercise the numerically stable softmax.
        const int stress_rows=33,stress_cols=513;std::vector<float> stress=values(stress_rows*stress_cols,seed,1000);
        std::vector<float> stress_ref=cpu_softmax(stress,stress_cols);
        Checks checks(out);int launches=0;
        std::vector<float> rms,ln,silu,gate,swiglu,ffn,rope_q,rope_k,score,prob,attention,stable;
#if defined(DEMO_MLU) || defined(DEMO_COREX)
        Runtime runtime;
        float *dx=runtime.buffer<float>(x.size(),&x),*dg=runtime.buffer<float>(gamma.size(),&gamma),*db=runtime.buffer<float>(beta.size(),&beta);
        float *dy=runtime.buffer<float>(x.size());
        LAUNCH(runtime,op_normalize,nr,dx,dg,db,dy,nr,nw,0);rms=runtime.read(dy,x.size());
        checks.compare("RMSNorm",rms_ref,rms);
        LAUNCH(runtime,op_normalize,nr,dx,dg,db,dy,nr,nw,1);ln=runtime.read(dy,x.size());
        checks.compare("LayerNorm",ln_ref,ln);
        LAUNCH(runtime,op_silu,(int)x.size(),dx,dy,(int)x.size());silu=runtime.read(dy,x.size());
        checks.compare("SiLU",silu_ref,silu);
        float *da=runtime.buffer<float>(a.size(),&a),*duw=runtime.buffer<float>(up_w.size(),&up_w),*ddw=runtime.buffer<float>(down_w.size(),&down_w);
        float *dgate=runtime.buffer<float>(gate_ref.size()),*dswiglu=runtime.buffer<float>(swiglu_ref.size()),*dffn=runtime.buffer<float>(ffn_ref.size());
        LAUNCH(runtime,op_gemm,m*2*hidden,da,duw,dgate,m,2*hidden,d);gate=runtime.read(dgate,gate_ref.size());
        checks.compare("GEMM_gate_up",gate_ref,gate);
        LAUNCH(runtime,op_swiglu,m*hidden,dgate,dswiglu,m,hidden);swiglu=runtime.read(dswiglu,swiglu_ref.size());
        checks.compare("SwiGLU",swiglu_ref,swiglu);
        LAUNCH(runtime,op_gemm,m*d,dswiglu,ddw,dffn,m,d,hidden);ffn=runtime.read(dffn,ffn_ref.size());
        checks.compare("GEMM_down",ffn_ref,ffn);
        float *dq=runtime.buffer<float>(q.size(),&q),*dk=runtime.buffer<float>(k.size(),&k),*dv=runtime.buffer<float>(v.size(),&v);
        float *dcos=runtime.buffer<float>(cosine.size(),&cosine),*dsin=runtime.buffer<float>(sine.size(),&sine);
        float *drq=runtime.buffer<float>(features),*drk=runtime.buffer<float>(features);
        float *dscore=runtime.buffer<float>(scores),*dprob=runtime.buffer<float>(scores),*dattn=runtime.buffer<float>(features);
        LAUNCH(runtime,op_rope,features/2,dq,dcos,dsin,drq,groups,seq,hd);rope_q=runtime.read(drq,features);
        LAUNCH(runtime,op_rope,features/2,dk,dcos,dsin,drk,groups,seq,hd);rope_k=runtime.read(drk,features);
        checks.compare("RoPE_Q",rq,rope_q);checks.compare("RoPE_K",rk,rope_k);
        LAUNCH(runtime,op_attention_scores,scores,drq,drk,dscore,groups,seq,hd,scale);score=runtime.read(dscore,scores);
        checks.compare("QK_transpose_scaled_causal",score_ref,score);
        LAUNCH(runtime,op_softmax,groups*seq,dscore,dprob,groups*seq,seq);prob=runtime.read(dprob,scores);
        checks.compare("Softmax_attention",prob_ref,prob);
        LAUNCH(runtime,op_attention_values,features,dprob,dv,dattn,groups,seq,hd);attention=runtime.read(dattn,features);
        checks.compare("Attention_PV",attention_ref,attention);
        float *dstress=runtime.buffer<float>(stress.size(),&stress),*dstable=runtime.buffer<float>(stress.size());
        LAUNCH(runtime,op_softmax,stress_rows,dstress,dstable,stress_rows,stress_cols);stable=runtime.read(dstable,stress.size());
        checks.compare("Softmax_extreme_logits",stress_ref,stable);launches=runtime.launches;runtime.finish();
#else
        rms=rms_ref;ln=ln_ref;silu=silu_ref;gate=gate_ref;swiglu=swiglu_ref;ffn=ffn_ref;
        rope_q=rq;rope_k=rk;score=score_ref;prob=prob_ref;attention=attention_ref;stable=stress_ref;
        const char *names[]={"RMSNorm","LayerNorm","SiLU","GEMM_gate_up","SwiGLU","GEMM_down","RoPE_Q","RoPE_K","QK_transpose_scaled_causal","Softmax_attention","Attention_PV","Softmax_extreme_logits"};
        const std::vector<float> *data[]={&rms,&ln,&silu,&gate,&swiglu,&ffn,&rope_q,&rope_k,&score,&prob,&attention,&stable};
        for(int i=0;i<12;++i)checks.compare(names[i],*data[i],*data[i]);
#endif
        std::vector<float> sums(groups*seq,0),ones(groups*seq,1),masked(groups*seq,0),zeros(groups*seq,0);
        for(int g=0;g<groups;++g)for(int row=0;row<seq;++row)for(int col=0;col<seq;++col){
            float p=prob[(g*seq+row)*seq+col];sums[g*seq+row]+=p;
            if(col>row)masked[g*seq+row]+=std::fabs(p);
            if(p<0)throw std::runtime_error("negative attention probability");
        }
        checks.compare("Probability_row_sum",ones,sums,1e-5,1e-5);checks.compare("Causal_mask_zero",zeros,masked,0,0);
        save_floats(out+"/rmsnorm.f32",rms);save_floats(out+"/layernorm.f32",ln);save_floats(out+"/silu.f32",silu);
        save_floats(out+"/gemm_gate_up.f32",gate);save_floats(out+"/swiglu.f32",swiglu);save_floats(out+"/ffn_output.f32",ffn);
        save_floats(out+"/rope_q.f32",rope_q);save_floats(out+"/attention_probabilities.f32",prob);save_floats(out+"/attention_output.f32",attention);
        std::ofstream matrix((out+"/attention_head0.csv").c_str());matrix.precision(9);
        for(int row=0;row<seq;++row){for(int col=0;col<seq;++col){if(col)matrix<<',';matrix<<prob[row*seq+col];}matrix<<'\n';}
        std::ofstream shapes((out+"/tensor_shapes.json").c_str());
        shapes<<"{\"profile\":\""<<profile<<"\",\"dtype\":\"float32 little endian\",\"normalization\":["<<nr<<','<<nw
              <<"],\"GEMM_gate_up\":["<<m<<','<<d<<','<<2*hidden<<"],\"SwiGLU\":["<<m<<','<<hidden
              <<"],\"attention_QKV\":["<<batch<<','<<heads<<','<<seq<<','<<hd<<"],\"attention_probabilities\":["<<batch<<','<<heads<<','<<seq<<','<<seq<<"]}\n";
        if(!matrix||!shapes)throw std::runtime_error("artifact write failed");
        summary(out,"llm_operator_suite",checks,launches,profile+" norm="+std::to_string(nr)+"x"+std::to_string(nw)+" attention="+std::to_string(batch)+"x"+std::to_string(heads)+"x"+std::to_string(seq)+"x"+std::to_string(hd));
        return checks.mismatch?1:0;
    }catch(const std::exception &e){std::fprintf(stderr,"ERROR=%s\nRESULT=FAIL\n",e.what());return 2;}
}
