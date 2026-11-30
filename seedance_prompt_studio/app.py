#!/usr/bin/env python3
"""Seedance Prompt Studio - LAN-capable helper server. Uses Python standard library."""
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.request import Request, build_opener, ProxyHandler, getproxies
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse, unquote, parse_qs
from pathlib import Path
import json, os, re, base64, subprocess, mimetypes, socket, ipaddress, threading, time, secrets, webbrowser

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
DOWNLOADS = ROOT / "downloads"
DOWNLOADS.mkdir(exist_ok=True)
HOST = os.environ.get("SPS_HOST", "0.0.0.0").strip() or "0.0.0.0"
PORT = int(os.environ.get("SPS_PORT", "8765"))
KOKO_API = "https://pay.kokoai.online/openapi/v1"
NL_API = "https://nonlinear.diy/api"
NL_MEDIA_BASE = "https://nonlinear.diy"
SESSION_COOKIE = "sps_session"
SESSION_TTL = 12 * 3600
LOGIN_WINDOW = 60
LOGIN_MAX_TRIES = 10
SESSIONS = {}
LOGIN_TRIES = {}


def load_access_code():
    """Access password from SPS_PASSWORD, else access_code.txt, else a new random one."""
    env = os.environ.get("SPS_PASSWORD", "").strip()
    if env:
        return env, False
    path = ROOT / "access_code.txt"
    if path.is_file():
        code = path.read_text(encoding="utf-8").strip()
        if code:
            return code, False
    code = secrets.token_urlsafe(9)
    path.write_text(code + "\n", encoding="utf-8")
    return code, True


ACCESS_CODE, ACCESS_CODE_CREATED = load_access_code()


def load_api_token():
    """Machine API token from SPS_API_TOKEN, else api_token.txt, else a new random one."""
    env = os.environ.get("SPS_API_TOKEN", "").strip()
    if env:
        return env, False
    path = ROOT / "api_token.txt"
    if path.is_file():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token, False
    token = "sps_" + secrets.token_urlsafe(27)
    path.write_text(token + "\n", encoding="utf-8")
    if os.name != "nt":
        # A shared Mac/Linux box should not expose the token to other local users.
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return token, True


API_TOKEN, API_TOKEN_CREATED = load_api_token()


def load_server_config():
    """Server-side defaults so every LAN user can share one key per provider."""
    cfg = {
        "deepseek_api_key": "",
        "deepseek_endpoint": "https://api.deepseek.com/chat/completions",
        "deepseek_model": "deepseek-flash",
        "nonlinear_api_key": "",
        "nonlinear_org_id": "",
    }
    path = ROOT / "server_config.json"
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for key in cfg:
                    if isinstance(data.get(key), str):
                        cfg[key] = data[key].strip()
        except Exception as exc:
            print("  server_config.json 读取失败：%s" % exc)
    for key, env in (("deepseek_api_key", "SPS_DEEPSEEK_KEY"),
                     ("deepseek_endpoint", "SPS_DEEPSEEK_ENDPOINT"),
                     ("deepseek_model", "SPS_DEEPSEEK_MODEL"),
                     ("nonlinear_api_key", "SPS_NL_KEY"),
                     ("nonlinear_org_id", "SPS_NL_ORG")):
        value = os.environ.get(env, "").strip()
        if value:
            cfg[key] = value
    return cfg


SERVER_CONFIG = load_server_config()


