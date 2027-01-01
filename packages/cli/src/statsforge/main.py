"""The ``statsforge`` command."""

import argparse
import os
import sys
from importlib import metadata
from pathlib import Path

from . import job, platform, project, release, scan


def _local(args, root) -> int:
    if sys.platform == "win32":
        raise project.ProjectError("The hub doesn't run on Windows. See docs/guides/development.md.")
    try:
        import statsforge_hub  # noqa: F401
    except ImportError:
        raise project.ProjectError(
            "This needs the rest of Statsforge. Make a platform with `statsforge init`, then use "
            f"`pixi run {args.command}` there."
        ) from None
    from . import dev

    if args.command == "setup":
        dev.setup(root, args.all_packs)
    elif args.command == "dev":
        return dev.dev(root, args.reload)
    elif args.command == "stop":
        print("Stopped." if dev.stop(root) else "Nothing was running.")
    else:
        question = "Delete .dev, including local databases, notebooks and team folders? [y/N] "
        if not args.yes and input(question).strip().lower() != "y":
            print("Nothing was deleted.")
            return 1
        dev.reset(root)
        print("Local data deleted. Run `pixi run dev` to start fresh.")
    return 0


def _check(args, root) -> int:
    try:
        from statsforge_hub import check
    except ImportError:
        raise project.ProjectError("Run it with `pixi run statsforge check`, in a platform folder.") from None
    os.environ.setdefault("STATSFORGE_SETTINGS", str(root / "statsforge.toml"))
    local = root / ".dev" / "secrets"
    if args.part and local.is_dir():
        os.environ.setdefault("STATSFORGE_SECRETS", str(local / args.part))
        os.environ.setdefault("STATSFORGE_SOURCE_SECRETS", str(local / "sources"))
    return check.main([*([args.part] if args.part else []), *(["--connect"] if args.connect else [])])


def _upgrade(root) -> int:
    version = metadata.version("statsforge")
    changes = platform.upgrade(root)
    if not changes:
        print(f"Already on {version}.")
        return 0
    print(f"Upgraded to {version}:\n")
    print("\n".join(f"  {change}" for change in changes))
    print("\nNext:\n  pixi run setup\n  pixi run statsforge check\n  pixi run dev")
    print("\nTry it here before you build an image. Git shows every change, and can undo them.")
    return 0


def _scan(args) -> int:
    formats = {".md": scan.markdown, ".csv": scan.table}
    if args.report and args.report.suffix.lower() not in formats:
        raise project.ProjectError("The report's name has to end in .md or .csv.")
    if not args.folder.exists():
        raise project.ProjectError(f"{args.folder} doesn't exist.")
    found = scan.scan_folder(args.folder)
    if not found.programs and not found.unread:
        raise project.ProjectError(f"No .sas files in {args.folder}.")
    print(scan.summary(found))
    if args.report:
        args.report.write_text(formats[args.report.suffix.lower()](found), encoding="utf-8")
        print(f"\nReport saved to {args.report}")
    else:
        print("\nAdd `--report scan.md` for the details, or `--report scan.csv` for a spreadsheet.")
    return 0


