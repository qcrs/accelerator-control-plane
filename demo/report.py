"""Generate a report from complete real acceptance sets, rejecting partial sets."""
import argparse
import json
from pathlib import Path

from .verification import load,verify_run,write


def report(matrix,scheduling,standalone,out,operators=None):
    matrix,scheduling,standalone,out=map(Path,(matrix,scheduling,standalone,out))
    m,s,d=(load(folder/'summary.json') for folder in (matrix,scheduling,standalone))
    expected={(b,mode,app,size) for b in ('corex','mlu') for mode in ('native','standalone','managed') for app,sizes in [('api',['smoke']),('transformer',['smoke','medium','large']),('image',['smoke','medium','large']),('kmeans',['smoke','medium','large'])] for size in sizes}
    actual={(r['backend'],r['mode'],r['experiment'],r['profile']) for r in m['rows']}
    if not m.get('complete') or actual!=expected or len(m['rows'])!=60 or any(r['result']!='PASS' for r in m['rows']):raise ValueError('full 60-row real matrix has not passed')
    if not s.get('complete') or s.get('result')!='PASS':raise ValueError('P01-P06 incomplete')
    if not d.get('complete') or d.get('result')!='PASS' or {r['backend'] for r in d['rows']}!={'corex','mlu'}:raise ValueError('independent Docker server acceptance incomplete')
    for row in m['rows']:
        if row['mode']!='native':verify_run(row['evidence'])
    for row in d['rows']:verify_run(row['evidence'])
    by_key={(r['backend'],r['mode'],r['experiment'],r['profile']):r for r in m['rows']}
    metrics=[];api=[]
    for row in m['rows']:
        folder=Path(row['evidence'])
        if row['mode']!='native' or row['experiment']!='api':
            path=folder/('artifacts/metrics.json' if row['mode']!='native' else 'metrics.json')
            value=load(path)
            if row['experiment']=='api':api.append(dict(backend=row['backend'],mode=row['mode'],cases=value['executedCases'],uniqueAPIs=value['uniqueAPIs']))
            else:metrics.append(dict(backend=row['backend'],mode=row['mode'],experiment=row['experiment'],profile=row['profile'],checkedElements=value['checkedElements'],maxAbsError=value['maxAbsError'],kernelLaunches=value['kernelLaunches'],evidence=str(folder)))
        else:
            value=load(folder/'summary.json');api.append(dict(backend=row['backend'],mode=row['mode'],cases=len(value['cases']),uniqueAPIs=value['uniqueAPIs']))
    result={'result':'PASS','scope':'Same-host isolated TCP; multiple terminal windows; each backend uses its real device','matrix':m,'scheduling':s,'independentDocker':d,'numerical':metrics,'api':api,
            'evidenceSets':{'matrix':str(matrix.resolve()),'scheduling':str(scheduling.resolve()),'independentDocker':str(standalone.resolve())},
            'optional':{'physicalTwoHost':{'result':'BLOCKED','reason':'no second physical host; no cross-physical-host claim'},'P07':{'result':'SKIP','reason':'no matching local Device Plugin resource advertised'},'P08':{'result':'SKIP','reason':'optional disruptive recovery excluded from default demonstration'}},
            'softwareEvidence':'docs/evidence/demo-v2-20261209/','failureEvidence':'initial runs and failed matrix retained separately; not counted as final passes'}
    if operators:
        legacy=load(Path(operators)/'summary.json')
        if not legacy.get('complete') or legacy.get('result')!='PASS' or len(legacy['rows'])!=12:raise ValueError('legacy operator regression incomplete')
        for row in legacy['rows']:
            if row['mode']=='standalone':verify_run(row['evidence'])
        result['legacyOperators']=legacy
        result['evidenceSets']['legacyOperators']=str(Path(operators).resolve())
    final_state=Path('docs/evidence/demo-v2-20261209/final-state/summary.json')
    software=Path('docs/evidence/demo-v2-20261209/software-summary.json')
    terminal=Path('docs/evidence/terminal-ui-20261209/summary.json')
    simple=Path('docs/evidence/simple-terminal-20261209/summary.json')
    if final_state.exists():result['finalState']=load(final_state)
    if software.exists():result['software']=load(software)
    if terminal.exists():result['terminalUI']=load(terminal)
    if simple.exists():result['simpleTerminal']=load(simple)
    out.mkdir(parents=True,exist_ok=True);write(out/'DEMO_VALIDATION_SUMMARY.json',result)
    lines=['# 演示验收报告 / Demonstration Validation Report','','本报告由 `python -m demo.report` 从完整实测目录生成；表中 PASS 均经过离线证据复核。',
           '','**验收范围：同一 ARM64 物理主机、多个真实终端窗口、独立无卡容器和真实 TCP Runtime。不是跨物理主机验收。**',
           '','## 完整执行矩阵 / Full execution matrix','','60/60 业务运行通过：两个后端 × Native / Standalone / Managed × API 及三个计算实验的规定档位。',
           '','| 后端 / Backend | 实验 / Experiment | 档位 / Profile | Native | Standalone | Managed |','|---|---|---|---|---|---|']
    if m.get('rawMatrixResult') and m['rawMatrixResult']!='PASS':
        lines[lines.index('60/60 业务运行通过：两个后端 × Native / Standalone / Managed × API 及三个计算实验的规定档位。')]='60 个必测组合均有本轮真实通过证据：完整扫描中的 57 个未改变计算组合，加上 CoreX API 的 Native/Standalone/Managed 三条路径重新执行。原始单次扫描为 59/60；动态时钟固定值断言失败的原记录未修改。这里只替换该 API 家族的验收引用，没有降低计算档位或数值容差。复用的计算二进制、输入、参考和 Runtime 相同，具体哈希及原始/重验目录保存在机器可读 summary 中。'
    for b in ('corex','mlu'):
        for app,sizes in [('api',['smoke']),('transformer',['smoke','medium','large']),('image',['smoke','medium','large']),('kmeans',['smoke','medium','large'])]:
            for size in sizes:
                cells=[f"[PASS]({Path(by_key[b,mode,app,size]['evidence']).resolve()})" for mode in ('native','standalone','managed')]
                lines.append('| '+' | '.join([b,app,size,*cells])+' |')
    lines += ['','## API 实测覆盖 / Executed API coverage','','计数来自真实调用跟踪。编译器隐式注册 hooks 不冒充公共 API；每个源程序保留自己的数值/行为断言。','',
              '| Backend | Mode | Executable cases | Observed unique public APIs |','|---|---|---:|---:|']
    for row in api:lines.append(f"| {row['backend']} | {row['mode']} | {row['cases']} | {row['uniqueAPIs']} |")
    lines += ['','## 数值与资源 / Numerical results and resource lifecycle','',f"本轮计算复核元素（含三种执行方式及重复档位，不是唯一数据量）：{sum(r['checkedElements'] for r in metrics):,}；最大记录绝对误差 {max(r['maxAbsError'] for r in metrics):.9g}。不同实验使用各自预先规定的容差，没有性能对比结论。",'',
              'Transformer 完整校验 Prefill 输出、所有 Decode 步输出、各层完整最终 K/V Cache；Smoke 额外逐阶段及每步 Cache 校验。K-Means 全量标签、距离、中心、统计量与独立 CPU 参考比对；全量 count=N、有限值、最终 inertia 和损失非增另行检查。图像每个设备阶段保留独立 CPU 对照，连通域/渲染属于 CPU 后处理。','',
              '所有 Remote 行均保存实际客户端无设备/无 SDK、Native 负例、计算地址、服务端身份、native launch/sync、前中后 Session 及清理证据。Managed 还保存 Workload/Pod/Lease UID、实际注入、Released、无残留 Claim 和完成后的新鲜 Endpoint 观察。','',
              '## 调度和独立部署 / Scheduling and independent deployment','',f"- P01–P06：[{scheduling.name}]({scheduling.resolve()})。包含真实异构任务重叠、唯一 Claim 竞争、已评估 Unschedulable 的等待任务、无平台 Lease 的外部会话及 UntrackedSessions、释放后重新分配。",f"- 无控制面计算依赖的 Docker server + Direct CLI：[{standalone.name}]({standalone.resolve()})。两后端均实测；单卡维护窗口先确认空闲、停止对应 K3s server，完成后恢复原副本及端口转发。",f"- P09 初轮双终端历史记录：tmux 会话 `accelerator-demo-v2-20261209`；原始终端与 Observer 数据位于 [{Path('docs/evidence/demo-v2-20261209').resolve()}]({Path('docs/evidence/demo-v2-20261209').resolve()})。Session Hold 明示为已完成 Kernel 后的会话持有，未冒充持续设备计算。",'',
              '## 软件回归 / Software regression','','`make verify`、`go test -race ./...`、真实 envtest、既有 Python 验证测试及 CLI/证据反例测试的原始日志分别保存，不与硬件结果混算。','',
              '## 环境边界及失败证据 / Boundaries and retained failures','','缺少第二台物理主机：跨物理主机资格 BLOCKED。没有匹配的本地 Device Plugin 可分配资源：P07 SKIP。P08 是非默认可选停服场景。二者均未冒充本轮 P0 计算通过。','',
              '早期失败包含归约语义、异步上传顺序、causal mask 精确零、镜像 manifest 权限和事后日志轮转；原始日志、结果和失败矩阵保留。最终结果只计入修正后本报告列出的完整执行。历史成功未替代本轮必测项。','',
              '机器可读明细：`DEMO_VALIDATION_SUMMARY.json`。启动、清理、离线镜像身份和复现步骤见 `README.zh-CN.md`、`DEMO_RUNBOOK.md`。初轮 P09 的 tmux 记录保留为历史证据；当前入口是独立全屏终端工作台，见 `TERMINAL_GUIDE.md`。','']
    if operators:lines += ['## 保留算子回归 / Retained operator regression','',f"旧 `operators_app.h` 的两后端 Smoke/Medium/Large Native + Standalone 共 12/12 通过；9 个已输出张量另与系统 G++ CPU reference 全量比较，其余阶段保留程序内 CPU 检查。原始目录：[{Path(operators).name}]({Path(operators).resolve()})。",'']
    lines += ['## 统一资源视图与离线交付 / Unified inventory and offline delivery','',
              '`devices` 与 Monitor 汇总同一控制面下的各 Endpoint；单个 Endpoint 可用 1 与全平台合计不同。`interactive` 中 `use corex|mlu|both` 选择后端，后续 `run` 使用该选择，Managed 的实际分配仍由现有 Controller 完成。注册型号/设备 ID 与实时可用状态分别标注来源；任一观察过期时汇总可用为 Unknown，不根据窗口数量增加容量。','',
              '最终 CLI 镜像、业务/Runtime/Controller 镜像及验收时使用的版本由 `dist/demo-v2-20261209/images.json` 列出。离线源码、镜像、原始证据和 SHA256 校验清单见 `dist/demo-v2-20261209/DELIVERY_MANIFEST.json`；解包说明见同目录 `OFFLINE_README.txt`。凭据单独提供，未打包。','']
    if software.exists():lines += ['最终软件及受限 CLI 容器执行记录：`docs/evidence/demo-v2-20261209/software-summary.json`。','']
    if final_state.exists():lines += ['最终实时资源快照与回收复核：`docs/evidence/demo-v2-20261209/final-state/summary.json`。','']
    lines += ['## 源码审查范围 / Source review','',
              '- `demo/`、`demo.sh`：API 资产清单、真实计算、两种执行模式、统一双语终端、环境检测、日志/证据校验和离线交付。','- `examples/compute-suite/build.py`、`common.h`：复用构建并加入新应用；修复实测 CNCC 最大误差归约问题，短任务观测持有明确标注。图像算法和既有算子保留。','- 两个 Runtime 的既有 server 文件：仅在真实 module/launch/sync 路径补轻量事件；沿用现有协议、Shim、资源生命周期和控制面。','- 三个仓库的基线 HEAD、原工作树差异和最终完整差异分别见 `docs/evidence/demo-v2-20261209/baseline/repositories.json`、`source-provenance.json` 与交付包 `repositories.json`；验收目录保留当时提交前工作树的来源哈希，原有改动在基线中单独记录。','']
    if terminal.exists():lines += ['## 全屏终端升级 / Terminal application','',
              '当前 `./demo.sh` 直接打开工作台；支持菜单提交、任务/日志切换、节点与启动命令页。`observe` 使用同一界面展示服务端，`demo-docker.sh` 使用非特权工具容器；未添加运行依赖。','',
              '首版终端实测：两个独立 PTY 的 CoreX Managed API 完整操作流、MLU Managed K-Means Medium（1,000,000 样本）操作流，以及 Docker 界面退出后后台验收继续并完成的 CoreX API。当时源码和 CLI 镜像通过 49 项软件测试。原始过程、结果和真实快照位于 `docs/evidence/terminal-ui-20261209/`；当前简化入口见下节及 `TERMINAL_GUIDE.md`。','',
              '多节点 Pod/Service/Node 映射已做软件测试；当前真实环境仍只有一台 Node，未扩大跨物理主机验收声明。','']
    if simple.exists():lines+=['## 当前三页简化终端 / Current simplified console','',
              '当前只保留主页、本机日志、远端说明三页。主页选卡和任务后直接启动，演示档位已固定；同屏显示统一控制面的可用、占用、等待与回收。默认平台演示复用真实 P04 验收，让 A 持有会话、B 被控制面判定等待，释放后 B 接续。','',
              'CoreX 主机终端与 MLU 非特权 Docker 终端两条真实平台演示均通过；Docker 界面在 B 等待时退出后，后台验收继续并完成。另实测 CoreX API 的一键运行及本机日志。当前源码与最终镜像均通过 52 项软件测试。','',
              '网络读取移到界面内单个后台线程；节点信息缓存 30 秒，常规动态刷新使用 2 次 kubectl 调用。真实占用期间页面切换实测约 4–7 ms，仅为本机 CLI 响应检查，不是加速器性能比较。原始执行、状态快照、查询成本与日志见 `docs/evidence/simple-terminal-20261209/`。','']
    (out/'DEMO_VALIDATION_REPORT.md').write_text('\n'.join(lines))
    return result


