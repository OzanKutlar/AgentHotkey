"""CLI entry point for AgentHotkey (`serve` daemon mode and `run` one-shot prompt mode)."""

from __future__ import annotations

import argparse
from dataclasses import replace
import json
import logging
from pathlib import Path
import sys

from agenthotkey.agent_engine import AgentEngine
from agenthotkey.config import load_config, normalize_approve_mode, endpoint
from agenthotkey.daemon import serve_forever, stop_daemon
from agenthotkey.desktop_tools import DesktopToolbox, enable_dpi_awareness


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agenthotkey", description="AgentHotkey vision-agent daemon & CLI")
    parser.add_argument("--config", default=None, help="Optional path to config.json")
    parser.add_argument("--llm-url", default=None, help="Override OpenAI-compatible LLM base URL")
    parser.add_argument("--model", default=None, help="Override LLM model name")
    parser.add_argument("--api-key", default=None, help="Override LLM API key")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")

    sub = parser.add_subparsers(dest="command")

    serve_p = sub.add_parser("serve", help="Run the local loopback HTTP daemon")
    serve_p.add_argument("--host", default=None, help="Loopback host (default: 127.0.0.1)")
    serve_p.add_argument("--port", type=int, default=None, help="Port (default: 18765)")
    serve_p.add_argument("--approve", default=None, choices=("ui", "all", "none", "ask"))

    stop_p = sub.add_parser("stop", help="Stop a running local AgentHotkey daemon")
    stop_p.add_argument("--host", default=None, help="Loopback host (default: 127.0.0.1)")
    stop_p.add_argument("--port", type=int, default=None, help="Port (default: 18765)")

    run_p = sub.add_parser("run", help="Execute a single AgentHotkey prompt from the terminal")
    run_p.add_argument("prompt", help="Natural-language prompt to execute")
    run_p.add_argument("--window", default="", help="Optional target window title/process hint")
    run_p.add_argument("--approve", default=None, choices=("ui", "all", "none", "ask"))
    run_p.add_argument("--json", action="store_true", dest="as_json", help="Output full JSON result")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    cfg_path = Path(args.config) if args.config else None
    cfg = load_config(cfg_path)
    if args.llm_url:
        url = endpoint(args.llm_url)
        cfg = replace(cfg, llm_base_url=url, llm_api_key=cfg.llm_api_key if url == cfg.llm_base_url else "local")
    if args.model:
        cfg = replace(cfg, llm_model=args.model.strip())
    if args.api_key:
        cfg = replace(cfg, llm_api_key=args.api_key.strip())

    command = args.command or "serve"
    if command == "serve":
        if getattr(args, "host", None):
            cfg = replace(cfg, host=args.host.strip())
        if getattr(args, "port", None) is not None:
            if not 1 <= args.port <= 65535:
                parser.error("port must be 1..65535")
            cfg = replace(cfg, port=int(args.port))
        if getattr(args, "approve", None):
            cfg = replace(cfg, auto_approve=normalize_approve_mode(args.approve, cfg.auto_approve))
        return serve_forever(cfg)

    if command == "stop":
        host = args.host.strip() if getattr(args, "host", None) else cfg.host
        port = cfg.port
        if getattr(args, "port", None) is not None:
            if not 1 <= args.port <= 65535:
                parser.error("port must be 1..65535")
            port = int(args.port)
        ok, message = stop_daemon(host=host, port=port)
        print(message)
        return 0 if ok else 1

    if command == "run":
        enable_dpi_awareness()
        approve = normalize_approve_mode(args.approve, cfg.auto_approve) if args.approve else cfg.auto_approve
        toolbox = DesktopToolbox(ahk_path=cfg.ahk_path, send_mode=cfg.send_mode, human_typing=cfg.human_typing)
        engine = AgentEngine(config=cfg, toolbox=toolbox)
        result = engine.run_turn(prompt=args.prompt, auto_approve=approve, window_hint=args.window)
        if args.as_json:
            print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(result.reply)
        return 0 if result.status == "completed" else 2

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
