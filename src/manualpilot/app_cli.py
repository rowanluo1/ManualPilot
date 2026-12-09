"""Standalone application entry point. Live model use requires an explicit switch."""
import argparse
import json
import os
from pathlib import Path
import sys


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    # Disable trace transmission before importing the graph or any SDK.
    os.environ["LANGSMITH_TRACING"] = os.environ["LANGCHAIN_TRACING_V2"] = "false"
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("doctor", "demo", "serve", "evaluate", "walkthrough"):
        command = commands.add_parser(name)
        command.add_argument("--data-dir", type=Path, default=Path.cwd() / ".manualpilot")
    serve = commands.choices["serve"]
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--enable-live", action="store_true", help="Allow potentially billable DeepSeek Flash tasks")
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            if not 1024 <= args.port <= 65535:
                raise ValueError("Choose a port between 1024 and 65535")
            if args.enable_live and not os.environ.get("DEEPSEEK_API_KEY", "").strip():
                raise ValueError("--enable-live requires DEEPSEEK_API_KEY in the process environment")
            import uvicorn
            from .server import create_app
            app = create_app(profile="standalone", data_dir=args.data_dir, enable_live=args.enable_live)
            print(f"ManualPilot: http://127.0.0.1:{args.port} · " +
                  ("live enabled; tasks may consume tokens" if args.enable_live else "offline local document tools"))
            uvicorn.run(app, host="127.0.0.1", port=args.port, workers=1, log_level="info")
            return
        from .local_tools import LocalManualTools
        tools = LocalManualTools.standalone(args.data_dir)
        if args.command=='evaluate':
            from .evaluation import run
            from uuid import uuid4
            output=tools.state_dir/'evaluations'/('run_'+uuid4().hex[:8])
            report=run(output)
            print(json.dumps({'output':str(output),'contracts_met':report['contracts_met'],
                              'cases':len(report['cases']),'model_accuracy':None,'live_api_calls':0},ensure_ascii=False,indent=2))
            if report['contracts_met']!=len(report['cases']):raise SystemExit(2)
            return
        if args.command=='walkthrough':
            from .walkthrough import seed
            print(json.dumps(seed(tools),ensure_ascii=False,indent=2))
            return
        if args.command == "doctor":
            from .qa_pipeline import OfflineQA
            from .runtime import RESOURCES
            qa = OfflineQA(tools)
            report = {"profile": tools.profile, "configuration": tools.provenance,
                      "data_directory": str(tools.state_dir), "tokenizer_ready": bool(qa._tokens("ManualPilot")),
                      "web_ready": (RESOURCES / "web/index.html").is_file(),
                      "manual_count": len(tools.list_manuals()), "api_calls": 0,
                      "research_files_required": False, "live_default": False}
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return
        from .demo_manual import create
        from .uploads import IngestionManager
        source = tools.state_dir / "demo/ManualPilot_Demo.pdf"
        if not source.exists():
            create(source)
        pending = tools.upload_store.incoming()
        from shutil import copyfile
        copyfile(source, pending)
        job, created = tools.upload_store.accept(pending, source.name)
        manager = IngestionManager(tools, tools.upload_store)
        try:
            if created:
                manager.submit(job["id"])
        finally:
            manager.close()
        current = tools.upload_store.load(job["id"])
        if current["status"] != "ready":
            raise RuntimeError("Demo is not ready: " + current["status"] + ". Inspect the upload record before retrying.")
        print(json.dumps({"status": "ready", "document_id": job["id"], "source": str(source),
                          "duplicate": not created, "example_query": "overcurrent trip", "api_calls": 0},
                         ensure_ascii=False, indent=2))
    except (ValueError, RuntimeError, OSError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
