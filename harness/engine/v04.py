"""Prepare a candidate in one command and verify it after deployment."""

import sys
from pathlib import Path

from . import v01, v02, v03
from ..core import snapshot
from ..core.common import read_object


VERSION = "v04"
CASES = v02.CASES / "requirements-routing.jsonl"
HOLDOUT = v02.CASES / "holdout.local.jsonl"
TARGET = "REQ-01"


def deployment_note(note, label, replay):
    if replay or (note and note.strip()):
        return note
    print(f"请核对智果部署为 {label}，且本地 Runtime 地址指向该部署。确认后输入 y：", file=sys.stderr)
    try:
        confirmed = input().strip().casefold() in {"y", "yes"}
    except EOFError:
        confirmed = False
    if not confirmed:
        raise ValueError("部署尚未确认。交互确认后重试，或用 --deployment-note 提供实际核对记录。")
    return f"已交互确认智果部署 {label} 及本地 Runtime 地址。"


def prepare(args):
    args.cases = args.cases or CASES
    if args.cases.resolve() == CASES.resolve():
        args.run_case = args.run_case or TARGET
    if not args.run_case:
        raise ValueError("使用自定义 --cases 时，需要用 --run-case 选定本轮修改目标。")
    args.holdout = args.holdout or HOLDOUT
    if not args.holdout.is_file():
        raise ValueError(f"找不到留出套件 {args.holdout}。请放到默认路径，或通过 --holdout 指定文件。")
    args.workflow_version = snapshot.version_name(
        args.workflow_version or read_object(v03.ARCHIVE.parents[1] / "config.json")["workflow_version"]
    )
    if args.candidate_version:
        args.candidate_version = snapshot.version_name(args.candidate_version)
        if args.candidate_version.casefold() == args.workflow_version.casefold():
            raise ValueError("候选版本名必须与基线不同。")
    args.deployment_note = deployment_note(args.deployment_note, args.workflow_version, args.replay)
    baseline = v03.start(args)
    args.batch = Path(baseline["archive_directory"])
    result = v03.propose(args)
    return result | {
        "harness_version": VERSION,
        "baseline_status": baseline["status"],
        "baseline_report": str(args.batch / v01.REPORT_NAME),
        "target_case": args.run_case,
    }


def verify(args):
    args.batch = v03.round_path(args.batch, engine=VERSION, replay=bool(args.replay))
    state = read_object(args.batch / f"{VERSION}-round.json")
    path = args.batch / "outer-proposal.json"
    if not path.is_file():
        raise ValueError(f"最近的 v04 基线尚未生成提案：{args.batch}。")
    proposal = read_object(path)
    if proposal["status"] != "pending_import":
        raise ValueError(f"批次 {args.batch.name} 暂无待验收候选，请先查看 {path}。")
    label = state["workflow_version"] if args.rollback else proposal["candidate"]
    args.deployment_note = deployment_note(args.deployment_note, label, args.replay)
    return v03.verify(args)


def configure(parser):
    steps = parser.add_subparsers(dest="step", required=True)
    first = steps.add_parser("run", help="采集基线并直接生成候选 DSL")
    first.add_argument("--workflow-version", help="基线版本，默认读取 config.json")
    first.add_argument("--candidate-version", help="候选版本，省略时按批次自动命名")
    first.add_argument("--cases", type=Path, help=f"开发用例文件，默认 {CASES.name}")
    first.add_argument("--run-case", help=f"修复目标，默认开发套件使用 {TARGET}")
    first.add_argument("--holdout", type=Path, help=f"留出用例文件，默认 {HOLDOUT.name}")
    first.add_argument("--holdout-repeats", type=int, help="留出用例每版的复跑次数，默认 2")
    first.add_argument("--deployment-note", help="已确认部署的记录，省略时交互确认")
    first.add_argument("--replay", type=Path, help="离线开发基线归档")
    first.add_argument("--holdout-replay", type=Path, help="离线留出基线的复跑归档父目录")
    first.set_defaults(run=v03.cli, action=prepare, harness_version=VERSION)

    second = steps.add_parser("verify", help="候选部署后分级验收，或验证批准与回退")
    second.add_argument("--batch", type=Path, help="指定基线批次，省略时使用最近的 v04 基线批次")
    second.add_argument("--deployment-note", help="已确认部署的记录，省略时交互确认")
    second.add_argument("--review-note", help="已核对计划内守门环境变化的依据")
    second.add_argument("--reason", help="批准或回退的理由")
    second.add_argument("--replay", type=Path, help="离线开发候选或恢复部署的归档")
    second.add_argument("--holdout-replay", type=Path, help="离线留出复跑归档父目录")
    choice = second.add_mutually_exclusive_group()
    choice.add_argument("--approve", action="store_true", help="复验通过后登记接受版本")
    choice.add_argument("--rollback", action="store_true", help="恢复基线部署后复跑并登记回退")
    second.set_defaults(run=v03.cli, action=verify, harness_version=VERSION)
