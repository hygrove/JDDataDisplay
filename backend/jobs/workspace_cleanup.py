# -*- coding: utf-8 -*-
"""工作区清理（workspace cleanup）：删调试产物、轮转日志、清理已关闭 feature 的 .scratch 产物。

为什么需要它：
    `.scratch` 里的无头浏览器 profile（`edge-*`）每次 CDP 调试都留一份（几十到几百 MB），
    叠加截图 / 探针 / 测试 DB / 构建缓存，项目体积无界膨胀。而「删错一个文件」在这里
    可能是静默的（删 `frontend/dist` 让 8000 打不开、删 `app.db` 丢业务数据）。
    所以本模块只删**规则白名单**命中的可再生产物；红线区（数据源 / 生产库 / 生产 dist /
    venv）用绝对前缀保护，任何规则命中都会被拒并记进报告。

三态（与 organize / inventory_retention 同款）：
    off / dry-run（默认）/ on；`on` 必须显式 `--yes`（`--logs-only` 除外——日志可再生，
    供定时任务无人值守用）。默认 dry-run，先出报告人工过目再转 on。

删除分层（ADR-0024 口径）：能再生的硬删；不能再生的（DB 历史备份）进回收站。

用法：
    python -m backend.jobs.workspace_cleanup                       # 无参数 → 交互菜单
    python -m backend.jobs.workspace_cleanup --mode dry-run        # 先出报告，不删任何东西
    python -m backend.jobs.workspace_cleanup --mode on --yes       # 真删（全量）
    python -m backend.jobs.workspace_cleanup --logs-only --mode on # 只轮转日志（7 天）
    双击项目根 clean_workspace.bat 即进入上面的交互菜单（Windows 双击入口）。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import config
from .organize import to_recycle_bin

# 项目根（backend/jobs/ 的上两级）。
ROOT = Path(__file__).resolve().parents[2]

MODE_OFF = "off"
MODE_DRY_RUN = "dry-run"
MODE_ON = "on"
VALID_MODES = (MODE_OFF, MODE_DRY_RUN, MODE_ON)

# 报告落盘目录（logs/cleanup/），报告自身按 7 天轮转（与 ADR-0024 口径一致）。
REPORT_DIR_NAME = "cleanup"
REPORT_RETENTION_DAYS = 7

# 已关闭 feature 的标记：`.scratch/<feature>/.done`（空文件即可）。
DONE_MARKER = ".done"
# 生命周期清扫时**永不删**的文件 / 目录（相对 feature 目录）。
KEEP_IN_FEATURE = {".done", "SPEC.md", "spec.md", "issues", "map.md", "STATUS.md"}


@dataclass(frozen=True)
class Rule:
    """一条清理规则：用什么 glob 匹配、硬删还是回收站、最少保留几天。"""

    key: str
    pattern: str          # 相对项目根的 glob（含 `**` 可递归）
    kind: str             # "hard"（可再生，硬删）| "trash"（进回收站）
    min_age_days: int     # 文件/目录最新修改距今不足 N 天则跳过（保护正在做的活）
    is_dir: bool = False  # 目标是不是目录（目录用 rmtree）
    keep_newest: int = 0  # >0 时按 mtime 保留最新 N 份、只删更早的
    why: str = ""


# ---- 规则白名单：只有这里列出的东西才可能被删 ----
# `.scratch` 里的无头浏览器 profile 是体积大头（实测约 1.9G），min_age=0 + 占用检测兜底。
LOG_RULES = (
    Rule("logs", "logs/*.log", "hard", 7, why="服务/刷新日志，只留最近 7 天"),
    Rule("cleanup-md", "logs/cleanup/report-*.md", "hard", 7, why="清理报告自身轮转"),
    Rule("cleanup-json", "logs/cleanup/report-*.json", "hard", 7, why="清理报告自身轮转"),
)

SCRATCH_RULES = (
    Rule("edge-profiles", ".scratch/**/edge-*", "hard", 0, is_dir=True,
         why="无头浏览器 --user-data-dir 残留，可再生"),
    Rule("scratch-png", ".scratch/**/*.png", "hard", 3, why="调试截图"),
    Rule("scratch-log", ".scratch/**/*.log", "hard", 3, why="CDP/隔离服务的调试日志"),
    Rule("scratch-db", ".scratch/**/*.db", "hard", 3, why="验证用 DB 副本（生产库不在此）"),
    Rule("scratch-mjs", ".scratch/**/*.mjs", "hard", 7, why="一次性 CDP 探针脚本"),
    Rule("scratch-pycache", ".scratch/**/__pycache__", "hard", 0, is_dir=True,
         why="字节码缓存，Python 自动重建"),
)

CACHE_RULES = (
    Rule("pycache-backend", "backend/**/__pycache__", "hard", 0, is_dir=True,
         why="字节码缓存，自动重建"),
    Rule("pycache-scripts", "scripts/**/__pycache__", "hard", 0, is_dir=True,
         why="字节码缓存，自动重建"),
    Rule("node-cache", "frontend/node_modules/.cache", "hard", 0, is_dir=True,
         why="Vite/构建缓存，npm run build 自动重建"),
    Rule("tsbuildinfo", "frontend/tsconfig.tsbuildinfo", "hard", 0,
         why="TS 增量编译缓存，自动重建"),
)

MISC_RULES = (
    Rule("playwright-cli", ".playwright-cli", "hard", 7, is_dir=True,
         why="CDP 调试的 console 日志与页面快照"),
    Rule("preview", "preview", "hard", 7, is_dir=True,
         why="一次性预览页，可再生"),
    Rule("db-backups", "backend/app/data/app.db.bak-*", "trash", 7, keep_newest=1,
         why="DB 历史备份，留最新 1 份、其余进回收站"),
)

FULL_RULES = LOG_RULES + SCRATCH_RULES + CACHE_RULES + MISC_RULES

# ---- 红线：绝对前缀保护（相对项目根）。任何候选落在这下面（或等于它）都会被拒。----
PROTECTED_REL = [
    "ResourceData",                  # 业务源表 + 商品图（删了丢数据，不可再生）
    "sample_data",                   # 脱敏样例（git 跟踪）
    ".venv",                         # 运行时（删了后端起不来）
    ".git",                          # 版本库
    "frontend/dist",                 # 8000 端口正在服务的生产页面
    "docs",                          # 规则 / ADR
    ".workbuddy",                    # 工作记忆
    ".codebuddy",
    ".env",                          # 密钥
    "backend/app/data/app.db",       # 生产库（只保护本体，.bak-* 走规则）
    "logs/tray.lock",                # 托盘进程的 PID 锁（删了可能双起）
]


@dataclass
class Item:
    """一个待处理候选。"""

    path: Path
    rule: Rule
    size: int
    age_days: int


def resolve_mode(explicit: str | None = None) -> str:
    """解析执行模式：显式参数 > 环境变量 `JD_CLEANUP` > 默认 dry-run。非法值回退 dry-run。"""
    raw = explicit if explicit is not None else getattr(config, "CLEANUP_MODE", MODE_DRY_RUN)
    return raw if raw in VALID_MODES else MODE_DRY_RUN


def _iter_matches(root: Path, rule: Rule):
    """按规则的 glob 产出命中的文件或目录。"""
    for p in root.glob(rule.pattern):
        if rule.is_dir and p.is_dir():
            yield p
        elif not rule.is_dir and p.is_file():
            yield p


def _mtime_max(p: Path) -> float:
    """目录取内部最新文件 mtime（避免删掉仍被写入的目录），文件取自身 mtime。"""
    if p.is_dir():
        ts = [f.stat().st_mtime for f in p.rglob("*") if f.is_file()]
        return max(ts) if ts else p.stat().st_mtime
    return p.stat().st_mtime


def _size(p: Path) -> int:
    if p.is_dir():
        return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
    return p.stat().st_size


def _age_days(p: Path, now: datetime) -> int:
    return max(0, int((now - datetime.fromtimestamp(_mtime_max(p))).total_seconds() // 86400))


def _is_protected(p: Path, root: Path) -> bool:
    """p 是否落在红线区内（自身等于保护项，或保护项是其祖先目录）。锚点随 root 走，便于测试。"""
    r = p.resolve()
    for rel in PROTECTED_REL:
        q = (root / rel).resolve()
        if r == q or q in r.parents:
            return True
    return False


def _is_locked(p: Path) -> bool:
    """Windows 下用「重命名再改回」试探是否被进程占用（打开中的文件/目录不可重命名）。"""
    probe = p.with_name(p.name + ".wbcln-probe")
    try:
        p.rename(probe)
    except OSError:
        return True
    try:
        probe.rename(p)
    except OSError:
        return True
    return False


def _kill_holders(path: Path) -> int:
    """只杀「命令行里明确带着该 profile 绝对路径」的 edge/chrome 进程，绝不无差别杀浏览器。"""
    target = str(path.resolve()).replace("'", "''")
    script = (
        "$c = Get-CimInstance Win32_Process -Filter \"Name='msedge.exe' or Name='chrome.exe'\"; "
        f"$hits = $c | Where-Object {{ $_.CommandLine -like '*{target}*' }}; "
        "$hits | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; "
        "$hits.Count"
    )
    try:
        cp = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=30,
        )
        return int(cp.stdout.strip() or "0")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0


def _rmtree_onerror(func, path, _exc):
    """rmtree 遇只读文件时先加写权限再重试。"""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def build_plan(root: Path, rules, now: datetime) -> tuple[list[Item], list[tuple[Path, str]]]:
    """纯判定（无删除）：产出「待删」与「跳过（含原因）」两份清单，供报告与真删复用。"""
    selected: list[Item] = []
    skipped: list[tuple[Path, str]] = []
    for rule in rules:
        matches = list(_iter_matches(root, rule))
        if rule.keep_newest > 0:
            matches.sort(key=_mtime_max, reverse=True)
            matches = matches[rule.keep_newest:]
        for p in matches:
            if _is_protected(p, root):
                skipped.append((p, "protected"))
                continue
            age = _age_days(p, now)
            if age < rule.min_age_days:
                skipped.append((p, f"too-new({age}d)"))
                continue
            selected.append(Item(p, rule, _size(p), age))
    return selected, skipped


def execute(items: list[Item], kill_locked: bool) -> tuple[list[Item], list[tuple[Path, str]]]:
    """真删（仅 on 模式调用）。占用探测兜底，锁定的跳过（或 --kill-locked 窄杀后重试）。"""
    deleted: list[Item] = []
    failed: list[tuple[Path, str]] = []
    for it in items:
        if _is_locked(it.path):
            if not kill_locked:
                failed.append((it.path, "locked"))
                continue
            _kill_holders(it.path)
            time.sleep(0.5)
            if _is_locked(it.path):
                failed.append((it.path, "still-locked"))
                continue
        try:
            if it.rule.kind == "trash":
                to_recycle_bin(it.path)
            elif it.rule.is_dir:
                shutil.rmtree(it.path, onerror=_rmtree_onerror)
            else:
                it.path.unlink()
            deleted.append(it)
        except OSError as e:  # noqa: BLE001 —— 单个文件失败不中断整批
            failed.append((it.path, f"error:{e}"))
    return deleted, failed


def _scratch_lifecycle(root: Path, now: datetime) -> list[Item]:
    """`.scratch/<feature>/` 生命周期：带 `.done` 标记且最后修改 > 7 天的 feature，
    删掉除 `SPEC.md` / `issues/` / 标记文件外的所有产物（硬删，可再生）。"""
    out: list[Item] = []
    scratch = root / ".scratch"
    if not scratch.is_dir():
        return out
    for feat in scratch.iterdir():
        if not feat.is_dir() or not (feat / DONE_MARKER).exists():
            continue
        if _age_days(feat, now) < 7:
            continue
        for child in feat.iterdir():
            if child.name in KEEP_IN_FEATURE:
                continue
            if _is_locked(child):
                continue
            out.append(Item(child, Rule("scratch-done", str(child), "hard", 0, is_dir=child.is_dir(),
                                        why="feature 已关闭，清产物"), _size(child), _age_days(child, now)))
    return out


def _render_md(r: dict) -> str:
    lines = [
        f"# 工作区清理报告",
        f"- 生成时间：{r['generated_at']}",
        f"- 模式：{r['mode']}（{'dry-run 仅报告，未删除' if r['mode'] != MODE_ON else 'on 已真删'}）",
        f"- 范围：{'仅日志轮转' if r['logs_only'] else '全量'}；kill-locked：{r['kill_locked']}",
        f"- 待删 {len(r['selected'])} 项 / {r['total_bytes']} 字节",
        "",
        "## 待删清单（前 200 条）",
    ]
    for it in r["selected"][:200]:
        lines.append(f"- {it['rel']}  {it['size']}B  {it['age_days']}d  [{it['rule']}/{it['kind']}]")
    if r["deleted"]:
        lines += ["", "## 已删除", *(f"- {it['rel']}  {it['size']}B" for it in r["deleted"])]
    if r["failed"]:
        lines += ["", "## 跳过 / 失败", *(f"- {rel}  {reason}" for rel, reason in r["failed"])]
    if len(r["selected"]) > 200:
        lines.append(f"- … 共 {len(r['selected'])} 项，其余从略")
    return "\n".join(lines) + "\n"


def _report_dir(root: Path) -> Path:
    return root / "logs" / REPORT_DIR_NAME


def run(root: Path = ROOT, mode: str | None = None, logs_only: bool = False,
        kill_locked: bool = False, yes: bool = False) -> dict:
    """执行一次清理（dry-run 或 on），并把报告写到 logs/cleanup/report-YYYY-MM-DD.{md,json}。"""
    mode = resolve_mode(mode)
    rules = LOG_RULES if logs_only else FULL_RULES
    now = datetime.now()

    selected, skipped = build_plan(root, rules, now)
    selected += _scratch_lifecycle(root, now)

    deleted: list[Item] = []
    failed: list[tuple[Path, str]] = []
    if mode == MODE_ON:
        deleted, failed = execute(selected, kill_locked)

    report = {
        "generated_at": now.isoformat(timespec="seconds"),
        "mode": mode,
        "logs_only": logs_only,
        "kill_locked": kill_locked,
        "total_bytes": sum(i.size for i in selected),
        "selected": [
            {"rel": str(i.path.relative_to(root)), "size": i.size, "age_days": i.age_days,
             "rule": i.rule.key, "kind": i.rule.kind}
            for i in sorted(selected, key=lambda i: -i.size)
        ],
        "deleted": [{"rel": str(i.path.relative_to(root)), "size": i.size} for i in deleted],
        "failed": [{"rel": str(p.relative_to(root)), "reason": reason} for p, reason in failed + skipped],
    }

    rdir = _report_dir(root)
    rdir.mkdir(parents=True, exist_ok=True)
    day = now.strftime("%Y-%m-%d")
    (rdir / f"report-{day}.md").write_text(_render_md(report), encoding="utf-8")
    (rdir / f"report-{day}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def _print_summary(report: dict) -> None:
    """打印一次清理的摘要（待删项数 / 字节 / 跳过项数 / 报告路径）。"""
    print(f"模式={report['mode']}  待删 {len(report['selected'])} 项 / "
          f"{report['total_bytes']} 字节  跳过 {len(report['failed'])} 项")
    md = _report_dir(ROOT) / f"report-{datetime.now().strftime('%Y-%m-%d')}.md"
    print(f"报告：{md}")


def _open_report() -> None:
    """Windows 下用默认程序打开当日报告（失败静默，不影响清理本身）。"""
    if os.name != "nt":
        return
    md = _report_dir(ROOT) / f"report-{datetime.now().strftime('%Y-%m-%d')}.md"
    if md.exists():
        try:
            os.startfile(str(md))  # type: ignore[attr-defined]
        except OSError:
            pass


def _interactive() -> int:
    """双击入口的无参交互菜单：预览 / 真删 / 只轮日志，真删需二次确认。"""
    print("=" * 52)
    print("  JD 工作区清理（日志 / 缓存 / 调试产物）")
    print("=" * 52)
    print("  [1] 预览 dry-run  只出报告，不删任何文件（推荐先做）")
    print("  [2] 执行清理 on   真删可再生产物（红线区绝不碰，需确认）")
    print("  [3] 只轮转日志    保留最近 7 天 logs 日志")
    print("  [0] 退出")
    print()
    try:
        choice = input("请选择 [1/2/3/0]：").strip()
    except (EOFError, KeyboardInterrupt):
        return 0
    if choice == "1":
        _print_summary(run(mode="dry-run"))
        _open_report()
    elif choice == "2":
        confirm = input("真删不可逆，输入 YES 确认（其它任意键取消）：").strip()
        if confirm.upper() != "YES":
            print("已取消。")
            return 0
        report = run(mode="on", yes=True)
        _print_summary(report)
        locked = [f for f in report["failed"] if f["reason"] in ("locked", "still-locked")]
        if locked:
            print(f"注意：有 {len(locked)} 项被进程占用未删，请关闭 Edge 后重跑（或命令行加 --kill-locked）。")
        _open_report()
    elif choice == "3":
        _print_summary(run(mode="on", logs_only=True))
    else:
        print("已退出。")
    return 0


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if not argv:                      # 双击 / 无参数 → 交互菜单
        return _interactive()
    parser = argparse.ArgumentParser(description="清理工作区调试产物与日志（红线区绝不碰）")
    parser.add_argument("--mode", choices=VALID_MODES, default=None, help="off/dry-run/on，默认 dry-run")
    parser.add_argument("--yes", action="store_true", help="确认 on 模式真删（--logs-only 无需）")
    parser.add_argument("--logs-only", action="store_true", help="只轮转日志（保留最近 7 天）")
    parser.add_argument("--kill-locked", action="store_true", help="窄杀占用 profile 的 edge/chrome 进程")
    args = parser.parse_args(argv)

    mode = resolve_mode(args.mode)
    if mode == MODE_ON and not args.logs_only and not args.yes:
        print("on 模式会真删文件（不可逆）。请加 --yes 确认；或先用 --mode dry-run 出报告。")
        return 2

    report = run(mode=args.mode, logs_only=args.logs_only,
                 kill_locked=args.kill_locked, yes=args.yes)
    _print_summary(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
