"""Run a selected version of the TiForge Harness."""

import argparse

from .core import candidate, outer, propose, regress, snapshot
from .engine import v00, v01, v02, v03, v04


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    versions = parser.add_subparsers(dest="version", required=True)
    v00.configure(versions.add_parser("v00", help="原有的双版本回归评测"))
    v01.configure(versions.add_parser("v01", help="开发版归档诊断与版本对照"))
    propose.configure(versions.add_parser("propose", help="从已有归档生成改动提案"))
    snapshot.configure(versions.add_parser("snapshot", help="记录和对比工作流配置快照"))
    candidate.configure(versions.add_parser("candidate", help="根据提案生成待导入的 AgentArts DSL"))
    outer.configure(versions.add_parser("outer-propose", help="从最近一次 v01 运行导出提案和候选 DSL"))
    regress.configure(versions.add_parser("regress", help="复跑低模量用例并保存版本差异与改进报告"))
    v02.configure(versions.add_parser("v02", help="三步执行 Harness 外环"))
    v03.configure(versions.add_parser("v03", help="分级回归、批准及回退的三步外环"))
    v04.configure(versions.add_parser("v04", help="合并基线与候选生成的两步外环"))
    args = parser.parse_args()
    return args.run(args, parser)


if __name__ == "__main__":
    raise SystemExit(main())
