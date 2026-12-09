#pragma once
#include "device.h"

// FP32 throughout. CoreX cooperatively loads shared tiles; BANG partitions
// output row/column tiles over tasks and uses NRAM vector accumulation.
#if defined(DEMO_COREX)
KERNEL void dense(const float *a,const float *b,float *c,int m,int n,int k){
    __shared__ float aa[16][16],bb[16][16];
    int row=blockIdx.y*16+threadIdx.y,col=blockIdx.x*16+threadIdx.x;float sum=0;
    for(int base=0;base<k;base+=16){
        aa[threadIdx.y][threadIdx.x]=(row<m&&base+threadIdx.x<k)?a[row*k+base+threadIdx.x]:0;
        bb[threadIdx.y][threadIdx.x]=(base+threadIdx.y<k&&col<n)?b[(base+threadIdx.y)*n+col]:0;
        __syncthreads();for(int j=0;j<16;++j)sum+=aa[threadIdx.y][j]*bb[j][threadIdx.x];__syncthreads();
    }if(row<m&&col<n)c[row*n+col]=sum;
}
#else
KERNEL void dense(const float *a,const float *b,float *c,int m,int n,int k){
    __nram__ float av[4096],bv[32*64],acc[64],temp[64];
    int columns=(n+63)/64;
    EACH(tile,m*columns){int row=tile/columns,col=(tile%columns)*64,len=n-col;if(len>64)len=64;
        __memcpy(av,a+row*k,k*sizeof(float),GDRAM2NRAM);for(int j=0;j<64;++j)acc[j]=0;
        for(int base=0;base<k;base+=32){int nk=k-base;if(nk>32)nk=32;
            for(int j=0;j<nk;++j)__memcpy(bv+j*64,b+(base+j)*n+col,len*sizeof(float),GDRAM2NRAM);
            for(int j=0;j<nk;++j){__bang_mul_scalar(temp,bv+j*64,av[base+j],64);__bang_add(acc,acc,temp,64);}
        }__memcpy(c+row*n+col,acc,len*sizeof(float),NRAM2GDRAM);
    }
}
#endif
static void gemm(Device &rt,const float *a,const float *b,float *c,int m,int n,int k){
#if defined(DEMO_COREX)
    dense<<<dim3((n+15)/16,(m+15)/16),dim3(16,16),0,rt.queue>>>(a,b,c,m,n,k);API(cudaGetLastError());++rt.launches;
#else
    LAUNCH(rt,dense,m*((n+63)/64),a,b,c,m,n,k);
#endif
}
KERNEL void rms(const float *x,const float *gamma,float *y,int rows,int width){
#if defined(DEMO_MLU)
    __nram__ float rowbuf[4096],squares[4096];
    EACH(row,rows){__memcpy(rowbuf,x+row*width,width*4,GDRAM2NRAM);__bang_mul(squares,rowbuf,rowbuf,width);
        float total=0;for(int j=0;j<width;++j)total+=squares[j];float inv=1.0f/sqrtf(total/width+1e-5f);
        for(int j=0;j<width;++j)rowbuf[j]*=inv*gamma[j];__memcpy(y+row*width,rowbuf,width*4,NRAM2GDRAM);}
#else
    __shared__ float partial[128];int row=blockIdx.x;
    float s=0;for(int j=threadIdx.x;j<width;j+=128){float v=x[row*width+j];s+=v*v;}partial[threadIdx.x]=s;__syncthreads();
    for(int offset=64;offset;offset/=2){if(threadIdx.x<offset)partial[threadIdx.x]+=partial[threadIdx.x+offset];__syncthreads();}
    float inv=rsqrtf(partial[0]/width+1e-5f);for(int j=threadIdx.x;j<width;j+=128)y[row*width+j]=x[row*width+j]*inv*gamma[j];
#endif
}
static void normalize(Device &rt,const float *x,const float *g,float *y,int m,int h){
#if defined(DEMO_COREX)
    rms<<<m,128,0,rt.queue>>>(x,g,y,m,h);API(cudaGetLastError());++rt.launches;
#else
    LAUNCH(rt,rms,m,x,g,y,m,h);
#endif
}
KERNEL void residual(float *x,const float *y,int n){EACH(i,n)x[i]+=y[i];}
KERNEL void swiglu(const float *gate,const float *up,float *y,int n){EACH(i,n){float v=gate[i];y[i]=v/(1+expf(-v))*up[i];}}
KERNEL void cache_rope(const float *qkv,float *q,float *kc,float *vc,int rows,int h,int heads,int cap,int start){
    int hd=h/heads;
    EACH(i,rows*(h/2)){int row=i/(h/2),pair=i%(h/2),head=pair/(hd/2),d=(pair%(hd/2))*2,pos=start+row;
        float angle=pos/powf(10000.0f,(float)d/hd),cs=cosf(angle),sn=sinf(angle);
        int a=row*3*h+head*hd+d,b=(head*cap+pos)*hd+d;float q0=qkv[a],q1=qkv[a+1],k0=qkv[a+h],k1=qkv[a+h+1];
        q[row*h+head*hd+d]=q0*cs-q1*sn;q[row*h+head*hd+d+1]=q0*sn+q1*cs;
        kc[b]=k0*cs-k1*sn;kc[b+1]=k0*sn+k1*cs;vc[b]=qkv[a+2*h];vc[b+1]=qkv[a+2*h+1];
    }
}
KERNEL void scores(const float *q,const float *k,float *p,int rows,int h,int heads,int cap,int start,int length){
    int hd=h/heads;
    EACH(i,heads*rows*length){int key=i%length,row=(i/length)%rows,head=i/(length*rows);float s=0;
        if(key<=start+row)for(int d=0;d<hd;++d)s+=q[row*h+head*hd+d]*k[(head*cap+key)*hd+d];
        p[i]=key>start+row?-1e20f:s/sqrtf((float)hd);
    }
}
KERNEL void probabilities(float *p,int rows,int length){
#if defined(DEMO_COREX)
    int row=blockIdx.x;__shared__ float values[128];float maximum=-3.402823466e38f;
    for(int j=threadIdx.x;j<length;j+=128)if(p[row*length+j]>maximum)maximum=p[row*length+j];
    values[threadIdx.x]=maximum;__syncthreads();
    for(int n=64;n;n/=2){if(threadIdx.x<n&&values[threadIdx.x+n]>values[threadIdx.x])values[threadIdx.x]=values[threadIdx.x+n];__syncthreads();}
    maximum=values[0];float sum=0;for(int j=threadIdx.x;j<length;j+=128){float v=expf(p[row*length+j]-maximum);p[row*length+j]=v;sum+=v;}
    values[threadIdx.x]=sum;__syncthreads();for(int n=64;n;n/=2){if(threadIdx.x<n)values[threadIdx.x]+=values[threadIdx.x+n];__syncthreads();}
    for(int j=threadIdx.x;j<length;j+=128)p[row*length+j]/=values[0];
#else
    __nram__ float v[2048];int padded=(length+31)/32*32;
    EACH(row,rows){float maximum=-3.402823466e38f,sum=0;
        __memcpy(v,p+row*length,length*4,GDRAM2NRAM);for(int j=0;j<length;++j)if(v[j]>maximum)maximum=v[j];
        for(int j=length;j<padded;++j)v[j]=-1e20f;__bang_sub_scalar(v,v,maximum,padded);__bang_active_exp(v,v,padded);
        for(int j=0;j<length;++j){if(p[row*length+j]<-1e19f)v[j]=0;sum+=v[j];}__bang_mul_scalar(v,v,1/sum,padded);__memcpy(p+row*length,v,length*4,NRAM2GDRAM);
    }
#endif
}
static void softmax(Device &rt,float *p,int rows,int length){
#if defined(DEMO_COREX)
    probabilities<<<rows,128,0,rt.queue>>>(p,rows,length);API(cudaGetLastError());++rt.launches;
#else
    LAUNCH(rt,probabilities,rows,p,rows,length);
#endif
}
KERNEL void attend(const float *p,const float *v,float *y,int rows,int h,int heads,int cap,int length){
    int hd=h/heads;
    EACH(i,rows*h){int d=i%hd,head=(i%h)/hd,row=i/h;float s=0;
        for(int j=0;j<length;++j)s+=p[(head*rows+row)*length+j]*v[(head*cap+j)*hd+d];y[i]=s;}
}
