#!/usr/bin/env python3
"""Render computed PGM/PPM and attention values using only the standard library."""
import binascii
import csv
import json
from pathlib import Path
import struct
import zlib


def png(path, width, height, pixels, channels):
    def chunk(kind, data):
        return struct.pack('!I',len(data))+kind+data+struct.pack('!I',binascii.crc32(kind+data)&0xffffffff)
    stride=width*channels
    raw=b''.join(b'\0'+pixels[y*stride:(y+1)*stride] for y in range(height))
    header=struct.pack('!IIBBBBB',width,height,8,0 if channels==1 else 2,0,0,0)
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',header)+chunk(b'IDAT',zlib.compress(raw))+chunk(b'IEND',b''))


def pnm(path):
    magic,dimensions,maximum,pixels=path.read_bytes().split(b'\n',3)
    width,height=map(int,dimensions.split())
    channels=1 if magic==b'P5' else 3
    if magic not in {b'P5',b'P6'} or maximum!=b'255' or len(pixels)!=width*height*channels:
        raise ValueError('invalid computed image '+str(path))
    return width,height,pixels,channels


def color(value):
    v=max(0.0,min(1.0,value))
    return bytes((int(255*min(1,v*2)),int(255*max(0,1-abs(2*v-1))),int(255*max(0,1-v*2))))


def render(folder):
    folder=Path(folder)
    for path in list(folder.glob('*.pgm'))+list(folder.glob('*.ppm')):
        width,height,pixels,channels=pnm(path)
        png(path.with_suffix('.png'),width,height,pixels,channels)
    attention=folder/'attention_head0.csv'
    if attention.exists():
        rows=[[float(x) for x in row] for row in csv.reader(attention.open())]
        size=len(rows); scale=max(1,768//size)
        pixels=bytearray()
        for row in rows:
            line=b''.join(color(p*size/3)*scale for p in row)
            for _ in range(scale):pixels.extend(line)
        png(folder/'attention_head0.png',size*scale,size*scale,bytes(pixels),3)
    if (folder/'overlay.ppm').exists():
        names=['input.pgm','difference.pgm','mask.pgm','overlay.ppm']
        tiles=[pnm(folder/name) for name in names]
        side=512; pixels=bytearray(side*side*4*3)
        for tile,(width,height,data,channels) in enumerate(tiles):
            for y in range(side):
                sy=y*height//side
                for x in range(side):
                    sx=x*width//side; offset=(sy*width+sx)*channels
                    rgb=data[offset:offset+3] if channels==3 else data[offset:offset+1]*3
                    target=((tile//2*side+y)*(2*side)+tile%2*side+x)*3
                    pixels[target:target+3]=rgb
        png(folder/'inspection_overview.png',2*side,2*side,bytes(pixels),3)
    metrics=json.loads((folder/'metrics.json').read_text())
    metrics['artifacts']=[p.name for p in sorted(folder.iterdir()) if p.suffix in {'.png','.csv','.f32','.json'} and p.name!='metrics.json']
    (folder/'metrics.json').write_text(json.dumps(metrics,indent=2)+'\n')


if __name__=='__main__':
    import sys
    render(sys.argv[1])
