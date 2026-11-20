#!/usr/bin/env python3
"""Seedance Prompt Studio - LAN-capable helper server. Uses Python standard library."""
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.request import Request, build_opener, ProxyHandler, getproxies
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse, unquote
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

    def do_GET(self):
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
        boundary = "----sps" + secrets.token_hex(12)
        head = ("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
                "Content-Type: %s\r\n\r\n" % (boundary, filename, mime)).encode("utf-8")
        tail = ("\r\n--%s--\r\n" % boundary).encode("utf-8")
        result = self.nl_request(
            "POST", "/uploads", self.nl_key(data),
            raw_body=head + raw + tail,
            content_type="multipart/form-data; boundary=" + boundary,
            idempotency_key=None, org_id=self.nl_org(data))
        asset_id = result.get("id") if isinstance(result, dict) else ""
        if not asset_id:
            raise RuntimeError("NonLinear 上传没有返回素材 ID。")
        return send_json(self, {"ok": True, "response": result, "asset_id": asset_id})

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
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", data.get("filename", "seedance_video.mp4"))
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
    print("  API keys are received per request and are not written to disk.\n")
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
