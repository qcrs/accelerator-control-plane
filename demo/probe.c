#include <stdio.h>
#if defined(DEMO_MLU)
#include <cnrt.h>
int main(void){unsigned count=0;int rc=cnrtGetDeviceCount(&count);printf("NATIVE cnrtGetDeviceCount rc=%d count=%u\n",rc,count);if(rc||!count)return 1;void *p=NULL;rc=cnrtMalloc(&p,16);if(rc)return 2;return cnrtFree(p);}
#else
#include <cuda_runtime_api.h>
int main(void){int count=0;int rc=cudaGetDeviceCount(&count);printf("NATIVE cudaGetDeviceCount rc=%d count=%d\n",rc,count);if(rc||!count)return 1;void *p=NULL;rc=cudaMalloc(&p,16);if(rc)return 2;return cudaFree(p);}
#endif