def lan_ipv4_addresses():
    """Best-effort list of this machine's IPv4 addresses, real LAN first."""
    addrs = set()
    try:
        if os.name == "nt":
            out = subprocess.run(["ipconfig"], capture_output=True, text=True, timeout=5,
                                 errors="replace").stdout
            addrs.update(re.findall(r"IPv4[^:：]*[:：]\s*(\d+\.\d+\.\d+\.\d+)", out))
        else:
            out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=5,
                                 errors="replace").stdout
            addrs.update(re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", out))
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        addrs.add(sock.getsockname()[0])
        sock.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addrs.add(info[4][0])
    except OSError:
        pass

    def rank(ip):
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return 3
        if addr.is_loopback or addr.is_link_local:
            return 3
        if ip.startswith("198.18.") or ip.startswith("198.19."):
            return 2  # proxy / tunnel virtual adapters
        return 0 if addr.is_private else 1

    return [ip for ip in sorted(addrs, key=lambda ip: (rank(ip), ip)) if rank(ip) < 3]

# Mirrors GET /openapi/v1/models: durations, ratios, resolutions and prompt limits.
MODEL_SPECS = {
    "koko-sd20": {
        "durations": list(range(4, 16)),
        "ratios": ("9:16", "16:9", "1:1", "4:3", "3:4"),
        "resolutions": ("480p", "720p"),
        "max_prompt": 0,
        "max_images": 9,
        "max_videos": 3,
    },
    "koko-sd20-fast": {
        "durations": list(range(4, 16)),
        "ratios": ("9:16", "16:9", "1:1", "4:3", "3:4"),
        "resolutions": ("480p", "720p"),
        "max_prompt": 15000,
        "max_images": 9,
        "max_videos": 3,
    },
    "dp-sd20": {
        "durations": [5, 15],
        "ratios": ("9:16", "16:9", "1:1"),
        "resolutions": ("720p",),
        "max_prompt": 8000,
        "max_images": 9,
        "max_videos": 0,
    },
}
IMAGE_PREFIXES = ("data:image/jpeg", "data:image/png", "data:image/webp")
VIDEO_PREFIXES = ("data:video/mp4", "data:video/webm", "data:video/quicktime")
MEDIA_DATA_PREFIXES = IMAGE_PREFIXES + VIDEO_PREFIXES
# KOKO bills per video, so the machine API reports a flat price per model.
KOKO_CREDITS = {"koko-sd20": 15, "koko-sd20-fast": 12, "dp-sd20": 25}


class UpstreamError(RuntimeError):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


KokoError = UpstreamError


def validate_video_request(model, prompt, duration, ratio, resolution):
    spec = MODEL_SPECS.get(model)
    if not spec:
        raise ValueError("不支持的 KOKO Seedance 模型。")
    if duration not in spec["durations"]:
        allowed = "、".join(str(d) for d in spec["durations"])
        raise ValueError("%s 仅支持这些时长（秒）：%s。" % (model, allowed))
    if ratio not in spec["ratios"]:
        raise ValueError("%s 仅支持这些画面比例：%s。" % (model, "、".join(spec["ratios"])))
    if resolution not in spec["resolutions"]:
        raise ValueError("%s 仅支持这些分辨率：%s。" % (model, "、".join(spec["resolutions"])))
    if spec["max_prompt"] and len(prompt) > spec["max_prompt"]:
        raise ValueError("%s 的提示词上限为 %d 字符，当前 %d 字符，请精简后重试。"
                         % (model, spec["max_prompt"], len(prompt)))


def open_url(req, timeout=180):
    """Build a fresh opener per request: urlopen caches the system proxy once per process,
    so a long-running server keeps using a proxy port that may since have been closed."""
    return build_opener(ProxyHandler(getproxies())).open(req, timeout=timeout)


def read_json(handler):
    n = int(handler.headers.get("Content-Length", "0"))
    if n > 70 * 1024 * 1024:
        raise ValueError("Request too large (max 70 MB).")
    raw = handler.rfile.read(n) if n else b"{}"
    return json.loads(raw.decode("utf-8"))


def send_json(handler, data, status=200, cookie=None):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    if cookie:
        handler.send_header("Set-Cookie", cookie)
    handler.end_headers()
    handler.wfile.write(body)


def safe_external_url(url):
    p = urlparse(url or "")
    if p.scheme != "https" or not p.hostname:
        raise ValueError("Only HTTPS URLs are allowed.")
    try:
        infos = socket.getaddrinfo(p.hostname, None)
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                raise ValueError("Private or local network URLs are not allowed.")
    except socket.gaierror:
        pass
    return url


def media_url(url):
    """NonLinear returns relative asset paths; machine clients need absolute URLs."""
    url = str(url or "").strip()
    return NL_MEDIA_BASE + url if url.startswith("/") else url


def find_field(value, name, depth=3):
    """Depth-first search for the first non-empty string field called `name`."""
    if depth < 0:
        return ""
    if isinstance(value, dict):
        found = value.get(name)
        if isinstance(found, str) and found:
            return found
        for key in ("data", "response", "result", "output", "video"):
            if key in value:
                found = find_field(value[key], name, depth - 1)
                if found:
                    return found
    elif isinstance(value, list):
        for item in value[:5]:
            found = find_field(item, name, depth - 1)
            if found:
                return found
    return ""


def upstream_error_message(data):
    """Mirror the web UI: pick the first field that actually carries a failure reason."""
    if not isinstance(data, dict):
        return ""
    for key in ("error", "error_detail", "failure_reason", "failureReason", "reason",
                "message", "error_kind", "error_details"):
        value = data.get(key)
        if not value:
            continue
        if isinstance(value, str):
            return value
        if isinstance(value, dict):
            for sub in ("message", "msg", "detail", "reason", "code"):
                text = value.get(sub)
                if isinstance(text, str) and text:
                    return text
            return json.dumps(value, ensure_ascii=False)
    return ""


def response_task_id(result):
    """Task IDs come back at different depths per provider."""
    if not isinstance(result, dict):
        return ""
    for path in (("id",), ("task_id",), ("data", "id"), ("data", "task_id"),
                 ("response", "id"), ("response", "task_id"), ("response", "data", "id")):
        node = result
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
        if isinstance(node, str) and node:
            return node
    return ""


def koko_catalog():
    entries = []
    for model_id, spec in MODEL_SPECS.items():
        entries.append({
            "provider": "koko",
            "model_id": model_id,
            "name": model_id,
            "task": "image_to_video" if spec["max_images"] else "text_to_video",
            "min_duration_s": min(spec["durations"]),
            "max_duration_s": max(spec["durations"]),
            "durations": list(spec["durations"]),
            "resolutions": list(spec["resolutions"]),
            "ratios": list(spec["ratios"]),
            "max_images": spec["max_images"],
            "max_videos": spec["max_videos"],
            "max_prompt_chars": spec["max_prompt"],
            "credits_per_video": KOKO_CREDITS.get(model_id),
            "unit": "video",
            "requires_api_key": True,
        })
    return entries


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB), **kwargs)

    def log_message(self, fmt, *args):
        # Never log request bodies, API keys, or query-string values.
        print("[%s] %s" % (self.log_date_time_string(), fmt % args), flush=True)

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        super().end_headers()

    # --- auth helpers -------------------------------------------------
    def session_token(self):
        raw = self.headers.get("Cookie", "")
        for part in raw.split(";"):
            key, _, value = part.strip().partition("=")
            if key == SESSION_COOKIE:
                return value
        return ""

    def is_authenticated(self):
        token = self.session_token()
        if not token:
            return False
        expires = SESSIONS.get(token)
        if not expires:
            return False
        if expires < time.time():
            SESSIONS.pop(token, None)
            return False
        return True

    def require_auth(self):
        if self.is_authenticated():
            return True
        send_json(self, {"error": "需要访问密码，请先登录。", "auth_required": True}, 401)
        return False

    def same_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = (self.headers.get("Host") or "").lower()
        target = urlparse(origin)
        return bool(target.netloc) and target.netloc.lower() == host

    # --- machine API (/api/v1) -----------------------------------------
    # Token auth instead of the browser session cookie, so other models and
    # agents can call the service without logging in first.
    def api_token_header(self):
        auth = (self.headers.get("Authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return (self.headers.get("X-API-Key") or "").strip()

    def require_api_auth(self):
        token = self.api_token_header()
        if token and secrets.compare_digest(token, API_TOKEN):
            return True
        send_json(self, {"error": "Missing or invalid API token. Send 'Authorization: Bearer <token>'.",
                         "auth_required": True}, 401)
        return False

    def api_get(self):
        path = urlparse(self.path).path
        query = parse_qs(urlparse(self.path).query)
        if path == "/api/v1/health":
            return send_json(self, {"ok": True, "app": "Seedance Prompt Studio",
                                    "api_version": "v1", "auth": "bearer"})
        if not self.require_api_auth():
            return
        try:
            if path == "/api/v1/models":
                return self.api_models(query)
            if path == "/api/v1/openapi.json":
                return send_json(self, build_openapi(self.api_base()))
            if path == "/api/v1/tools.json":
                return send_json(self, {"tools": build_tool_definitions(self.api_base()),
                                        "auth": "Authorization: Bearer <api_token>"})
            if path.startswith("/api/v1/generations/"):
                return self.api_generation(unquote(path[len("/api/v1/generations/"):]).strip(), query)
            if path.startswith("/api/v1/files/"):
                return self.api_file_get(unquote(path[len("/api/v1/files/"):]).strip())
            return send_json(self, {"error": "Unknown API route"}, 404)
        except ValueError as e:
            return send_json(self, {"error": str(e)}, 400)
        except UpstreamError as e:
            return send_json(self, {"error": str(e), "upstream_status": e.status, "code": e.code},
                             502 if e.status >= 500 else 400)
        except Exception as e:
            return send_json(self, {"error": str(e)}, 500)

    def api_post(self):
        path = urlparse(self.path).path
        if not self.require_api_auth():
            return
        try:
            data = read_json(self)
            if path == "/api/v1/quote":
                return self.api_quote(data)
            if path == "/api/v1/generations":
                return self.api_submit(data)
            if path == "/api/v1/files":
                return self.download_video(data)
            return send_json(self, {"error": "Unknown API route"}, 404)
        except ValueError as e:
            return send_json(self, {"error": str(e)}, 400)
        except UpstreamError as e:
            return send_json(self, {"error": str(e), "upstream_status": e.status, "code": e.code},
                             502 if e.status >= 500 else 400)
        except Exception as e:
            return send_json(self, {"error": str(e)}, 500)

    def api_base(self):
        host = self.headers.get("Host") or ("127.0.0.1:%d" % PORT)
        return "http://" + host

    def do_GET(self):
        if self.path.startswith("/api/v1/"):
            return self.api_get()
        if self.path == "/api/health":
            return send_json(self, {"ok": True, "app": "Seedance Prompt Studio",
                                    "authed": self.is_authenticated()})
        if self.path.startswith("/downloads/"):
            if not self.require_auth():
                return
            name = unquote(self.path.split("/downloads/", 1)[1].split("?", 1)[0])
            if not name or Path(name).name != name:
                return send_json(self, {"error": "Invalid filename"}, 400)
            path = DOWNLOADS / name
            if not path.is_file():
                return send_json(self, {"error": "File not found"}, 404)
            ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
            data = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", f'inline; filename="{name}"')
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path == "/" or self.path.startswith("/?"):
            self.path = "/index.html"
        return super().do_GET()

    def do_POST(self):
        if self.path.startswith("/api/v1/"):
            return self.api_post()
        if not self.same_origin():
            return send_json(self, {"error": "Cross-origin requests are not allowed."}, 403)
        if self.path == "/api/login":
            try:
                return self.login(read_json(self))
            except ValueError as e:
                return send_json(self, {"error": str(e)}, 400)
        if self.path in ("/api/logout", "/api/koko/submit", "/api/koko/query", "/api/koko/models",
                         "/api/koko/balance", "/api/nl/models", "/api/nl/credits", "/api/nl/quote",
                         "/api/nl/quote/batch", "/api/nl/upload", "/api/nl/submit", "/api/nl/query",
                         "/api/nl/config", "/api/download", "/api/llm/generate", "/api/llm/config"):
            if not self.require_auth():
                return
        try:
            data = read_json(self)
            if self.path == "/api/logout":
                SESSIONS.pop(self.session_token(), None)
                return send_json(self, {"ok": True}, 200, cookie=f"{SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
            if self.path == "/api/koko/submit":
                return self.koko_submit(data)
            if self.path == "/api/koko/query":
                return self.koko_query(data)
            if self.path == "/api/koko/models":
                return self.koko_info(data, "/models")
            if self.path == "/api/koko/balance":
                return self.koko_info(data, "/balance")
            if self.path == "/api/nl/models":
                return self.nl_get(data, "/models")
            if self.path == "/api/nl/credits":
                return self.nl_get(data, "/credits")
            if self.path == "/api/nl/quote":
                return self.nl_quote(data, "/quote")
            if self.path == "/api/nl/quote/batch":
                return self.nl_quote(data, "/quote/batch")
            if self.path == "/api/nl/upload":
                return self.nl_upload(data)
            if self.path == "/api/nl/submit":
                return self.nl_submit(data)
            if self.path == "/api/nl/query":
                return self.nl_query(data)
            if self.path == "/api/nl/config":
                return self.nl_config(data)
            if self.path == "/api/download":
                return self.download_video(data)
            if self.path == "/api/llm/generate":
                return self.llm_generate(data)
            if self.path == "/api/llm/config":
                return self.llm_config(data)
            return send_json(self, {"error": "Unknown API route"}, 404)
        except ValueError as e:
            return send_json(self, {"error": str(e)}, 400)
        except Exception as e:
            return send_json(self, {"error": str(e)}, 500)

    def login(self, data):
        client = self.client_address[0]
        now = time.time()
        tries = [t for t in LOGIN_TRIES.get(client, []) if now - t < LOGIN_WINDOW]
        if len(tries) >= LOGIN_MAX_TRIES:
            return send_json(self, {"error": "尝试次数过多，请 %d 秒后再试。" % LOGIN_WINDOW}, 429)
        password = str(data.get("password", "")).strip()
        if not password or not secrets.compare_digest(password, ACCESS_CODE):
            tries.append(now)
            LOGIN_TRIES[client] = tries
            return send_json(self, {"error": "访问密码不正确。"}, 403)
        LOGIN_TRIES.pop(client, None)
        token = secrets.token_urlsafe(32)
        SESSIONS[token] = now + SESSION_TTL
        return send_json(self, {"ok": True, "expires_in": SESSION_TTL},
                         cookie=f"{SESSION_COOKIE}={token}; Path=/; Max-Age={SESSION_TTL}; HttpOnly; SameSite=Lax")

    def api_request(self, base, label, method, path, api_key, payload=None,
                    idempotency_key=None, raw_body=None, content_type=None, extra_headers=None):
        if not api_key or len(api_key.strip()) < 12:
            raise ValueError("请填写有效的 API Key。")
        url = base + path
        body = raw_body
        if body is None and payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            content_type = "application/json"
        headers = {"Authorization": "Bearer " + api_key.strip(), "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = content_type or "application/json"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        for key, value in (extra_headers or {}).items():
            headers[key] = value
        req = Request(url, data=body, method=method, headers=headers)
        try:
            with open_url(req) as resp:
                raw = resp.read()
                return json.loads(raw.decode("utf-8")) if raw else {}
        except HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try: detail = json.loads(raw)
            except Exception: detail = {"message": raw[:3000]}
            code, message = "", ""
            if isinstance(detail, dict):
                inner = detail.get("error") if isinstance(detail.get("error"), dict) else {}
                code = inner.get("code") or detail.get("code") or ""
                message = detail.get("message") if isinstance(detail.get("message"), str) else inner.get("message", "")
            text = "%s 错误 (HTTP %s): %s" % (label, e.code, message or json.dumps(detail, ensure_ascii=False))
            print("[upstream] %s %s -> HTTP %s | %s" % (label, path, e.code, text[:500]), flush=True)
            raise UpstreamError(e.code, code, text)
        except URLError as e:
            print("[upstream] %s %s -> unreachable | %s" % (label, path, e.reason), flush=True)
            raise RuntimeError("无法连接 %s：%s" % (label, e.reason))

    def koko_request(self, method, path, api_key, payload=None, idempotency_key=None):
        if method == "POST" and path == "/videos" and not idempotency_key:
            idempotency_key = "sps_" + secrets.token_hex(12)
        return self.api_request(KOKO_API, "KOKO API", method, path, api_key, payload, idempotency_key)

    def nl_key(self, data):
        return str(data.get("api_key") or "").strip() or SERVER_CONFIG["nonlinear_api_key"]

    def nl_org(self, data):
        org = str(data.get("org_id") or "").strip() or SERVER_CONFIG["nonlinear_org_id"]
        if org and not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", org):
            raise ValueError("团队 ID 格式不正确。")
        return org

    def nl_request(self, method, path, api_key, payload=None, idempotency_key=None,
                   raw_body=None, content_type=None, org_id=""):
        extra = {"X-Nonlinear-Org": org_id} if org_id else None
        return self.api_request(NL_API, "NonLinear API", method, path, api_key, payload,
                                idempotency_key, raw_body, content_type, extra)

    def nl_get(self, data, path):
        result = self.nl_request("GET", path, self.nl_key(data), org_id=self.nl_org(data))
        return send_json(self, {"ok": True, "response": result})

    def koko_info(self, data, path):
        result = self.koko_request("GET", path, data.get("api_key", ""))
        return send_json(self, {"ok": True, "response": result})

    def koko_submit(self, data):
        prompt = (data.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("提示词不能为空。")
        model = data.get("model") or "koko-sd20"
        if model not in MODEL_SPECS:
            raise ValueError("不支持的 KOKO Seedance 模型。")
        try:
            duration = int(data.get("duration", 15))
        except (TypeError, ValueError):
            raise ValueError("视频时长必须是整数秒。")
        ratio = data.get("ratio", "9:16")
        resolution = data.get("resolution", "720p")
        validate_video_request(model, prompt, duration, ratio, resolution)
        spec = MODEL_SPECS[model]
        image_urls = []
        video_urls = []
        total = 0
        for image in (data.get("images") or [])[:spec["max_images"]]:
            data_url = image.get("data_url", "")
            if not data_url:
                continue
            if not data_url.startswith(IMAGE_PREFIXES):
                raise ValueError("参考图仅支持 JPEG / PNG / WebP 格式。")
            total += len(data_url)
            if len(data_url) > 9 * 1024 * 1024:
                raise ValueError("每张参考图请控制在约 6 MB 以内。")
            image_urls.append(data_url)
        for video in (data.get("videos") or []):
            data_url = video.get("data_url", "")
            if not data_url:
                continue
            if not spec["max_videos"]:
                raise ValueError("%s 不支持参考视频，请改用 koko-sd20 或 koko-sd20-fast。" % model)
            if not data_url.startswith(VIDEO_PREFIXES):
                raise ValueError("参考视频仅支持 MP4 / WebM / MOV 格式。")
            if len(video_urls) >= spec["max_videos"]:
                raise ValueError("%s 最多支持 %d 段参考视频。" % (model, spec["max_videos"]))
            total += len(data_url)
            if len(data_url) > 28 * 1024 * 1024:
                raise ValueError("每段参考视频请控制在约 20 MB 以内。")
            video_urls.append(data_url)
        if total > 55 * 1024 * 1024:
            raise ValueError("参考素材总量过大，请压缩或减少数量后重试。")
        body = {"model": model, "prompt": prompt, "duration": duration,
                "ratio": ratio, "resolution": resolution, "count": 1}
        if image_urls:
            body["image_urls"] = image_urls
        if video_urls:
            body["video_urls"] = video_urls
        result = self.submit_video(body, data.get("api_key", ""), video_urls)
        return send_json(self, {"ok": True, "response": result, "request": {"model": model, "duration": duration, "ratio": ratio, "resolution": resolution, "images": len(image_urls), "videos": len(video_urls)}})

    def submit_video(self, body, api_key, video_urls):
        """Create the task; retry once with the alternate reference-video field name."""
        import uuid
        idem = "sps_" + uuid.uuid4().hex[:24]
        try:
            return self.koko_request("POST", "/videos", api_key, body, idempotency_key=idem)
        except UpstreamError as e:
            if not video_urls or e.status != 400:
                raise
            if e.code != "INVALID_REFERENCE_MEDIA" and "video" not in str(e).lower():
                raise
            alt = dict(body)
            alt.pop("video_urls", None)
            alt["reference_videos"] = video_urls
            try:
                return self.koko_request("POST", "/videos", api_key, alt, idempotency_key=idem)
            except UpstreamError:
                raise e

    def nl_quote(self, data, path):
        model_id = str(data.get("model_id") or "").strip()
        org = self.nl_org(data)
        if path == "/quote/batch":
            items = data.get("items") or []
            if not isinstance(items, list) or not items:
                raise ValueError("批量报价至少需要一条模型参数。")
            if len(items) > 100:
                raise ValueError("批量报价最多 100 条。")
            result = self.nl_request("POST", path, self.nl_key(data), {"items": items}, org_id=org)
        else:
            if not model_id:
                raise ValueError("请先选择模型。")
            body = {"model_id": model_id}
            if isinstance(data.get("params"), dict):
                body["params"] = data["params"]
            result = self.nl_request("POST", path, self.nl_key(data), body, org_id=org)
        return send_json(self, {"ok": True, "response": result})

    def nl_upload(self, data):
        data_url = data.get("data_url", "")
        if not data_url.startswith(MEDIA_DATA_PREFIXES):
            raise ValueError("参考素材仅支持图片（JPEG/PNG/WebP）或视频（MP4/MOV/WebM）。")
        mime, _, payload = data_url.partition(",")
        mime = mime[5:].split(";", 1)[0]
        try:
            raw = base64.b64decode(payload, validate=True)
        except Exception:
            raise ValueError("参考素材内容不是有效的 Base64。")
        if not raw:
            raise ValueError("参考素材内容为空。")
        if len(raw) > 15 * 1024 * 1024:
            raise ValueError("NonLinear 单个参考素材上限 15 MB，请压缩后再上传。")
        filename = re.sub(r"[^A-Za-z0-9._-]+", "_", str(data.get("filename") or "reference")) or "reference"
        result = self.nl_upload_bytes(raw, mime, filename, data)
        return send_json(self, {"ok": True, "response": result, "asset_id": result.get("id")})

    def nl_upload_bytes(self, raw, mime, filename, data):
        boundary = "----sps" + secrets.token_hex(12)
        head = ("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
                "Content-Type: %s\r\n\r\n" % (boundary, filename, mime)).encode("utf-8")
        tail = ("\r\n--%s--\r\n" % boundary).encode("utf-8")
        result = self.nl_request(
            "POST", "/uploads", self.nl_key(data),
            raw_body=head + raw + tail,
            content_type="multipart/form-data; boundary=" + boundary,
            idempotency_key=None, org_id=self.nl_org(data))
        if not (isinstance(result, dict) and result.get("id")):
            raise RuntimeError("NonLinear 上传没有返回素材 ID。")
        return result

    def nl_submit(self, data):
        prompt = str(data.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("提示词不能为空。")
        model_id = str(data.get("model_id") or "").strip()
        if not model_id:
            raise ValueError("请先选择模型。")
        params = {}
        if isinstance(data.get("params"), dict):
            params = dict(data["params"])
        if "duration_s" in params:
            try:
                params["duration_s"] = int(params["duration_s"])
            except (TypeError, ValueError):
                raise ValueError("时长必须是整数秒。")
        assets = [a for a in (data.get("reference_asset_ids") or []) if isinstance(a, str) and a]
        if assets:
            params["reference_asset_ids"] = assets[:9]
        body = {"model_id": model_id, "prompt": prompt}
        org = self.nl_org(data)
        if org:
            body["org_id"] = org
        negative = str(data.get("negative_prompt") or "").strip()
        if negative:
            body["negative_prompt"] = negative
        if params:
            body["params"] = params
        client_idem = str(data.get("idempotency_key") or "").strip()
        idem = client_idem if re.fullmatch(r"[A-Za-z0-9_-]{8,80}", client_idem) else "sps" + secrets.token_hex(14)
        result = self.nl_request("POST", "/generations", self.nl_key(data), body,
                                 idempotency_key=idem, org_id=org)
        return send_json(self, {"ok": True, "response": result,
                                "request": {"model_id": model_id, "params": params, "org_id": org}})

    def nl_query(self, data):
        task_id = str(data.get("task_id") or "").strip()
        if not task_id or not re.fullmatch(r"[A-Za-z0-9._:-]{3,200}", task_id):
            raise ValueError("任务 ID 无效。")
        result = self.nl_request("GET", "/generations/" + task_id, self.nl_key(data),
                                 org_id=self.nl_org(data))
        return send_json(self, {"ok": True, "response": result})

    def koko_query(self, data):
        task_id = (data.get("task_id") or "").strip()
        if not task_id or not re.fullmatch(r"[A-Za-z0-9._:-]{3,200}", task_id):
            raise ValueError("任务 ID 无效。")
        result = self.koko_request("GET", "/videos/" + task_id, data.get("api_key", ""))
        return send_json(self, {"ok": True, "response": result})

    def download_video(self, data):
        url = safe_external_url(data.get("url", ""))
        raw_name = str(data.get("filename") or "seedance_video.mp4")
        name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", raw_name).strip(" .")
        name = name[:120].strip(" .") or "seedance_video"
        if not name.lower().endswith((".mp4", ".mov", ".webm")):
            name += ".mp4"
        req = Request(url, headers={"User-Agent": "SeedancePromptStudio/1.0"})
        try:
            with open_url(req) as resp:
                content_type = (resp.headers.get("Content-Type", "") or "").split(";", 1)[0].strip().lower()
                raw = resp.read(500 * 1024 * 1024 + 1)
        except Exception as e:
            raise RuntimeError("Video download failed: " + str(e))
        if content_type and not (content_type.startswith("video/") or content_type in
                                 ("application/octet-stream", "binary/octet-stream")):
            raise ValueError("下载地址返回的不是视频文件（Content-Type: %s），可能是链接已过期。" % content_type)
        if len(raw) > 500 * 1024 * 1024:
            raise ValueError("Video is larger than 500 MB.")
        if not raw:
            raise ValueError("Downloaded video is empty.")
        path = DOWNLOADS / name
        stem, suffix = path.stem, path.suffix
        counter = 2
        while path.exists():
            path = DOWNLOADS / f"{stem}_{counter}{suffix}"
            counter += 1
        path.write_bytes(raw)
        return send_json(self, {"ok": True, "filename": path.name, "url": "/downloads/" + path.name, "size": len(raw), "content_type": content_type})

    def llm_generate(self, data):
        forced = bool(SERVER_CONFIG["deepseek_api_key"])
        endpoint = SERVER_CONFIG["deepseek_endpoint"] if forced else ((data.get("endpoint") or "").strip() or SERVER_CONFIG["deepseek_endpoint"])
        api_key = SERVER_CONFIG["deepseek_api_key"] if forced else ((data.get("api_key") or "").strip() or SERVER_CONFIG["deepseek_api_key"])
        model = SERVER_CONFIG["deepseek_model"] if forced else ((data.get("model") or "").strip() or SERVER_CONFIG["deepseek_model"])
        instruction = (data.get("instruction") or "").strip()
        if not endpoint.startswith("https://"):
            raise ValueError("LLM endpoint 必须是完整的 HTTPS Chat Completions 地址。")
        if not api_key:
            raise ValueError("尚未配置 DeepSeek API Key：请在「接口设置」填写，或由管理员在 server_config.json 里配置统一 Key。")
        if not model or not instruction:
            raise ValueError("LLM model 和 instruction 都是必填项。")
        payload = {
            "model": model,
            "temperature": 1.0,
            "thinking": {"type": "disabled"},
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": "You are an expert TikTok Shop short-form product advertising creative director. You MUST create a genuinely original concept for each request. Follow the user's output schema exactly. Do not invent product facts, certifications, prices, discounts, ratings, or performance claims. Avoid generic reusable templates."},
                {"role": "user", "content": instruction},
            ]
        }
        req = Request(endpoint, data=json.dumps(payload).encode("utf-8"), method="POST", headers={
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        try:
            with open_url(req) as resp:
                result = json.loads(resp.read().decode("utf-8"))
        except HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")
            print("[upstream] LLM POST -> HTTP %s | %s" % (e.code, detail[:500]), flush=True)
            raise RuntimeError("LLM API error (HTTP %s): %s" % (e.code, detail[:2500]))
        except URLError as e:
            print("[upstream] LLM POST -> unreachable | %s" % (e.reason,), flush=True)
            raise RuntimeError("Could not reach LLM endpoint: %s" % e.reason)
        return send_json(self, {"ok": True, "model": result.get("model", model), "response": result})

    def nl_config(self, data):
        return send_json(self, {
            "ok": True,
            "server_key": bool(SERVER_CONFIG["nonlinear_api_key"]),
            "org_id": SERVER_CONFIG["nonlinear_org_id"],
        })

    def llm_config(self, data):
        forced = bool(SERVER_CONFIG["deepseek_api_key"])
        return send_json(self, {
            "ok": True,
            "server_key": forced,
            "forced": forced,
            "endpoint": SERVER_CONFIG["deepseek_endpoint"],
            "model": SERVER_CONFIG["deepseek_model"],
        })

    # --- /api/v1 handlers ----------------------------------------------
    def nl_catalog(self):
        resp = self.nl_request("GET", "/models", self.nl_key({}), org_id=self.nl_org({}))
        entries = []
        for item in (resp.get("items") or []):
            if not isinstance(item, dict) or item.get("kind") != "video":
                continue
            pricing = item.get("pricing") if isinstance(item.get("pricing"), dict) else {}
            resolutions = [r.get("name") for r in (pricing.get("resolutions") or [])
                           if isinstance(r, dict) and r.get("name")]
            ratios = []
            for res in (pricing.get("resolutions") or []):
                for key in (res.get("sizes") or {}):
                    if key not in ratios:
                        ratios.append(key)
            entries.append({
                "provider": "nonlinear",
                "model_id": item.get("id"),
                "name": item.get("name"),
                "task": item.get("task"),
                "min_duration_s": item.get("min_duration_s"),
                "max_duration_s": item.get("max_duration_s"),
                "resolutions": resolutions,
                "default_resolution": pricing.get("default_resolution"),
                "ratios": ratios,
                "max_images": pricing.get("max_images"),
                "max_videos": pricing.get("max_videos"),
                "max_audios": pricing.get("max_audios"),
                "max_prompt_chars": item.get("max_prompt_chars"),
                "credits_per_second": item.get("credits_per_unit"),
                "unit": item.get("unit"),
                "available": bool(item.get("available", True)),
            })
        return entries

    def api_models(self, query):
        provider = (query.get("provider", [""])[0] or "").strip().lower()
        models, errors = [], {}
        if provider in ("", "all", "nonlinear"):
            try:
                models.extend(self.nl_catalog())
            except Exception as e:
                errors["nonlinear"] = str(e)
        if provider in ("", "all", "koko"):
            models.extend(koko_catalog())
        payload = {"ok": True, "count": len(models), "models": models,
                   "server_keys": {"nonlinear": bool(SERVER_CONFIG["nonlinear_api_key"]),
                                   "koko": False},
                   "org_id": SERVER_CONFIG["nonlinear_org_id"]}
        if errors:
            payload["errors"] = errors
        return send_json(self, payload)

    def nl_params(self, data):
        """Build NonLinear params from flat request fields plus an optional params object."""
        params = dict(data["params"]) if isinstance(data.get("params"), dict) else {}
        for src, dest in (("duration", "duration_s"), ("duration_s", "duration_s"),
                          ("ratio", "aspect_ratio"), ("aspect_ratio", "aspect_ratio"),
                          ("resolution", "resolution")):
            if data.get(src) not in (None, ""):
                params[dest] = data[src]
        if "duration_s" in params:
            try:
                params["duration_s"] = int(params["duration_s"])
            except (TypeError, ValueError):
                raise ValueError("duration must be an integer number of seconds.")
        if isinstance(data.get("with_audio"), bool):
            params["with_audio"] = data["with_audio"]
        if isinstance(data.get("seed"), int):
            params["seed"] = data["seed"]
        assets = [a.strip() for a in (data.get("reference_asset_ids") or []) if isinstance(a, str) and a.strip()]
        if assets:
            params["reference_asset_ids"] = assets[:30]
        return params

    def api_quote(self, data):
        provider = str(data.get("provider") or "nonlinear").strip().lower()
        model_id = str(data.get("model") or data.get("model_id") or "").strip()
        if not model_id:
            raise ValueError("model is required.")
        if provider == "koko":
            if model_id not in MODEL_SPECS:
                raise ValueError("Unsupported KOKO model: %s. Call GET /api/v1/models?provider=koko."
                                 % model_id)
            return send_json(self, {"ok": True, "provider": "koko", "model_id": model_id,
                                    "credits": KOKO_CREDITS.get(model_id), "unit": "video",
                                    "note": "KOKO bills per video and refunds failed tasks."})
        params = self.nl_params(data)
        org = self.nl_org(data)
        body = {"model_id": model_id}
        if params:
            body["params"] = params
        result = self.nl_request("POST", "/quote", self.nl_key(data), body, org_id=org)
        return send_json(self, {"ok": True, "provider": "nonlinear", "model_id": model_id,
                                "credits": result.get("credits"),
                                "balance": result.get("balance"),
                                "affordable": result.get("affordable"),
                                "eta_ms": result.get("eta_ms"),
                                "params": result.get("params") or params,
                                "raw": result})

    def api_submit(self, data):
        provider = str(data.get("provider") or "nonlinear").strip().lower()
        model_id = str(data.get("model") or data.get("model_id") or "").strip()
        prompt = str(data.get("prompt") or "").strip()
        if not model_id:
            raise ValueError("model is required.")
        if not prompt:
            raise ValueError("prompt is required.")
        if provider == "koko":
            return self.api_submit_koko(data, model_id, prompt)

        refs = data.get("reference_images") or []
        if not isinstance(refs, list):
            raise ValueError("reference_images must be an array of HTTPS or data: URLs.")
        if len(refs) > 30:
            raise ValueError("reference_images supports at most 30 items.")
        params = self.nl_params(data)
        assets = list(params.get("reference_asset_ids") or [])
        if refs:
            for index, ref in enumerate(refs):
                assets.append(self.upload_reference(ref, index))
            params["reference_asset_ids"] = assets[:30]
        body = {"model_id": model_id, "prompt": prompt}
        org = self.nl_org(data)
        if org:
            body["org_id"] = org
        negative = str(data.get("negative_prompt") or "").strip()
        if negative:
            body["negative_prompt"] = negative
        if params:
            body["params"] = params
        client_idem = str(data.get("idempotency_key") or "").strip()
        idem = client_idem if re.fullmatch(r"[A-Za-z0-9_-]{8,80}", client_idem) else "sps" + secrets.token_hex(14)
        result = self.nl_request("POST", "/generations", self.nl_key(data), body,
                                 idempotency_key=idem, org_id=org)
        return send_json(self, {"ok": True, "provider": "nonlinear",
                                "task_id": response_task_id(result),
                                "status": result.get("status") or "queued",
                                "model": model_id,
                                "credits": result.get("cost_credits"),
                                "idempotency_key": idem,
                                "params": params,
                                "poll": "/api/v1/generations/" + (response_task_id(result) or "{id}"),
                                "raw": result})

    def api_submit_koko(self, data, model_id, prompt):
        if model_id not in MODEL_SPECS:
            raise ValueError("Unsupported KOKO model: %s. Call GET /api/v1/models?provider=koko."
                             % model_id)
        api_key = str(data.get("api_key") or "").strip()
        if not api_key:
            raise ValueError("KOKO needs your own api_key in the request body: the server has no shared KOKO key.")
        try:
            duration = int(data.get("duration", 15))
        except (TypeError, ValueError):
            raise ValueError("duration must be an integer number of seconds.")
        ratio = str(data.get("ratio") or "9:16")
        resolution = str(data.get("resolution") or "720p")
        validate_video_request(model_id, prompt, duration, ratio, resolution)
        spec = MODEL_SPECS[model_id]
        images = [self.as_data_url(r, "image", 6) for r in (data.get("reference_images") or [])[:spec["max_images"]]]
        videos = []
        if spec["max_videos"]:
            videos = [self.as_data_url(r, "video", 20) for r in (data.get("reference_videos") or [])[:spec["max_videos"]]]
        body = {"model": model_id, "prompt": prompt, "duration": duration,
                "ratio": ratio, "resolution": resolution, "count": 1}
        if images:
            body["image_urls"] = images
        if videos:
            body["video_urls"] = videos
        result = self.submit_video(body, api_key, videos)
        task_id = response_task_id(result)
        return send_json(self, {"ok": True, "provider": "koko", "task_id": task_id,
                                "status": result.get("status") or "queued", "model": model_id,
                                "credits": KOKO_CREDITS.get(model_id),
                                "poll": "/api/v1/generations/" + (task_id or "{id}") + "?provider=koko",
                                "raw": result})

    def api_generation(self, task_id, query):
        if not task_id or not re.fullmatch(r"[A-Za-z0-9._:-]{3,200}", task_id):
            raise ValueError("Invalid task id.")
        provider = (query.get("provider", ["nonlinear"])[0] or "nonlinear").strip().lower()
        if provider == "koko":
            return self.api_status_koko(task_id)
        data = self.nl_request("GET", "/generations/" + task_id, self.nl_key({}),
                               org_id=self.nl_org({}))
        assets = data.get("assets") if isinstance(data.get("assets"), list) else []
        video = next((a for a in assets if isinstance(a, dict) and a.get("kind") == "video" and a.get("url")), None)
        if not video:
            video = next((a for a in assets if isinstance(a, dict) and a.get("url")), None)
        params = data.get("params") if isinstance(data.get("params"), dict) else {}
        return send_json(self, {
            "ok": True, "provider": "nonlinear", "task_id": task_id,
            "status": data.get("status"),
            "progress": data.get("progress"),
            "model": data.get("model_id"),
            "duration_s": params.get("duration_s"),
            "resolution": params.get("resolution"),
            "video_url": media_url(video.get("url")) if video else "",
            "created_at": data.get("created_at"),
            "finished_at": data.get("finished_at"),
            "error": upstream_error_message(data),
            "raw": data,
        })

    def api_status_koko(self, task_id):
        api_key = (self.headers.get("X-Provider-Key") or "").strip()
        if not api_key:
            raise ValueError("KOKO status needs your KOKO key in the 'X-Provider-Key' header.")
        data = self.koko_request("GET", "/videos/" + task_id, api_key)
        status = data.get("status") or find_field(data, "status")
        return send_json(self, {"ok": True, "provider": "koko", "task_id": task_id,
                                "status": status,
                                "video_url": find_field(data, "video_url"),
                                "error": find_field(data, "failure_reason") or find_field(data, "message"),
                                "raw": data})

    def api_file_get(self, name):
        if not name or Path(name).name != name:
            raise ValueError("Invalid filename.")
        path = DOWNLOADS / name
        if not path.is_file():
            return send_json(self, {"error": "File not found"}, 404)
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % name)
        self.end_headers()
        self.wfile.write(data)

    def upload_reference(self, ref, index):
        """Store one HTTPS or data: reference on NonLinear and return its asset id."""
        ref = str(ref or "").strip()
        if not ref:
            raise ValueError("reference_images[%d] is empty." % index)
        if ref.startswith("data:"):
            header, _, payload = ref.partition(",")
            mime = header[5:].split(";", 1)[0].strip().lower() or "application/octet-stream"
            try:
                raw = base64.b64decode(payload, validate=True)
            except Exception:
                raise ValueError("reference_images[%d] is not valid base64 data." % index)
            filename = "reference_%d" % (index + 1)
        else:
            url = safe_external_url(ref)
            req = Request(url, headers={"User-Agent": "SeedancePromptStudio/1.0"})
            try:
                with open_url(req) as resp:
                    mime = (resp.headers.get("Content-Type", "") or "").split(";", 1)[0].strip().lower()
                    raw = resp.read(15 * 1024 * 1024 + 1)
            except Exception as e:
                raise RuntimeError("Could not download reference_images[%d]: %s" % (index, e))
            filename = Path(urlparse(url).path).name or ("reference_%d" % (index + 1))
        if not raw:
            raise ValueError("reference_images[%d] is empty." % index)
        if len(raw) > 15 * 1024 * 1024:
            raise ValueError("reference_images[%d] is larger than 15 MB." % index)
        if not (mime.startswith("image/") or mime.startswith("video/") or mime.startswith("audio/")):
            raise ValueError("reference_images[%d] is not an image/video/audio file (Content-Type: %s)."
                             % (index, mime or "unknown"))
        filename = re.sub(r"[^A-Za-z0-9._-]+", "_", filename)[:80] or ("reference_%d" % (index + 1))
        return self.nl_upload_bytes(raw, mime, filename, {}).get("id", "")

    def as_data_url(self, ref, kind, max_mb):
        """KOKO takes data URLs; accept a data URL as-is or fetch an HTTPS one."""
        ref = str(ref or "").strip()
        if ref.startswith("data:"):
            return ref
        url = safe_external_url(ref)
        req = Request(url, headers={"User-Agent": "SeedancePromptStudio/1.0"})
        try:
            with open_url(req) as resp:
                mime = (resp.headers.get("Content-Type", "") or "").split(";", 1)[0].strip().lower()
                raw = resp.read(max_mb * 1024 * 1024 + 1)
        except Exception as e:
            raise RuntimeError("Could not download %s reference %s: %s" % (kind, url, e))
        if len(raw) > max_mb * 1024 * 1024:
            raise ValueError("%s reference is larger than %d MB." % (kind.capitalize(), max_mb))
        if not mime.startswith(kind + "/"):
            raise ValueError("Reference %s is not a %s file (Content-Type: %s)." % (url, kind, mime or "unknown"))
        return "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii"))


def _tool_list_models():
    return {
        "name": "list_video_models",
        "description": ("List the video generation models this server can call. Returns each model's provider, id, "
                        "task, supported durations, aspect ratios, resolutions, reference limits, prompt limit and "
                        "credit price. Call this first so you pick a model that supports the requested duration."),
        "parameters": {
            "type": "object",
            "properties": {
                "provider": {"type": "string", "enum": ["all", "nonlinear", "koko"],
                             "description": "Filter by provider. Defaults to all."},
            },
        },
    }


def _tool_quote():
    return {
        "name": "quote_video",
        "description": ("Price a video generation before spending credits. Returns the credits that will be frozen, "
                        "the account balance, whether the balance is enough and the estimated runtime. Free to call. "
                        "Always quote before submitting unless the user said money is no object."),
        "parameters": {
            "type": "object",
            "properties": {
                "provider": {"type": "string", "enum": ["nonlinear", "koko"], "description": "Defaults to nonlinear."},
                "model": {"type": "string", "description": "Model id from list_video_models, e.g. seedance-2.5-ref."},
                "duration": {"type": "integer", "description": "Video length in seconds."},
                "ratio": {"type": "string", "description": "Aspect ratio such as 9:16 or 16:9."},
                "resolution": {"type": "string", "description": "Resolution such as 720p or 1080p."},
                "with_audio": {"type": "boolean", "description": "Ask the model to generate an audio track."},
                "reference_asset_ids": {"type": "array", "items": {"type": "string"},
                                        "description": "Already-uploaded NonLinear asset ids to use as references."},
            },
            "required": ["model"],
        },
    }


def _tool_submit():
    return {
        "name": "submit_video",
        "description": ("Submit a video generation task and return its task id. This spends credits: NonLinear freezes "
                        "them on submit and refunds failed tasks; KOKO bills per video and refunds failures. "
                        "Pass idempotency_key to make retries safe. Then poll get_video_task until the status is "
                        "succeeded or failed."),
        "parameters": {
            "type": "object",
            "properties": {
                "provider": {"type": "string", "enum": ["nonlinear", "koko"], "description": "Defaults to nonlinear."},
                "model": {"type": "string", "description": "Model id from list_video_models."},
                "prompt": {"type": "string", "description": "Full generation prompt, including shot timing and on-screen text rules."},
                "duration": {"type": "integer", "description": "Video length in seconds."},
                "ratio": {"type": "string", "description": "Aspect ratio such as 9:16 or 16:9."},
                "resolution": {"type": "string", "description": "Resolution such as 720p or 1080p."},
                "with_audio": {"type": "boolean", "description": "Ask the model to generate an audio track."},
                "negative_prompt": {"type": "string", "description": "What to avoid."},
                "reference_images": {"type": "array", "items": {"type": "string"},
                                     "description": "HTTPS URLs or data: URLs of reference images. They are uploaded for you."},
                "reference_asset_ids": {"type": "array", "items": {"type": "string"},
                                        "description": "Already-uploaded NonLinear asset ids."},
                "api_key": {"type": "string", "description": "Required for provider=koko: your own KOKO key."},
                "idempotency_key": {"type": "string", "description": "8-80 chars; reuse it so a retry cannot double-charge."},
            },
            "required": ["model", "prompt"],
        },
    }


def _tool_status():
    return {
        "name": "get_video_task",
        "description": ("Check a generation task. Returns status, progress, the finished video URL when ready, and the "
                        "upstream failure reason when it failed. Poll every 15-30 seconds; typical runtimes are 2-6 minutes."),
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task id returned by submit_video."},
                "provider": {"type": "string", "enum": ["nonlinear", "koko"], "description": "Defaults to nonlinear."},
            },
            "required": ["task_id"],
        },
    }


def _tool_download():
    return {
        "name": "download_video",
        "description": ("Save a finished video onto the server and return a relative URL you can fetch with the same "
                        "API token. Use it when the upstream video URL is short-lived."),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "HTTPS URL of the finished video."},
                "filename": {"type": "string", "description": "Desired file name, e.g. rokid_hook_en.mp4."},
            },
            "required": ["url"],
        },
    }


