#!/usr/bin/env python3
"""Seedance Prompt Studio MCP server (stdio transport, standard library only).

Exposes the local /api/v1 machine API as MCP tools so Claude Desktop, Cursor,
VS Code and other MCP clients can generate videos directly.

Environment:
  SPS_API_BASE   default http://127.0.0.1:8765
  SPS_API_TOKEN  default: contents of api_token.txt next to app.py
"""
from pathlib import Path
from urllib.request import Request, build_opener, ProxyHandler, getproxies
from urllib.error import HTTPError, URLError
from urllib.parse import quote as urlquote
import json, os, sys

ROOT = Path(__file__).resolve().parent
BASE = os.environ.get("SPS_API_BASE", "http://127.0.0.1:8765").rstrip("/")
PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "seedance-prompt-studio", "version": "1.0.0"}


def load_token():
    token = os.environ.get("SPS_API_TOKEN", "").strip()
    if token:
        return token
    path = ROOT / "api_token.txt"
    if path.is_file():
        return path.read_text(encoding="utf-8").strip()
    return ""


TOKEN = load_token()


def open_url(req, timeout=180):
    return build_opener(ProxyHandler(getproxies())).open(req, timeout=timeout)


def call_api(method, path, payload=None):
    url = BASE + path
    body = None
    headers = {"Authorization": "Bearer " + TOKEN, "Accept": "application/json"}
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        with open_url(Request(url, data=body, method=method, headers=headers)) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(raw)
        except Exception:
            detail = {"error": raw[:800]}
        detail.setdefault("http_status", e.code)
        return detail
    except URLError as e:
        return {"error": "Cannot reach %s: %s" % (BASE, e.reason),
                "hint": "Start the studio first (start_windows.bat) or set SPS_API_BASE."}


TOOLS = [
    {
        "name": "list_video_models",
        "description": ("List the video models this server can call, with supported durations, ratios, "
                        "resolutions, reference limits, prompt limits and credit price. Call this first."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "provider": {"type": "string", "enum": ["all", "nonlinear", "koko"],
                             "description": "Filter by provider, defaults to all."},
            },
        },
    },
    {
        "name": "quote_video",
        "description": ("Price a generation before spending credits: frozen credits, balance, affordability, "
                        "estimated runtime. Free to call; quote before submitting."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "provider": {"type": "string", "enum": ["nonlinear", "koko"]},
                "model": {"type": "string", "description": "Model id from list_video_models."},
                "duration": {"type": "integer", "description": "Seconds."},
                "ratio": {"type": "string", "description": "e.g. 9:16"},
                "resolution": {"type": "string", "description": "e.g. 720p"},
                "with_audio": {"type": "boolean"},
                "reference_asset_ids": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["model"],
        },
    },
    {
        "name": "submit_video",
        "description": ("Submit a video generation task; returns a task id. Spends credits (failed tasks are "
                        "refunded). Pass idempotency_key so retries cannot double-charge, then poll get_video_task."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "provider": {"type": "string", "enum": ["nonlinear", "koko"]},
                "model": {"type": "string"},
                "prompt": {"type": "string", "description": "Full prompt with shot timing and text rules."},
                "duration": {"type": "integer"},
                "ratio": {"type": "string"},
                "resolution": {"type": "string"},
                "with_audio": {"type": "boolean"},
                "negative_prompt": {"type": "string"},
                "reference_images": {"type": "array", "items": {"type": "string"},
                                     "description": "HTTPS or data: URLs; uploaded automatically."},
                "reference_asset_ids": {"type": "array", "items": {"type": "string"}},
                "api_key": {"type": "string", "description": "Required for provider=koko."},
                "idempotency_key": {"type": "string"},
            },
            "required": ["model", "prompt"],
        },
    },
    {
        "name": "get_video_task",
        "description": ("Check a task: status, progress, finished video URL, or the upstream failure reason. "
                        "Poll every 15-30 seconds."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "provider": {"type": "string", "enum": ["nonlinear", "koko"]},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "download_video",
        "description": ("Save a finished video onto the studio server and get a relative URL to fetch. Use it "
                        "when the upstream link is short-lived."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "HTTPS video URL."},
                "filename": {"type": "string"},
            },
            "required": ["url"],
        },
    },
]


def tool_call(name, args):
    if name == "list_video_models":
        provider = str(args.get("provider") or "all")
        return call_api("GET", "/api/v1/models?provider=" + urlquote(provider))
    if name == "quote_video":
        return call_api("POST", "/api/v1/quote", args)
    if name == "submit_video":
        return call_api("POST", "/api/v1/generations", args)
    if name == "get_video_task":
        task_id = str(args.get("task_id") or "").strip()
        provider = str(args.get("provider") or "nonlinear")
        return call_api("GET", "/api/v1/generations/%s?provider=%s"
                        % (urlquote(task_id, safe=""), urlquote(provider)))
    if name == "download_video":
        result = call_api("POST", "/api/v1/files", args)
        if isinstance(result, dict) and result.get("url"):
            result["fetch_with"] = "GET %s%s with header 'Authorization: Bearer <api_token>'" % (
                BASE, result["url"])
        return result
    return {"error": "Unknown tool: %s" % name}


def text_result(payload, is_error=False):
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=1)
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def handle(msg):
    method = msg.get("method")
    msg_id = msg.get("id")
    if msg_id is None:
        return None  # notification: nothing to answer
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
            "instructions": ("Generate videos through the local Seedance Prompt Studio. "
                             "Flow: list_video_models -> quote_video -> submit_video -> "
                             "get_video_task (poll) -> download_video."),
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name") or ""
        args = params.get("arguments") or {}
        if not TOKEN:
            return {"jsonrpc": "2.0", "id": msg_id, "result": text_result(
                {"error": "No API token. Start app.py once to create api_token.txt, "
                          "or set SPS_API_TOKEN."}, True)}
        try:
            payload = tool_call(name, args if isinstance(args, dict) else {})
        except Exception as e:
            return {"jsonrpc": "2.0", "id": msg_id, "result": text_result({"error": str(e)}, True)}
        is_error = isinstance(payload, dict) and bool(payload.get("error"))
        return {"jsonrpc": "2.0", "id": msg_id, "result": text_result(payload, is_error)}
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": -32601, "message": "Method not found: %s" % method}}


def main():
    # MCP framing is UTF-8 JSON lines; Windows would otherwise use the ANSI code page.
    try:
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(msg, dict):
            continue
        response = handle(msg)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