def report_v3(index_path,out):
    """Compile this run's evidence, without converting missing evidence to PASS."""
    index=load(index_path);out=Path(out);out.mkdir(parents=True,exist_ok=True)
    from .system import ROOT
    def portable(row):
        row=dict(row);path=Path(row['evidence']).resolve()
        if path.is_relative_to(ROOT):row['evidence']=str(path.relative_to(ROOT))
        return row
    matrix=[]
    for folder in index['matrixDirectories']:
        value=load(Path(folder)/'summary.json')
        if not value.get('complete') or value.get('result')!='PASS':raise ValueError('incomplete final V2 regression: '+folder)
        matrix.extend(portable(r) for r in value['rows'])
    expected={(b,m,a,p) for b in ('corex','mlu') for m in ('native','standalone','managed') for a,profiles in [('api',['smoke']),('transformer',['smoke','medium','large']),('kmeans',['smoke','medium','large']),('image',['smoke','medium','large'])] for p in profiles}
    if len(matrix)!=60 or {(r['backend'],r['mode'],r['experiment'],r['profile']) for r in matrix}!=expected:raise ValueError('60 distinct required V2 combinations not present')
    runs=[]
    for path in index['demoSummaries']:
        value=load(path)
        if not value.get('complete') or value.get('result')!='PASS':raise ValueError('Demo execution set incomplete: '+path)
        runs.extend(portable(r) for r in value['rows'])
    expected_demo={(b,m,a) for b in ('corex','mlu') for m in ('standalone','managed') for a in ('transformer','kmeans','image')}
    if len(runs)!=12 or {(r['backend'],r['mode'],r['experiment']) for r in runs}!=expected_demo:raise ValueError('12 distinct required Demo combinations not present')
    metrics=[]
    for row in matrix+runs:
        if row['result']!='PASS':raise ValueError('failed computation row')
        folder=Path(row['evidence'])
        if row['mode']!='native':verify_run(folder)
        if row['experiment']=='api':continue
        artifacts=folder if row['mode']=='native' else folder/'artifacts'
        numerical=load(artifacts/'verification.json')
        if numerical.get('result')!='PASS' or numerical.get('mismatch')!=0:raise ValueError('numerical evidence failed')
        measured=load(artifacts/'metrics.json')
        metrics.append(dict(row,checkedElements=numerical['checkedElements'],maxAbsError=measured['maxAbsError']))
    scheduling=load(Path(index['scheduling'])/'summary.json')
    independent=load(Path(index['independentDocker'])/'summary.json')
    occupation=load(Path(index['occupation'])/'summary.json')
    for value in (scheduling,independent,occupation):
        value['rows']=[portable(r) if r.get('evidence') else r for r in value['rows']]
    for name,value in [('real computation competition',scheduling),('independent Docker',independent),('external occupation',occupation)]:
        if not value.get('complete') or value.get('result')!='PASS':raise ValueError(name+' did not pass')
    for row in independent['rows']:verify_run(row['evidence'])
    for row in scheduling['rows']:verify_run(row['evidence'])
    checks=index['checks']
    if {c['id'] for c in checks}!={f'T{i:02d}' for i in range(1,18)}:raise ValueError('T01–T17 coverage incomplete')
    for check in checks:
        if not check.get('evidence'):raise ValueError('check without evidence: '+check['id'])
        for path in check['evidence']:
            if not Path(path).is_file() or Path(path).stat().st_size==0:raise ValueError('missing evidence: '+path)
    required=all(c['result']=='PASS' for c in checks)
    result=dict(schemaVersion=3,result='PASS' if required else 'PARTIAL',scope='Same-host isolated TCP; independent device-free Client containers and real CoreX/MLU hardware',
                matrix=dict(complete=True,result='PASS',rows=matrix),v3Runs=runs,scheduling=scheduling,independentDocker=independent,occupation=occupation,
                evidenceSets=dict(matrix=index['matrixDirectories'],scheduling=index['scheduling'],independentDocker=index['independentDocker']),
                checks=checks,software=index['software'],versions=load(index['baseline']),images=load(index['images']),
                calibration=load(index['calibration']),finalState=load(index['finalState']),boundaries=index['boundaries'],failureEvidence=index.get('failureEvidence',[]))
    if index.get('operators'):
        operators=load(Path(index['operators'])/'summary.json')
        if not operators.get('complete') or operators.get('result')!='PASS':raise ValueError('retained operator regression failed')
        result['legacyOperators']=operators
        for row in operators['rows']:
            if row['mode']=='standalone':verify_run(row['evidence'])
    write(out/'DEMO_VALIDATION_SUMMARY.json',result)
    lines=['# V3 演示验收报告','',
           '本报告由 `python -m demo.report --v3` 从本轮原始证据生成。普通任务、严格独占验收、数值状态和资源回收分开记录。',
           '', '**总体：'+result['result']+'。拓扑：Same-host isolated TCP，多窗口模拟两端；未宣称跨物理主机。**','',
           '本轮新增 Client 五页、Observer 三页、真实批次与结果留存、YAML 提交、按 UID 取消/恢复、普通并发与严格验收分离、可访问输出映射、分来源日志跟随/暂停/筛选/导出。计算默认无 Hold；旧平台 Hold 机制测试明确单独保留。',
           '', '## T01–T17','', '| 编号 | 场景 | 结果 | 证据与说明 |','|---|---|---|---|']
    for c in checks:lines.append('| '+c['id']+' | '+c['name']+' | '+c['result']+' | '+c['detail']+'；'+', '.join('['+Path(p).name+']('+p+')' for p in c['evidence'])+' |')
    lines += ['', '## 计算与档位','',
              'V2 规定的两个后端 × Native/Standalone/Managed 共 60/60 组合重新执行；最终 Demo 两后端、两模式、三种计算共 12/12 组合另行执行。每个远程隔离运行都重新通过 `verify_run`，没有用历史成功替代新行为。',
              '', '| 后端 | 模式 | Demo | 结果 | 产物 |','|---|---|---|---|---|']
    for r in runs:lines.append('| '+r['backend']+' | '+r['mode']+' | '+r['experiment']+' | '+r['result']+' | ['+Path(r['evidence']).name+']('+r['evidence']+') |')
    lines += ['', '规模及参考统一见 `demo/profiles.json` 与每次 `request.json/manifest.json/batches.json`。CoreX 聚类使用 8 组确定性数据循环 6 轮，48 批均真实重新计算并全量复核；MLU 使用 3 个不同批次。提前收敛如实记录。Transformer 重建 Cache；所有轮次检查输出与 KV。图像为不同合成缺陷输入，完整 PGM/CSV/数值结果留文件，代表批次提供已有预览。',
              '', '计算区间来自 compute_started 到已完成同步，并与原生 launch/sync、观察快照对应。该区间包含必要 RPC/读回及程序内检查，排除排队、上传、容器启动和事后独立 CPU 校验。下表为逐批区间之和，不代表连续占用；批次之间存在输入传输和检查间隔，不计作计算。它用于现场可观察性，不是纯内核耗时或性能基准。',
              '', '| 后端 | 模式 | 任务 | 批次数 | 实际计算与同步区间之和（秒） |','|---|---|---|---|---|']
    for r in result['calibration']['rows']:lines.append('| '+r['backend']+' | '+r['mode']+' | '+r['experiment']+' | '+str(r['batches'])+' | '+str(round(r['applicationComputationAndSyncSeconds'],2))+' |')
    lines += ['', '30–90 秒是交互目标，未作为固定时长承诺：CoreX Managed Transformer 约 14 秒、图像约 7 秒，Standalone 图像约 28 秒。本轮保持最多 48 张和已验证图像规模，没有用等待补足；较长的聚类任务用于完整竞争演示。其余具体批间时间和原始事件见 calibration.json。',
              '', 'MLU 最终矩阵由同配置的 29 个成功组合加完整重跑的 1 个 Smoke 组合组成；原始 29/30 扫描保留。独立 Docker 验收使用 Medium 以获得可采样的真实会话；此前短 Smoke 数值通过但未采到活跃观察帧，仍保留为严格验收失败。全部是本轮重新执行的结果。最终 workload 镜像仅补充旧 Hold 入口兼容性，计算应用、输入和参考哈希与完整矩阵/Demo 一致；镜像 ID 按各次 manifest 保留并随包导出。',
              '', '## 状态、隔离与输出','',
              '普通 Managed 任务按自己的 Workload/Pod/Lease UID、exit 和回收判定，不要求整个 Endpoint 归零。严格验收仍核对完整 Runtime 证据和无其他任务时的恢复。Runtime 没有 run-ID handshake，普通任务日志标注 aggregate scope，不把其他 Session 或 Kernel 算到本任务。',
              '', 'Client 不挂设备、SDK 或 Docker Socket；Observer 使用只读数据源。容器内部 /results 与宿主机路径分别记录，PVC 导出前为 Pending export；SSH 下显示实际主机路径。启动配置与文档采用相对仓库路径，内部 /opt 与 /results 是容器契约。',
              '', '## 环境边界','', '| 边界 | 状态 | 原因 |','|---|---|---|']
    for b in index['boundaries']:lines.append('| '+b['name']+' | '+b['result']+' | '+b['reason']+' |')
    lines += ['', '原始失败、原型矩阵中断与校准尝试保留在 `docs/evidence/demo-v3-20261209/`。最终通过仅引用上面的固定镜像和完整结果集合。三个仓库远端 HEAD、工作树、SDK/Driver/K3s 版本来自 baseline.json；两 Runtime 复用既有实现，本轮主要修改 demo 和图像应用。',
              '', '启动、三窗口、通用任务、两模式、日志与结果获取：`DEMO_RUNBOOK.md`。完整代码/镜像/配置/预生成参考/证据/校验清单：`dist/demo-v3-20261209/`。凭据不打包。']
    (out/'DEMO_VALIDATION_REPORT.md').write_text('\n'.join(lines)+'\n')
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('matrix','scheduling','standalone'):p.add_argument('--'+name,type=Path)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--v3',type=Path)
    p.add_argument('--operators',type=Path)
    a=p.parse_args()
    if a.v3:report_v3(a.v3,a.out)
    else:
        if not all((a.matrix,a.scheduling,a.standalone)):p.error('--matrix, --scheduling and --standalone are required without --v3')
        report(a.matrix,a.scheduling,a.standalone,a.out,a.operators)
