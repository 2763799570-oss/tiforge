# TiForge

## Harness v04 两步外环

从仓库根目录运行。先核对智果基线部署和本机 Runtime 地址。

```powershell
python -m harness v04 run
# 审查返回的 DSL，在智果导入并发布，确认 Runtime 指向候选
python -m harness v04 verify
```

`run` 采集基线并生成候选 DSL，`verify` 依次检查修复目标、固定回归和留出题。默认基线版本取自 `config.json`，可用 `--workflow-version` 和 `--candidate-version` 自选版本。

- [v04 的输入、输出与裁决](harness/README.md#harness-v04-两步外环)
- [单步运行、离线复评和快照登记](harness/README.md#单步运行)
- [历史版本](harness/README.md#附录历史版本)
- [Runtime 地址与凭据配置](logging/README.md)
