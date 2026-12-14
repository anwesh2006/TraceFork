import argparse
from pathlib import Path

from .investigation import export_regression, investigate
from .shopping import DEMO_FAULTS, FAULTS


def main() -> None:
    parser = argparse.ArgumentParser(prog="autopsy")
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="Investigate the shopping-agent fixture")
    demo.add_argument("--budget", type=int, default=60000)
    demo.add_argument("--fault", action="append", choices=FAULTS)
    demo.add_argument("--healthy", action="store_true")
    demo.add_argument("--max-experiments", type=int, default=16)
    demo.add_argument("--regression", type=Path, help="Write an executable pytest regression")
    server = commands.add_parser("serve", help="Serve the local dashboard")
    server.add_argument("--port", type=int, default=8000)
    commands.add_parser("bench", help="Run the local attribution benchmark")
    args = parser.parse_args()

    if args.command == "serve":
        import uvicorn

        uvicorn.run("agent_autopsy.api:app", host="127.0.0.1", port=args.port)
    elif args.command == "bench":
        import json

        from .benchmark import evaluate

        print(json.dumps(evaluate(), indent=2))
    else:
        if args.healthy and args.fault:
            parser.error("--healthy and --fault are mutually exclusive")
        faults = () if args.healthy else tuple(args.fault or DEMO_FAULTS)
        try:
            report = investigate(args.budget, faults, args.max_experiments)
            if args.regression:
                regression = export_regression(report, args.budget, faults)
                with args.regression.open("x", encoding="utf-8") as output:
                    output.write(regression)
        except (ValueError, OSError) as error:
            parser.error(str(error))
        print(report.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