def build_tool_definitions(base):
    """OpenAI/Claude-style function definitions for /api/v1."""
    tools = []
    for factory in (_tool_list_models, _tool_quote, _tool_submit, _tool_status, _tool_download):
        tool = factory()
        tool["endpoint_base"] = base
        tools.append(tool)
    return tools


def build_openapi(base):
    """OpenAPI 3.0 description of /api/v1 so any model or agent can learn the API from one fetch."""
    def schema(name, description, props, required=None):
        body = {"type": "object", "properties": props}
        if required:
            body["required"] = required
        return {name: {"description": description, "content": {"application/json": {"schema": body}}}}

    ref = {"type": "string", "description": "HTTPS URL or data: URL; uploaded to NonLinear for you."}
    submit_props = {
        "provider": {"type": "string", "enum": ["nonlinear", "koko"], "default": "nonlinear"},
        "model": {"type": "string", "example": "seedance-2.5-ref"},
        "prompt": {"type": "string"},
        "duration": {"type": "integer", "example": 30},
        "ratio": {"type": "string", "example": "9:16"},
        "resolution": {"type": "string", "example": "720p"},
        "with_audio": {"type": "boolean"},
        "negative_prompt": {"type": "string"},
        "reference_images": {"type": "array", "items": ref},
        "reference_videos": {"type": "array", "items": ref},
        "reference_asset_ids": {"type": "array", "items": {"type": "string"}},
        "api_key": {"type": "string", "description": "Required for provider=koko."},
        "idempotency_key": {"type": "string"},
    }
    return {
        "openapi": "3.0.3",
        "info": {
            "title": "Seedance Prompt Studio - machine API",
            "version": "1.0.0",
            "description": ("Generate videos through KOKO or NonLinear. Authenticate with "
                            "'Authorization: Bearer <api_token>' (token is in api_token.txt next to app.py, "
                            "or SPS_API_TOKEN). Typical flow: GET /api/v1/models -> POST /api/v1/quote -> "
                            "POST /api/v1/generations -> poll GET /api/v1/generations/{task_id} -> "
                            "POST /api/v1/files to save the result."),
        },
        "servers": [{"url": base}],
        "components": {"securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}}},
        "security": [{"bearerAuth": []}],
        "paths": {
            "/api/v1/health": {"get": {"summary": "Liveness probe (no token required)",
                                       "responses": {"200": {"description": "ok"}}}},
            "/api/v1/models": {"get": {
                "summary": "List video models with limits and prices",
                "parameters": [{"name": "provider", "in": "query", "schema": {"type": "string",
                                                                               "enum": ["all", "nonlinear", "koko"]}}],
                "responses": {"200": {"description": "Model catalog"}}}},
            "/api/v1/quote": {"post": {
                "summary": "Price a generation (free)",
                "requestBody": schema("QuoteRequest", "Model and parameters to price", {
                    "provider": {"type": "string", "enum": ["nonlinear", "koko"], "default": "nonlinear"},
                    "model": {"type": "string"},
                    "duration": {"type": "integer"},
                    "ratio": {"type": "string"},
                    "resolution": {"type": "string"},
                    "with_audio": {"type": "boolean"},
                    "reference_asset_ids": {"type": "array", "items": {"type": "string"}},
                }, ["model"])["QuoteRequest"],
                "responses": {"200": {"description": "credits, balance, affordable, eta_ms"}}}},
            "/api/v1/generations": {"post": {
                "summary": "Submit a video generation task",
                "requestBody": schema("SubmitRequest", "Task to create", submit_props, ["model", "prompt"])["SubmitRequest"],
                "responses": {"200": {"description": "task_id, status, credits"}}}},
            "/api/v1/generations/{task_id}": {"get": {
                "summary": "Poll a task",
                "parameters": [{"name": "task_id", "in": "path", "required": True, "schema": {"type": "string"}},
                               {"name": "provider", "in": "query", "schema": {"type": "string",
                                                                              "enum": ["nonlinear", "koko"]}}],
                "responses": {"200": {"description": "status, progress, video_url, error"}}}},
            "/api/v1/files": {"post": {
                "summary": "Download an upstream video onto this server",
                "requestBody": schema("DownloadRequest", "Video to save", {
                    "url": {"type": "string"}, "filename": {"type": "string"}}, ["url"])["DownloadRequest"],
                "responses": {"200": {"description": "filename and relative url"}}}},
            "/api/v1/files/{name}": {"get": {
                "summary": "Fetch a saved video",
                "parameters": [{"name": "name", "in": "path", "required": True, "schema": {"type": "string"}}],
                "responses": {"200": {"description": "Video bytes"}}}},
        },
    }


def port_in_use(host, port):
    probe_host = "127.0.0.1" if host == "0.0.0.0" else host
    try:
        with socket.create_connection((probe_host, port), timeout=0.5):
            return True
    except OSError:
        return False


def main():
    lan = lan_ipv4_addresses()
    print("\nSeedance Prompt Studio is running")
    print("  Local:  http://127.0.0.1:%d" % PORT)
    if HOST == "0.0.0.0":
        for ip in lan:
            print("  LAN:    http://%s:%d" % (ip, PORT))
    else:
        print("  LAN:    http://%s:%d" % (HOST, PORT))
    print("  Access password: %s" % ACCESS_CODE)
    if SERVER_CONFIG["deepseek_api_key"]:
        print("  Unified DeepSeek key: configured (server_config.json / SPS_DEEPSEEK_KEY)")
    else:
        print("  Unified DeepSeek key: not configured (each user may enter their own)")
    if SERVER_CONFIG["nonlinear_api_key"]:
        org = SERVER_CONFIG["nonlinear_org_id"]
        print("  Unified NonLinear key: configured%s" % (" (org pool %s)" % org if org else ""))
    else:
        print("  Unified NonLinear key: not configured (each user may enter their own)")
    if ACCESS_CODE_CREATED:
        print("  (new password saved to access_code.txt next to app.py)")
    print("  Change it via SPS_PASSWORD env var or by editing access_code.txt, then restart.")
    print("  API keys are received per request and are not written to disk.")
    print("  Machine API (Bearer token, no cookie): http://127.0.0.1:%d/api/v1" % PORT)
    print("  API token: %s" % API_TOKEN)
    if API_TOKEN_CREATED:
        print("  (new token saved to api_token.txt next to app.py)")
    print("  Machine docs: http://127.0.0.1:%d/api/v1/openapi.json" % PORT)
    print("  Change the token via SPS_API_TOKEN env var or by editing api_token.txt, then restart.\n")
    if HOST == "0.0.0.0" and not lan:
        print("  No LAN address detected - only this machine can connect.\n")
    elif len(lan) > 1:
        print("  Multiple addresses found; give colleagues the one on your normal network (check with ipconfig).\n")
    if port_in_use(HOST, PORT):
        print("  Port %d is already in use - server not started." % PORT)
        print("  Close the program using it, or start with another port:")
        print("    set SPS_PORT=9000   (Windows)   export SPS_PORT=9000   (macOS/Linux)\n")
        return
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    if not os.environ.get("SPS_NO_BROWSER"):
        threading.Timer(1.0, lambda: webbrowser.open("http://127.0.0.1:%d" % PORT)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        print("Server stopped.")

if __name__ == "__main__":
    main()
