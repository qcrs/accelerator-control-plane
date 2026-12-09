#pragma once
#include "common.h"
#include <sstream>

#if defined(DEMO_MLU) || defined(DEMO_COREX)
KERNEL void image_gaussian_difference(const float *input,const float *reference,
                                      float *blur,float *difference,int width,int height){
    EACH(i,width*height){
        int x=i%width,y=i/width;
        float a=0,b=0;
        for(int dy=-1;dy<=1;++dy)for(int dx=-1;dx<=1;++dx){
            int xx=x+dx,yy=y+dy;
            if(xx<0)xx=0;if(xx>=width)xx=width-1;
            if(yy<0)yy=0;if(yy>=height)yy=height-1;
            int weight=(dx==0?2:1)*(dy==0?2:1);
            a+=input[yy*width+xx]*weight;b+=reference[yy*width+xx]*weight;
        }
        blur[i]=a/16;float d=(a-b)/16;difference[i]=d<0?-d:d;
    }
}
KERNEL void image_sobel(const float *input,float *output,int width,int height){
    EACH(i,width*height){
        int x=i%width,y=i/width;
        if(x==0||y==0||x==width-1||y==height-1){output[i]=0;continue;}
        float gx=input[i-width+1]+2*input[i+1]+input[i+width+1]
                 -input[i-width-1]-2*input[i-1]-input[i+width-1];
        float gy=input[i+width-1]+2*input[i+width]+input[i+width+1]
                 -input[i-width-1]-2*input[i-width]-input[i-width+1];
        float v=(gx<0?-gx:gx)+(gy<0?-gy:gy);output[i]=v>255?255:v;
    }
}
KERNEL void image_threshold(const float *input,float *mask,int n,float threshold){
    EACH(i,n){mask[i]=input[i]>=threshold?1:0;}
}
KERNEL void image_morphology(const float *input,float *output,int width,int height,int dilate){
    EACH(i,width*height){
        int x=i%width,y=i/width,foreground=0;
        for(int dy=-1;dy<=1;++dy)for(int dx=-1;dx<=1;++dx){
            int xx=x+dx,yy=y+dy;
            if(xx>=0&&xx<width&&yy>=0&&yy<height)foreground+=input[yy*width+xx]>0;
        }
        output[i]=dilate?(foreground>0?1:0):(foreground==9?1:0);
    }
}
KERNEL void image_tile_count(const float *mask,float *counts,int width,int height){
    int tx=(width+31)/32,ty=(height+31)/32;
    EACH(i,tx*ty){
        int left=(i%tx)*32,top=(i/tx)*32;float total=0;
        for(int y=top;y<top+32&&y<height;++y)
            for(int x=left;x<left+32&&x<width;++x)total+=mask[y*width+x];
        counts[i]=total;
    }
}
#endif

