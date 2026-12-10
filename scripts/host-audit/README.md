# 宿主机只读采集

- `collect_readonly_host.py`：PCI 设备、驱动绑定、IOMMU/SMMU、ACPI IORT 和相关启动日志。
- `collect_bmc_readonly.py`：本机 IPMI 管理控制器版本与管理网地址，不执行配置、重启或密码操作。

脚本将 JSON 写到标准输出；受保护的数据需要操作员在自己的终端使用 sudo。现场采集结果保存在本地 `dist/`，不提交 BMC 地址、凭据或完整宿主机日志。
