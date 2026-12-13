"""Run one isolated Bitwig on a test display, with evidence, through pixi tasks (`pixi run native-<command>`).

  doctor            check system tools, pixi, host jars and initialised homes
  init HOST         build the isolated home of HOST from your own installation (licence, prefs, fixture)
  up HOST [EXT] [--wait [SECONDS]]
                    install EXT into the isolated home, launch HOST silent in bwrap, start the evidence;
                    --wait queues for the harness lock (without SECONDS until it is free) instead of refusing
  down              save, quit and close the evidence of the current run, then print its proof
  reset HOST [EXT] [--wait [SECONDS]]
                    down, then up
  status            read-only: lock, owner and Bitwig processes
  cli ARGS...       bitwig-agent ARGS against the current run, logged to its cli.log
  shot              screenshot the test Bitwig window into the current run
  proof [RUN]       summarise a run's evidence (default: the newest)
  verdict CAPABILITY pass|fail [--judgement=tester]
                    record your verdict on a capability for the current run (judgement: agent by default);
                    CAPABILITY is an id such as project.save (docs/capabilities.md), not a method name
  scenario FILE     run scenarios/<capability>/<name>.json against the current run: its calls go through cli,
                    every request and response to the run's transcript, the result to a readback verdict
  record RUN        write the run's verification record to docs/verification/ (proof passing, clean build),
                    and its transcripts to docs/verification/transcripts/

Machine paths come from BWA_NATIVE_CONFIG, else native-hosts.local.toml of this checkout, else
$XDG_CONFIG_HOME/bitwig-agent/native-hosts.toml (default ~/.config); see native-hosts.example.toml.
"""

import argparse
import math
import sys

from . import doctor, harness, record, scenario
from .config import load


def seconds(text: str) -> float:
    value = float(text)
    if not value >= 0:  # NaN fails this comparison too
        raise argparse.ArgumentTypeError(f"{text} is not a number of seconds >= 0")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="native", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("doctor", "down", "status", "shot"):
        commands.add_parser(name)
    commands.add_parser("init").add_argument("host")
    for name in ("up", "reset"):
        sub = commands.add_parser(name)
        sub.add_argument("host")
        sub.add_argument("extension", nargs="?", default="")
        sub.add_argument("--wait", nargs="?", type=seconds, const=math.inf, default=0, metavar="SECONDS")
    commands.add_parser("cli").add_argument("args", nargs=argparse.REMAINDER)
    commands.add_parser("proof").add_argument("run", nargs="?", default="")
    verdict = commands.add_parser("verdict")
    verdict.add_argument("capability")
    verdict.add_argument("result", choices=("pass", "fail"))
    verdict.add_argument("--judgement", choices=record.JUDGEMENTS, default="agent")
    commands.add_parser("scenario").add_argument("file")
    commands.add_parser("record").add_argument("run")
    args = parser.parse_args(argv)
    config = load()
    if args.command == "doctor":
        rows = doctor.checks(config)
        for ok, text in rows:
            print(f"{'ok  ' if ok else 'FAIL'}  {text}")
        return int(not all(ok for ok, _ in rows))
    if args.command == "cli":
        return harness.cli(args.args)
    if args.command == "proof":
        return int(not harness.proof(config, args.run))
    if args.command == "scenario":
        return scenario.run_scenario(config, args.file)
    actions = {
        "verdict": lambda: print(
            record.verdict(harness.owned_run()[1], args.capability, args.result, args.judgement).model_dump_json()
        ),
        "record": lambda: print("\n".join(map(str, record.write_record(config, args.run)))),
        "init": lambda: harness.init(config, args.host),
        "up": lambda: harness.up(config, args.host, args.extension, args.wait),
        "reset": lambda: harness.reset(config, args.host, args.extension, args.wait),
        "down": lambda: harness.down(config),
        "status": lambda: harness.status(config),
        "shot": lambda: harness.shot(config),
    }
    actions[args.command]()
    return 0


if __name__ == "__main__":
    sys.exit(main())
