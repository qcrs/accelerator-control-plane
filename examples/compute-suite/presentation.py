#!/usr/bin/env python3
"""Make labeled presentation figures from computed pixels and region CSV."""
import csv
import json
from pathlib import Path
import struct
from render import png,pnm

FONT={
 'A':[14,17,17,31,17,17,17],'B':[30,17,17,30,17,17,30],
 'C':[14,17,16,16,16,17,14],'D':[30,17,17,17,17,17,30],
 'E':[31,16,16,30,16,16,31],'F':[31,16,16,30,16,16,16],
 'G':[14,17,16,23,17,17,14],'H':[17,17,17,31,17,17,17],
 'I':[31,4,4,4,4,4,31],'J':[7,2,2,2,2,18,12],
 'K':[17,18,20,24,20,18,17],'L':[16,16,16,16,16,16,31],
 'M':[17,27,21,21,17,17,17],'N':[17,25,21,19,17,17,17],
 'O':[14,17,17,17,17,17,14],'P':[30,17,17,30,16,16,16],
 'Q':[14,17,17,17,21,18,13],'R':[30,17,17,30,20,18,17],
 'S':[15,16,16,14,1,1,30],'T':[31,4,4,4,4,4,4],
 'U':[17,17,17,17,17,17,14],'V':[17,17,17,17,17,10,4],
 'W':[17,17,17,21,21,21,10],'X':[17,17,10,4,10,17,17],
 'Y':[17,17,10,4,4,4,4],'Z':[31,1,2,4,8,16,31],
 '0':[14,17,19,21,25,17,14],'1':[4,12,4,4,4,4,14],
 '2':[14,17,1,2,4,8,31],'3':[30,1,1,14,1,1,30],
 '4':[2,6,10,18,31,2,2],'5':[31,16,16,30,1,1,30],
 '6':[14,16,16,30,17,17,14],'7':[31,1,2,4,8,8,8],
 '8':[14,17,17,14,17,17,14],'9':[14,17,17,15,1,1,14],
 '-':[0,0,0,31,0,0,0],' ':[0]*7,
}


def text(pixels,width,x,y,message):
    for char in message.upper():
        for row,bits in enumerate(FONT.get(char,FONT[' '])):
            for col in range(5):
                if bits&(1<<(4-col)):
                    for dy in range(2):
                        for dx in range(2):
                            offset=((y+row*2+dy)*width+x+col*2+dx)*3
                            pixels[offset:offset+3]=b'\x18\x22\x32'
        x+=12


def inspection(folder):
    side=512;gap=16;header=28;width=2*side+3*gap;height=2*(side+header)+3*gap
    pixels=bytearray(b'\xfa\xfb\xfd'*(width*height))
    files=['input.pgm','difference.pgm','mask.pgm','overlay.ppm']
    labels=['INPUT','GAUSSIAN DIFFERENCE X3','OPENING MASK','DETECTED REGIONS']
    for tile,name in enumerate(files):
        w,h,data,channels=pnm(folder/name);x0=gap+(tile%2)*(side+gap);y0=gap+(tile//2)*(side+header+gap)
        text(pixels,width,x0,y0+5,labels[tile])
        for y in range(side):
            for x in range(side):
                src=((y*h//side)*w+x*w//side)*channels
                rgb=data[src:src+3] if channels==3 else data[src:src+1]*3
                dst=((y0+header+y)*width+x0+x)*3;pixels[dst:dst+3]=rgb
        if tile==3:
            for r in csv.DictReader((folder/'regions.csv').open()):
                left=int(r['left'])*side//w;right=int(r['right'])*side//w
                top=int(r['top'])*side//h;bottom=int(r['bottom'])*side//h
                for y in range(top,bottom+1):
                    for x in range(left,right+1):
                        if x-left<2 or right-x<2 or y-top<2 or bottom-y<2:
                            dst=((y0+header+y)*width+x0+x)*3;pixels[dst:dst+3]=b'\xff\x20\x20'
    png(folder/'inspection_labeled.png',width,height,bytes(pixels),3)


def operator_tensors(folder):
    shapes=json.loads((folder/'tensor_shapes.json').read_text())
    nr,nw=shapes['normalization'];m,d,_=shapes['GEMM_gate_up'];_,hidden=shapes['SwiGLU']
    panels=[('rmsnorm.f32','RMSNORM',nr,nw),('layernorm.f32','LAYERNORM',nr,nw),
            ('swiglu.f32','SWIGLU',m,hidden),('ffn_output.f32','FFN OUTPUT',m,d)]
    w,h,gap,header=384,192,16,28;width=2*w+3*gap;height=2*(h+header)+3*gap
    pixels=bytearray(b'\xfa\xfb\xfd'*(width*height))
    for panel,(filename,label,rows,columns) in enumerate(panels):
        data=(folder/filename).read_bytes()
        if len(data)!=rows*columns*4:raise ValueError('tensor shape mismatch '+filename)
        sampled=[struct.unpack_from('<f',data,((y*rows//h)*columns+x*columns//w)*4)[0]
                 for y in range(h) for x in range(w)]
        maximum=max(max(abs(x) for x in sampled),1e-8)
        x0=gap+(panel%2)*(w+gap);y0=gap+(panel//2)*(h+header+gap)
        text(pixels,width,x0,y0+5,label)
        for i,value in enumerate(sampled):
            v=max(-1,min(1,value/maximum));shade=int(255*(1-abs(v)))
            rgb=bytes((255,shade,shade)) if v>=0 else bytes((shade,shade,255))
            dst=((y0+header+i//w)*width+x0+i%w)*3;pixels[dst:dst+3]=rgb
    png(folder/'operator_tensors.png',width,height,bytes(pixels),3)


def main():
    import sys
    folder=Path(sys.argv[1])
    for candidate in [folder,*folder.rglob('*')]:
        if candidate.is_dir() and (candidate/'regions.csv').exists():inspection(candidate)
        if candidate.is_dir() and (candidate/'tensor_shapes.json').exists():operator_tensors(candidate)


if __name__=='__main__':main()