def _draft(args) -> int:
    from .draft import program

    if not args.programs.exists():
        raise project.ProjectError(f"{args.programs} doesn't exist.")
    drafts, kept = program.write(args.programs, args.to, args.replace)
    if not drafts:
        raise project.ProjectError(f"No .sas files in {args.programs}.")
    for made in drafts:
        if made.error:
            print(f"{made.name}: can't be read. {made.error}")
            continue
        left = f", {len(made.marked)} to do by hand" if made.marked else ""
        print(f"{made.name}: {made.done} of {made.steps} steps converted{left}")
    for file in kept:
        print(f"Left alone, because it has changes: {file}. Use --replace to write it again.")
    print(f"\nEverything to do and to check is in {args.to / 'README.md'}")
    print("These are drafts. Review them, and compare the results with SAS before you use them.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="statsforge")
    parser.add_argument("--version", action="version", version=f"statsforge {metadata.version('statsforge')}")
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("init", help="make a folder for your own platform")
    make.add_argument("folder", type=Path)
    make.add_argument(
        "--channel",
        action="append",
        default=[],
        help="install from this channel instead of conda-forge; can be repeated",
    )
    commands.add_parser("upgrade", help="move a platform folder to the version of this command")
    checked = commands.add_parser("check", help="look for mistakes in the settings, and in one container's secrets")
    checked.add_argument("part", nargs="?", choices=("hub", "gateway", "packages"), help="also check its secrets")
    checked.add_argument("--connect", action="store_true", help="also try the services that it uses")
    prepare = commands.add_parser("setup", help="install everything a platform needs on this computer")
    prepare.add_argument("--all-packs", action="store_true", help="install every pack, not only data science")
    run = commands.add_parser("dev", help="run everything on this computer")
    run.add_argument("--reload", action="store_true", help="restart the hub and gateway when their code changes")
    commands.add_parser("stop", help="stop anything that was left running")
    clean = commands.add_parser("reset", help="stop, then delete all local data")
    clean.add_argument("--yes", action="store_true", help="don't ask first")

    look = commands.add_parser("scan", help="report what a folder of SAS programs uses, without running them")
    look.add_argument("folder", type=Path)
    look.add_argument("--report", type=Path, help="save the details to a .md or .csv file")

    drafted = commands.add_parser("draft", help="write a first Python version of SAS programs, with a test for each")
    drafted.add_argument("programs", type=Path, help="one .sas file, or a folder of them")
    drafted.add_argument("--to", type=Path, default=Path("drafts"), help="folder for the drafts")
    drafted.add_argument("--replace", action="store_true", help="also write over drafts that somebody has changed")

    jobs = commands.add_parser("job", help="run a scheduled job from another scheduler, such as Autosys")
    job.add_options(jobs.add_subparsers(dest="action", required=True).add_parser("run", help="run one and wait"))

    release.add_options(commands.add_parser("release", help="send a team's jobs to an environment, from a pipeline"))

    foundry = commands.add_parser("foundry", help="create and build packs").add_subparsers(dest="action", required=True)
    new = foundry.add_parser("new", help="create a pack")
    new.add_argument("name")
    new.add_argument("dependencies", nargs="*", help="packages to include, such as xgboost or 'polars=1.*'")
    foundry.add_parser("build", help="lock, install and check a pack").add_argument("name")

    pack = commands.add_parser("pack", help="manage finished packs").add_subparsers(dest="action", required=True)
    pack.add_parser("list", help="show packs and whether they are enabled")
    add = pack.add_parser("add", help="enable a pack")
    add.add_argument("name")
    add.add_argument("--org", help="also allow it for this organization")

    args = parser.parse_args(argv)
    try:
        if args.command == "scan":
            return _scan(args)
        if args.command == "draft":
            return _draft(args)
        if args.command == "job":
            return job.run(args)
        if args.command == "release":
            return release.run(args)
        if args.command == "init":
            folder = platform.create(args.folder, args.channel)
            print(f"Created {folder}\n\nNext:\n  cd {args.folder}\n  pixi run setup\n  pixi run dev")
            return 0
        root = project.find_root()
        if args.command == "upgrade":
            return _upgrade(root)
        if args.command == "check":
            return _check(args, root)
        if args.command in ("setup", "dev", "stop", "reset"):
            return _local(args, root)
        if args.command == "foundry" and args.action == "new":
            folder = project.new_pack(root, args.name, args.dependencies)
            print(f"Created {folder.relative_to(root)}. Next: statsforge foundry build {args.name}")
        elif args.command == "foundry":
            project.build_pack(root, args.name)
            print(f"Built {args.name}. Next: statsforge pack add {args.name} --org <organization>")
        elif args.action == "list":
            for name, version, enabled in project.list_packs(root):
                print(f"{name:24} {version:10} {'enabled' if enabled else 'not enabled'}")
        else:
            project.add_pack(root, args.name, args.org)
            print(f"Enabled {args.name}. Restart the hub to apply it.")
    except project.ProjectError as error:
        print(f"statsforge: {error}", file=sys.stderr)
        return 1
    return 0