static std::string image_token(std::ifstream &f){
    std::string token;
    while(f>>token){
        if(token[0]=='#'){std::getline(f,token);continue;}
        return token;
    }
    throw std::runtime_error("truncated PGM header");
}
static std::vector<float> load_pgm(const std::string &path,int &w,int &h){
    std::ifstream f(path.c_str(),std::ios::binary);
    if(!f||image_token(f)!="P5")throw std::runtime_error("expected P5 PGM: "+path);
    w=positive(image_token(f).c_str(),2048);h=positive(image_token(f).c_str(),2048);
    if(image_token(f)!="255")throw std::runtime_error("expected 8-bit PGM");
    char separator;f.get(separator);
    if(separator=='\r'&&f.peek()=='\n')f.get(separator);
    std::vector<unsigned char> bytes(w*h);f.read(reinterpret_cast<char*>(bytes.data()),bytes.size());
    if(!f)throw std::runtime_error("truncated PGM pixels");
    return std::vector<float>(bytes.begin(),bytes.end());
}
static void generate_images(int w,int h,unsigned seed,std::vector<float>& reference,
                            std::vector<float>& input,std::vector<float>& truth){
    reference.resize(w*h);input.resize(w*h);truth.assign(w*h,0);
    int variant=seed==42?0:(int)seed;
    int rx=w/5+(variant%7)*w/80,ry=h/4+(variant%5)*h/70;
    int sx=7*w/10-(variant%9)*w/90,sy=3*h/10+(variant%6)*h/60;
    for(int y=0;y<h;++y)for(int x=0;x<w;++x){
        int i=y*w+x;
        reference[i]=150+(x*7+y*11)%13+((x%64<2||y%64<2)?-25:0);
        input[i]=reference[i]+(int)(next_random(seed)%7)-3;
        bool rectangle=x>rx&&x<rx+w/8+(variant%3)*w/100&&y>ry&&y<ry+h/12;
        int cx=x-sx,cy=y-sy,r=std::min(w,h)/(18+variant%5);
        bool spot=cx*cx+cy*cy<r*r;
        bool scratch=x>w/3&&x<2*w/3&&std::abs(y-(h/2+(x-w/3)/(3+variant%3)))<4+(int)(variant%2);
        if(rectangle||scratch){input[i]-=90;truth[i]=1;}
        if(spot){input[i]+=70;truth[i]=1;}
    }
}
static void image_reference(const std::vector<float>& input,const std::vector<float>& ref,
                            int w,int h,float threshold,std::vector<std::vector<float> >& stage){
    stage.assign(6,std::vector<float>(w*h));
    const int weights[3][3]={{1,2,1},{2,4,2},{1,2,1}};
    for(int y=0;y<h;++y)for(int x=0;x<w;++x){
        double a=0,b=0;
        for(int row=0;row<3;++row)for(int col=0;col<3;++col){
            int xx=std::max(0,std::min(w-1,x+col-1)),yy=std::max(0,std::min(h-1,y+row-1));
            a+=input[yy*w+xx]*weights[row][col];b+=ref[yy*w+xx]*weights[row][col];
        }
        stage[0][y*w+x]=(float)(a/16.0);
        stage[1][y*w+x]=(float)(std::fabs(a-b)/16.0);
        stage[3][y*w+x]=stage[1][y*w+x]>=threshold?1:0;
    }
    const int sx[3][3]={{-1,0,1},{-2,0,2},{-1,0,1}};
    const int sy[3][3]={{-1,-2,-1},{0,0,0},{1,2,1}};
    for(int y=1;y<h-1;++y)for(int x=1;x<w-1;++x){
        double gx=0,gy=0;
        for(int row=0;row<3;++row)for(int col=0;col<3;++col){
            float p=stage[0][(y+row-1)*w+x+col-1];gx+=p*sx[row][col];gy+=p*sy[row][col];
        }
        stage[2][y*w+x]=(float)std::min<double>(255,std::fabs(gx)+std::fabs(gy));
    }
    for(int pass=0;pass<2;++pass)for(int y=0;y<h;++y)for(int x=0;x<w;++x){
        int foreground=0;
        for(int yy=std::max(0,y-1);yy<=std::min(h-1,y+1);++yy)
            for(int xx=std::max(0,x-1);xx<=std::min(w-1,x+1);++xx)
                foreground+=stage[3+pass][yy*w+xx]>0;
        stage[4+pass][y*w+x]=pass?(foreground>0?1:0):(foreground==9?1:0);
    }
}
struct Region{int area=0,left,top,right,bottom;};
static std::vector<Region> regions(const std::vector<float>& mask,int w,int h){
    std::vector<unsigned char> visited(w*h,0);std::vector<Region> found;std::vector<int> queue;
    for(int i=0;i<w*h;++i){
        if(mask[i]<0.5f||visited[i])continue;
        Region r;r.left=r.right=i%w;r.top=r.bottom=i/w;queue.clear();queue.push_back(i);visited[i]=1;
        for(size_t j=0;j<queue.size();++j){
            int p=queue[j],x=p%w,y=p/w;++r.area;
            r.left=std::min(r.left,x);r.right=std::max(r.right,x);r.top=std::min(r.top,y);r.bottom=std::max(r.bottom,y);
            int neighbors[4]={x>0?p-1:-1,x+1<w?p+1:-1,y>0?p-w:-1,y+1<h?p+w:-1};
            for(int k=0;k<4;++k)if(neighbors[k]>=0&&!visited[neighbors[k]]&&mask[neighbors[k]]>0.5f){
                visited[neighbors[k]]=1;queue.push_back(neighbors[k]);
            }
        }
        if(r.area>=16)found.push_back(r);
    }
    return found;
}
int main(int argc,char **argv){
    try{
        int w=512,h=512;unsigned seed=42;std::string out,input_path,reference_path;
        for(int i=1;i<argc;++i){
            std::string key=argv[i];if(i+1==argc)throw std::runtime_error("missing argument value");
            const char *value=argv[++i];
            if(key=="--size")w=h=positive(value,2048);
            else if(key=="--seed")seed=(unsigned)positive(value,1000000);
            else if(key=="--out")out=value;
            else if(key=="--input")input_path=value;
            else if(key=="--reference")reference_path=value;
            else throw std::runtime_error("unknown option "+key);
        }
        if(out.empty()||input_path.empty()!=reference_path.empty())throw std::runtime_error("require --out and paired --input/--reference");
        std::vector<float> input,reference,truth;
        if(input_path.empty())generate_images(w,h,seed,reference,input,truth);
        else{
            input=load_pgm(input_path,w,h);int rw=0,rh=0;reference=load_pgm(reference_path,rw,rh);
            if(w!=rw||h!=rh)throw std::runtime_error("image/reference dimensions differ");
        }
        if(w<32||h<32)throw std::runtime_error("image dimensions must be >=32");
        const float threshold=20;std::vector<std::vector<float> > ref,got;
        image_reference(input,reference,w,h,threshold,ref);Checks checks(out);int launches=0;
        int tiles_x=(w+31)/32,tiles_y=(h+31)/32;std::vector<float> expected_counts(tiles_x*tiles_y,0),counts;
        for(int y=0;y<h;++y)for(int x=0;x<w;++x)expected_counts[(y/32)*tiles_x+x/32]+=ref[5][y*w+x];
#if defined(DEMO_MLU) || defined(DEMO_COREX)
        Runtime runtime;float *di=runtime.buffer<float>(input.size(),&input),*dr=runtime.buffer<float>(reference.size(),&reference);
        float *db=runtime.buffer<float>(w*h),*dd=runtime.buffer<float>(w*h),*de=runtime.buffer<float>(w*h);
        float *dm=runtime.buffer<float>(w*h),*dt=runtime.buffer<float>(w*h),*dc=runtime.buffer<float>(tiles_x*tiles_y);
        auto compute_event=[&](const char *stage){std::printf("DEMO_EVENT {\"experiment\":\"image\",\"stage\":\"%s\",\"timestamp\":%.6f,\"seed\":%u}\n",stage,std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count(),seed);std::fflush(stdout);};
        compute_event("compute_started");
        LAUNCH(runtime,image_gaussian_difference,w*h,di,dr,db,dd,w,h);
        LAUNCH(runtime,image_sobel,w*h,db,de,w,h);
        LAUNCH(runtime,image_threshold,w*h,dd,dm,w*h,threshold);
        got.push_back(runtime.read(db,w*h));got.push_back(runtime.read(dd,w*h));got.push_back(runtime.read(de,w*h));
        got.push_back(runtime.read(dm,w*h));
        LAUNCH(runtime,image_morphology,w*h,dm,dt,w,h,0);got.push_back(runtime.read(dt,w*h));
        LAUNCH(runtime,image_morphology,w*h,dt,dm,w,h,1);got.push_back(runtime.read(dm,w*h));
        LAUNCH(runtime,image_tile_count,tiles_x*tiles_y,dm,dc,w,h);counts=runtime.read(dc,tiles_x*tiles_y);
        compute_event("compute_sync_completed");
        launches=runtime.launches;runtime.finish();
#else
        got=ref;counts=expected_counts;
#endif
        const char *names[]={"gaussian","difference","sobel","threshold","erosion","opening"};
        for(int s=0;s<6;++s)checks.compare(names[s],ref[s],got[s],0,0);
        checks.compare("tile_counts",expected_counts,counts,0,0);
        gray_image(out+"/input.pgm",input,w,h);gray_image(out+"/reference.pgm",reference,w,h);
        gray_image(out+"/difference.pgm",got[1],w,h,3);gray_image(out+"/edges.pgm",got[2],w,h);
        gray_image(out+"/mask.pgm",got[5],w,h,255);if(!truth.empty())gray_image(out+"/truth.pgm",truth,w,h,255);
        std::vector<Region> found=regions(got[5],w,h);
        std::ofstream region_file((out+"/regions.csv").c_str());region_file<<"region,area,left,top,right,bottom\n";
        for(size_t r=0;r<found.size();++r)region_file<<r<<','<<found[r].area<<','<<found[r].left<<','<<found[r].top<<','<<found[r].right<<','<<found[r].bottom<<'\n';
        std::ofstream overlay((out+"/overlay.ppm").c_str(),std::ios::binary);overlay<<"P6\n"<<w<<' '<<h<<"\n255\n";
        size_t tp=0,fp=0,fn=0,foreground=0;
        for(int y=0;y<h;++y)for(int x=0;x<w;++x){
            int i=y*w+x;bool edge=false;
            for(size_t r=0;r<found.size();++r){
                const Region &a=found[r];edge|=((x==a.left||x==a.right)&&y>=a.top&&y<=a.bottom)||((y==a.top||y==a.bottom)&&x>=a.left&&x<=a.right);
            }
            bool mask=got[5][i]>0.5f;foreground+=mask;
            if(!truth.empty()){tp+=mask&&truth[i]>0;fp+=mask&&truth[i]==0;fn+=!mask&&truth[i]>0;}
            unsigned char v=(unsigned char)std::max<float>(0,std::min<float>(255,input[i]));
            unsigned char rgb[3]={edge?(unsigned char)255:v,edge?(unsigned char)32:v,edge?(unsigned char)32:v};
            overlay.write(reinterpret_cast<const char*>(rgb),3);
        }
        if(!overlay||!region_file)throw std::runtime_error("artifact write failed");
        std::ofstream detection((out+"/detection.json").c_str());
        detection<<"{\"regions\":"<<found.size()<<",\"foregroundPixels\":"<<foreground
                 <<",\"input\":\""<<(truth.empty()?"external PGM":"generated inspection fixture")
                 <<"\",\"maskIoU\":"<<(truth.empty()?-1.0:(double)tp/std::max<size_t>(1,tp+fp+fn))<<"}\n";
        std::printf("REGIONS=%zu\nFOREGROUND_PIXELS=%zu\n",found.size(),foreground);
        summary(out,"reference_image_inspection",checks,launches,std::to_string(w)+"x"+std::to_string(h));
        return checks.mismatch?1:0;
    }catch(const std::exception &e){std::fprintf(stderr,"ERROR=%s\nRESULT=FAIL\n",e.what());return 2;}
}
