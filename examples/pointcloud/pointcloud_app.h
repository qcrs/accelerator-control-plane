#pragma once

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

#if defined(POINTCLOUD_MLU)
#include <bang.h>
#include <cnrt.h>
#define DEVICE_KERNEL __mlu_entry__
#define QUERY_LOOP(i, n) for (int i = taskId; i < (n); i += taskDim)
#define ACCEL(call) do { cnrtRet_t rc = (call); if (rc != cnrtSuccess) \
    throw std::runtime_error(std::string(#call) + ": " + std::to_string((int)rc)); } while (0)
#elif defined(POINTCLOUD_COREX)
#include <cuda_runtime.h>
#define DEVICE_KERNEL __global__
#define QUERY_LOOP(i, n) for (int i = blockIdx.x * blockDim.x + threadIdx.x; \
    i < (n); i += blockDim.x * gridDim.x)
#define ACCEL(call) do { cudaError_t rc = (call); if (rc != cudaSuccess) \
    throw std::runtime_error(std::string(#call) + ": " + cudaGetErrorString(rc)); } while (0)
#endif

// These are application kernels, compiled into the client executable. No
// project extension header, preset module, or private RPC is used here.
#if defined(POINTCLOUD_MLU) || defined(POINTCLOUD_COREX)
DEVICE_KERNEL void pointcloud_exact_nearest(const float *map, const float *queries,
                                           float *distances, int *indices,
                                           int point_count, int query_count) {
    QUERY_LOOP(q, query_count) {
        float best = 3.402823466e+38F;
        int nearest = -1;
        for (int p = 0; p < point_count; ++p) {
            float dx = queries[3*q] - map[3*p];
            float dy = queries[3*q+1] - map[3*p+1];
            float dz = queries[3*q+2] - map[3*p+2];
            float distance = dx*dx + dy*dy + dz*dz;
            if (distance < best) { best = distance; nearest = p; }
        }
        distances[q] = best;
        indices[q] = nearest;
    }
}

DEVICE_KERNEL void pointcloud_classify_clearance(const float *distances, int *risk,
                                                int query_count, float radius2) {
    QUERY_LOOP(q, query_count) {
        float distance = distances[q];
        risk[q] = distance <= radius2 ? 2 : (distance <= 4*radius2 ? 1 : 0);
    }
}

DEVICE_KERNEL void pointcloud_summarize_clearance(const int *risk, int *counts,
                                                 int query_count) {
    QUERY_LOOP(worker, 1) {
        int clear = 0, warning = 0, danger = 0;
        for (int q = 0; q < query_count; ++q) {
            clear += risk[q] == 0;
            warning += risk[q] == 1;
            danger += risk[q] == 2;
        }
        counts[0] = clear; counts[1] = warning; counts[2] = danger;
    }
}

static void *allocate_device(size_t bytes) {
    void *pointer = NULL;
#if defined(POINTCLOUD_MLU)
    ACCEL(cnrtMalloc(&pointer, bytes));
#else
    ACCEL(cudaMalloc(&pointer, bytes));
#endif
    return pointer;
}

static void upload(void *device, const void *host, size_t bytes) {
#if defined(POINTCLOUD_MLU)
    ACCEL(cnrtMemcpy(device, const_cast<void *>(host), bytes, cnrtMemcpyHostToDev));
#else
    ACCEL(cudaMemcpy(device, host, bytes, cudaMemcpyHostToDevice));
#endif
}

static void download(void *host, const void *device, size_t bytes) {
#if defined(POINTCLOUD_MLU)
    ACCEL(cnrtMemcpy(host, const_cast<void *>(device), bytes, cnrtMemcpyDevToHost));
#else
    ACCEL(cudaMemcpy(host, device, bytes, cudaMemcpyDeviceToHost));
#endif
}

static void release_device(void *pointer) {
#if defined(POINTCLOUD_MLU)
    ACCEL(cnrtFree(pointer));
#else
    ACCEL(cudaFree(pointer));
#endif
}
#endif

struct Options {
    int points = 2048, queries = 257;
    unsigned seed = 42;
    float radius = 0.5f;
    std::string map_file, query_file, output;
};

static int integer(const char *value) {
    char *end = NULL;
    long parsed = std::strtol(value, &end, 10);
    if (!value[0] || *end || parsed < 1 || parsed > 100000)
        throw std::runtime_error("integer argument must be in 1..100000");
    return (int)parsed;
}

static Options options(int argc, char **argv) {
    Options result;
    for (int i = 1; i < argc; ++i) {
        std::string key = argv[i];
        if (i+1 == argc) throw std::runtime_error("missing value for " + key);
        const char *value = argv[++i];
        if (key == "--points") result.points = integer(value);
        else if (key == "--queries") result.queries = integer(value);
        else if (key == "--seed") result.seed = (unsigned)integer(value);
        else if (key == "--radius") {
            char *end = NULL;
            result.radius = std::strtof(value, &end);
            if (!value[0] || *end || !std::isfinite(result.radius) ||
                result.radius < 0.0001f || result.radius > 10000)
                throw std::runtime_error("radius must be finite and in 0.0001..10000");
        } else if (key == "--map") result.map_file = value;
        else if (key == "--query-file") result.query_file = value;
        else if (key == "--output") result.output = value;
        else throw std::runtime_error("unknown argument " + key);
    }
    if (result.map_file.empty() != result.query_file.empty())
        throw std::runtime_error("--map and --query-file must be specified together");
    return result;
}

static std::vector<float> read_points(const std::string &path) {
    std::ifstream input(path.c_str());
    if (!input) throw std::runtime_error("cannot open " + path);
    std::vector<float> points;
    std::string line;
    while (std::getline(input, line)) {
        if (line.empty() || line[0] == '#') continue;
        std::replace(line.begin(), line.end(), ',', ' ');
        std::istringstream row(line);
        float x, y, z;
        std::string extra;
        if (!(row >> x >> y >> z) || (row >> extra) ||
            !std::isfinite(x) || !std::isfinite(y) || !std::isfinite(z) ||
            std::fabs(x) > 10000 || std::fabs(y) > 10000 || std::fabs(z) > 10000)
            throw std::runtime_error("expected finite x,y,z within +/-10000 in " + path);
        points.push_back(x); points.push_back(y); points.push_back(z);
        if (points.size() > 300000) throw std::runtime_error("too many points in " + path);
    }
    if (points.empty()) throw std::runtime_error("empty point cloud " + path);
    return points;
}

static unsigned random_word(unsigned &state) {
    state ^= state << 13; state ^= state >> 17; state ^= state << 5;
    return state;
}

static void generated_input(const Options &o, std::vector<float> &map,
                            std::vector<float> &queries) {
    unsigned state = o.seed;
    map.resize(3*o.points); queries.resize(3*o.queries);
    // Binary-exact coordinates avoid ambiguous rounding in the generated cases.
    for (size_t i = 0; i < map.size(); ++i)
        map[i] = (random_word(state) % 1024) / 32.0f;
    for (int q = 0; q < o.queries; ++q) {
        for (int axis = 0; axis < 3; ++axis)
            queries[3*q+axis] = (random_word(state) % 1024) / 32.0f;
        if (q % 3 == 0) {
            int p = (int)(random_word(state) % o.points);
            for (int axis = 0; axis < 3; ++axis)
                queries[3*q+axis] = map[3*p+axis] + (axis == 0 ? 0.125f : 0);
        }
    }
}

struct Reference {
    std::vector<double> distances;
    std::vector<int> indices, risk;
    int counts[3] = {0, 0, 0};
};

static Reference reference(const std::vector<float> &map,
                           const std::vector<float> &queries, float radius) {
    Reference out;
    const int count = (int)queries.size()/3;
    out.distances.resize(count); out.indices.resize(count); out.risk.resize(count);
    for (int q = 0; q < count; ++q) {
        double best = std::numeric_limits<double>::infinity();
        int index = -1;
        for (size_t p = 0; p < map.size()/3; ++p) {
            double distance = 0;
            for (int axis = 0; axis < 3; ++axis) {
                double difference = (double)queries[3*q+axis] - map[3*p+axis];
                distance += difference*difference;
            }
            if (distance < best) { best = distance; index = (int)p; }
        }
        double radius2 = (double)radius*radius;
        int risk = best <= radius2 ? 2 : (best <= 4*radius2 ? 1 : 0);
        out.distances[q] = best; out.indices[q] = index; out.risk[q] = risk;
        ++out.counts[risk];
    }
    return out;
}

static void reference_self_check() {
    const float m[] = {0,0,0, 4,0,0, 0,4,0, 0,0,4};
    const float q[] = {0,0,1, 0,3,0, 0,0,7};
    Reference result = reference(std::vector<float>(m,m+12),
                                 std::vector<float>(q,q+9), 1.0f);
    if (result.indices[0] != 0 || result.indices[1] != 2 || result.indices[2] != 3 ||
        result.distances[0] != 1 || result.distances[1] != 1 || result.distances[2] != 9 ||
        result.counts[0] != 1 || result.counts[1] != 0 || result.counts[2] != 2)
        throw std::runtime_error("CPU reference analytical fixture failed");
}

int main(int argc, char **argv) {
    try {
        reference_self_check();
        Options o = options(argc, argv);
        std::vector<float> map, queries;
        if (o.map_file.empty()) generated_input(o, map, queries);
        else { map = read_points(o.map_file); queries = read_points(o.query_file); }
        int point_count = (int)map.size()/3, query_count = (int)queries.size()/3;
        Reference expected = reference(map, queries, o.radius);
        std::vector<float> distances(query_count, std::numeric_limits<float>::quiet_NaN());
        std::vector<int> indices(query_count, -1), risk(query_count, -1);
        int counts[3] = {-1,-1,-1};
        auto started = std::chrono::steady_clock::now();
#if defined(POINTCLOUD_MLU) || defined(POINTCLOUD_COREX)
        float *dm = (float *)allocate_device(map.size()*sizeof(float));
        float *dq = (float *)allocate_device(queries.size()*sizeof(float));
        float *dd = (float *)allocate_device(query_count*sizeof(float));
        int *di = (int *)allocate_device(query_count*sizeof(int));
        int *dr = (int *)allocate_device(query_count*sizeof(int));
        int *dc = (int *)allocate_device(sizeof(counts));
        upload(dm,map.data(),map.size()*sizeof(float));
        upload(dq,queries.data(),queries.size()*sizeof(float));
        upload(dd,distances.data(),query_count*sizeof(float));
        upload(di,indices.data(),query_count*sizeof(int));
        upload(dr,risk.data(),query_count*sizeof(int));
        upload(dc,counts,sizeof(counts));
#if defined(POINTCLOUD_MLU)
        cnrtQueue_t queue = NULL;
        ACCEL(cnrtQueueCreate(&queue));
        cnrtDim3_t grid = {4,1,1};
        pointcloud_exact_nearest<<<grid,cnrtFuncTypeBlock,queue>>>(dm,dq,dd,di,point_count,query_count);
        ACCEL(cnrtGetLastError());
        pointcloud_classify_clearance<<<grid,cnrtFuncTypeBlock,queue>>>(dd,dr,query_count,o.radius*o.radius);
        ACCEL(cnrtGetLastError());
        pointcloud_summarize_clearance<<<grid,cnrtFuncTypeBlock,queue>>>(dr,dc,query_count);
        ACCEL(cnrtGetLastError()); ACCEL(cnrtQueueSync(queue));
        const char *backend = "MLU";
#else
        cudaStream_t queue = NULL;
        ACCEL(cudaStreamCreateWithFlags(&queue,cudaStreamNonBlocking));
        dim3 grid((query_count+127)/128), block(128);
        pointcloud_exact_nearest<<<grid,block,0,queue>>>(dm,dq,dd,di,point_count,query_count);
        ACCEL(cudaGetLastError());
        pointcloud_classify_clearance<<<grid,block,0,queue>>>(dd,dr,query_count,o.radius*o.radius);
        ACCEL(cudaGetLastError());
        pointcloud_summarize_clearance<<<1,1,0,queue>>>(dr,dc,query_count);
        ACCEL(cudaGetLastError()); ACCEL(cudaStreamSynchronize(queue));
        const char *backend = "COREX";
#endif
        download(distances.data(),dd,query_count*sizeof(float));
        download(indices.data(),di,query_count*sizeof(int));
        download(risk.data(),dr,query_count*sizeof(int));
        download(counts,dc,sizeof(counts));
        release_device(dc); release_device(dr); release_device(di);
        release_device(dd); release_device(dq); release_device(dm);
#if defined(POINTCLOUD_MLU)
        ACCEL(cnrtQueueDestroy(queue));
#else
        ACCEL(cudaStreamDestroy(queue));
#endif
#else
        const char *backend = "CPU_REFERENCE_ONLY";
        for (int q = 0; q < query_count; ++q) distances[q] = (float)expected.distances[q];
        indices = expected.indices; risk = expected.risk;
        std::copy(expected.counts,expected.counts+3,counts);
#endif
        double elapsed = std::chrono::duration<double,std::milli>(
            std::chrono::steady_clock::now()-started).count();
        size_t mismatches = 0;
        double max_error = 0;
        for (int q = 0; q < query_count; ++q) {
            double error = std::fabs((double)distances[q]-expected.distances[q]);
            double tolerance = 1e-5 * std::max<double>(1.0,expected.distances[q]);
            bool valid = std::isfinite(distances[q]) && indices[q] >= 0 && indices[q] < point_count;
            double chosen_distance = 0;
            if (valid) for (int axis = 0; axis < 3; ++axis) {
                double difference = (double)queries[3*q+axis]-map[3*indices[q]+axis];
                chosen_distance += difference*difference;
            }
            if (!valid || error > tolerance ||
                std::fabs(chosen_distance-expected.distances[q]) > tolerance ||
                risk[q] != expected.risk[q]) ++mismatches;
            if (!std::isfinite(error)) max_error = std::numeric_limits<double>::infinity();
            else max_error = std::max(max_error,error);
        }
        for (int r = 0; r < 3; ++r) mismatches += counts[r] != expected.counts[r];
        if (!o.output.empty()) {
            std::ofstream file(o.output.c_str());
            if (!file) throw std::runtime_error("cannot write " + o.output);
            file << "query,x,y,z,nearest_index,distance_squared,risk\n";
            file.precision(9);
            for (int q = 0; q < query_count; ++q)
                file << q << ',' << queries[3*q] << ',' << queries[3*q+1] << ',' << queries[3*q+2]
                     << ',' << indices[q] << ',' << distances[q] << ',' << risk[q] << '\n';
        }
        std::printf("WORKLOAD=pointcloud_clearance\nBACKEND=%s\nINPUT=%s\nPOINTS=%d\nQUERIES=%d\n"
                    "SEED=%u\nRADIUS=%.9g\nKERNELS=%d\nCLEAR=%d\nWARNING=%d\nDANGER=%d\n"
                    "MAX_ABS_ERROR=%.9g\nMISMATCH=%zu\nACCELERATOR_PHASE_MS=%.6f\nRESULT=%s\n",
                    backend,o.map_file.empty()?"generated":"csv",point_count,query_count,o.seed,o.radius,
#if defined(POINTCLOUD_MLU) || defined(POINTCLOUD_COREX)
                    3,
#else
                    0,
#endif
                    counts[0],counts[1],counts[2],max_error,mismatches,elapsed,mismatches?"FAIL":"PASS");
        return mismatches ? 1 : 0;
    } catch (const std::exception &error) {
        std::fprintf(stderr,"POINTCLOUD_ERROR=%s\nRESULT=FAIL\n",error.what());
        return 2;
    }
}
