import argparse
import json
from pathlib import Path

from .demos import DemoRequest, REGISTRY
from .investigation import export_workflow_regression, investigate_workflow


def main() -> None:
    parser = argparse.ArgumentParser(prog="autopsy")
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="Investigate a local agent fixture")
    demo.add_argument("--workflow", choices=REGISTRY.workflows, default="shopping")
    demo.add_argument("--inputs", type=json.loads, help='JSON object with workflow inputs')
    demo.add_argument("--budget", type=int)
    demo.add_argument("--start-after", metavar="HH:MM")
    demo.add_argument("--fault", action="append")
    demo.add_argument("--healthy", action="store_true")
    demo.add_argument("--max-experiments", type=int, default=16)
    demo.add_argument("--regression", type=Path, help="Write an executable pytest regression")
    server = commands.add_parser("serve", help="Serve the local dashboard")
    server.add_argument("--port", type=int, default=8000)
    bench = commands.add_parser("bench", help="Run the local attribution benchmark")
    bench.add_argument("--suite", choices=("shopping", "multi-workflow"), default="shopping")
    args = parser.parse_args()

    if args.command == "serve":
        import uvicorn

        uvicorn.run("agent_autopsy.api:app", host="127.0.0.1", port=args.port)
    elif args.command == "bench":
        from .benchmark import evaluate, evaluate_workflows

        result = evaluate_workflows() if args.suite == "multi-workflow" else evaluate()
        print(json.dumps(result, indent=2))
    else:
        if args.healthy and args.fault:
            parser.error("--healthy and --fault are mutually exclusive")
        try:
            request = DemoRequest(
                workflow=args.workflow, inputs={} if args.inputs is None else args.inputs,
                budget=args.budget, start_after=args.start_after,
                faults=() if args.healthy else args.fault, max_experiments=args.max_experiments,
            )
            workflow = request.make_workflow()
            report = investigate_workflow(workflow, request.input_values(), request.max_experiments)
            if args.regression:
                regression = export_workflow_regression(report, workflow, request.input_values())
                with args.regression.open("x", encoding="utf-8") as output:
                    output.write(regression)
        except (ValueError, OSError) as error:
            parser.error(str(error))
        print(report.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
