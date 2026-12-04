"""Prepare a candidate in one command and verify it after deployment."""

import sys
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from . import v01, v02, v03
from ..core import holdout, holdout_agent, snapshot
from ..core.common import read_object, write_json
from ..core.evaluate import load_cases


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
    if args.replay and args.holdout is None:
        args.holdout = HOLDOUT
    if args.holdout is not None and not args.holdout.is_file():
        raise ValueError(f"找不到留出套件 {args.holdout}。回放时用 --holdout 指定原始用例文件。")
    if bool(args.replay) != bool(args.holdout_replay):
        raise ValueError("离线演练需要同时提供 --replay 和 --holdout-replay。")
    if args.holdout_repeats is not None and args.holdout_repeats < 2:
        raise ValueError("--holdout-repeats 至少为 2。")
    args.workflow_version = snapshot.version_name(
        args.workflow_version or read_object(v03.ARCHIVE.parents[1] / "config.json")["workflow_version"]
    )
    if args.candidate_version:
        args.candidate_version = snapshot.version_name(args.candidate_version)
        if args.candidate_version.casefold() == args.workflow_version.casefold():
            raise ValueError("候选版本名必须与基线不同。")
    args.deployment_note = deployment_note(args.deployment_note, args.workflow_version, args.replay)
    metadata = {"source": "replay_file" if args.replay else "provided_file"}
    if args.holdout is None:
        development = load_cases(args.cases, default_semantic=True)
        if args.run_case not in development:
            raise ValueError(f"用例不存在：{args.run_case}。")
        development = v02.freeze_suite(development)
        with TemporaryDirectory(prefix="tiforge-holdout-") as directory:
            args.holdout = Path(directory) / holdout.SUITE
            metadata = holdout_agent.generate(args.holdout, development)
            baseline = v03.start(args)
    else:
        baseline = v03.start(args)
    args.batch = Path(baseline["archive_directory"])
    suite_path = args.batch / holdout.SUITE
    write_json(args.batch / holdout_agent.SOURCE, metadata | {"suite_sha256": holdout.digest(suite_path)})
    result = v03.propose(args)
    return result | {
        "harness_version": VERSION,
        "baseline_status": baseline["status"],
        "baseline_report": str(args.batch / v01.REPORT_NAME),
        "holdout_cases": str(suite_path),
        "holdout_source": str(args.batch / holdout_agent.SOURCE),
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
    result = v03.verify(args)
    suite = args.batch / holdout.SUITE
    holdout_state = state.get("holdout")
    if holdout_state and suite.is_file():
        content = suite.read_bytes()
        if sha256(content).hexdigest() == holdout_state["suite_sha256"]:
            output = Path(result["archive_directory"])
            (output / holdout.SUITE).write_bytes(content)
            source = args.batch / holdout_agent.SOURCE
            if source.is_file():
                copyfile(source, output / holdout_agent.SOURCE)
    return result


def configure(parser):
    steps = parser.add_subparsers(dest="step", required=True)
    first = steps.add_parser("run", help="采集基线并直接生成候选 DSL")
    first.add_argument("--workflow-version", help="基线版本，默认读取 config.json")
    first.add_argument("--candidate-version", help="候选版本，省略时按批次自动命名")
    first.add_argument("--cases", type=Path, help=f"开发用例文件，默认 {CASES.name}")
    first.add_argument("--run-case", help=f"修复目标，默认开发套件使用 {TARGET}")
    first.add_argument("--holdout", type=Path, help=f"指定留出用例，线上默认由智能体生成，回放默认 {HOLDOUT.name}")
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
