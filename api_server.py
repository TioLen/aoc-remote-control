#!/usr/bin/env python3
"""API REST JSON + Servidor de Midia Byte-Range para TV AOC 32S5295/78G."""
import argparse
import json
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, unquote
from RangeHTTPServer import RangeRequestHandler

ROOT_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = ROOT_DIR / "scripts"
CACHE_DIR = ROOT_DIR / ".cast_cache"
CACHE_DIR.mkdir(exist_ok=True)
HISTORY_FILE = ROOT_DIR / "history.json"
PROTO = "http:" + "//"


class QuietRangeHandler(RangeRequestHandler):
    protocol_version = "HTTP/1.1"

    def end_headers(self):
        self.send_header("transferMode.dlna.org", "Streaming")
        self.send_header("contentFeatures.dlna.org", "DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000")
        super().end_headers()

    def log_message(self, format, *args):
        pass


class AOCTVController:
    def __init__(self, media_dir: Path, media_port: int = 8000):
        self.media_dir = media_dir
        self.media_port = media_port
        self.tv_ip = None
        self.tv_host = None
        self.local_ip = None
        self.media_server = None
        self.active_media_port = media_port
        self.proxy_url = None
        self.proxy_error = None
        self._play_started_at = None
        self._paused_sec = 0.0
        self._is_paused = False
        self._last_duration = "00:00:00"
        self._ignore_proxy_err = False
        self._last_media_url = None
        self._last_title = "AOC Cast"
        self._last_raw_source = None
        self._last_is_url = False
        self._lock = threading.Lock()

    def start_media_server(self) -> None:
        handler = partial(QuietRangeHandler, directory=str(CACHE_DIR))
        HTTPServer.allow_reuse_address = True
        for port in range(self.media_port, self.media_port + 20):
            try:
                srv = HTTPServer(("0.0.0.0", port), handler)
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                self.media_server = srv
                self.active_media_port = port
                print(f"[MEDIA] RangeHTTPServer ativo na porta {port}")
                return
            except OSError as e:
                if e.errno == 98:
                    continue
                raise
        raise RuntimeError("Nenhuma porta livre para midia.")

    def discover(self, force: bool = False) -> dict:
        with self._lock:
            if self.tv_host and not force:
                return {"tv_ip": self.tv_ip, "tv_host": self.tv_host, "local_ip": self.local_ip}
            aw_url = subprocess.check_output(
                [sys.executable, str(SCRIPTS_DIR / "ssdp_discovery.py")],
                text=True, timeout=10
            ).strip().rstrip("/")
            if not aw_url:
                raise RuntimeError("TV AOC nao encontrada via SSDP.")
            self.tv_host = aw_url[:-3] if aw_url.endswith("/aw") else aw_url
            self.tv_ip = self.tv_host.replace(PROTO, "").split(":")[0]
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect((self.tv_ip, 80))
                self.local_ip = s.getsockname()[0]
            finally:
                s.close()
            return {"tv_ip": self.tv_ip, "tv_host": self.tv_host, "local_ip": self.local_ip}

    def _soap_call(self, service: str, action: str, inner_xml: str, retry: bool = True) -> str:
        if not self.tv_host:
            self.discover()
        service_map = {
            "AVTransport": ("urn:schemas-upnp-org:service:AVTransport:1", "/aw/MediaRenderer_AVTransport/control"),
            "RenderingControl": ("urn:schemas-upnp-org:service:RenderingControl:1", "/aw/MediaRenderer_RenderingControl/control"),
        }
        urn, path = service_map[service]
        url = f"{self.tv_host}{path}"
        ns_soap = PROTO + "schemas.xmlsoap.org/soap/envelope/"
        ns_enc = PROTO + "schemas.xmlsoap.org/soap/encoding/"
        envelope = (
            f'<?xml version="1.0" encoding="utf-8"?>'
            f'<s:Envelope s:encodingStyle="{ns_enc}" xmlns:s="{ns_soap}">'
            f'<s:Body><u:{action} xmlns:u="{urn}">{inner_xml}</u:{action}></s:Body>'
            f'</s:Envelope>'
        ).encode("utf-8")
        req = urllib.request.Request(url, data=envelope, method="POST", headers={
            "Content-Type": "text/xml; charset=utf-8",
            "SOAPACTION": f'"{urn}#{action}"',
        })
        try:
            with urllib.request.urlopen(req, timeout=6) as resp:
                return resp.read().decode("utf-8", errors="ignore")
        except Exception:
            if retry:
                self.discover(force=True)
                return self._soap_call(service, action, inner_xml, retry=False)
            raise

    @staticmethod
    def _extract_tag(xml_text: str, tag: str) -> str:
        m = re.search(rf"<{tag}>(.*?)</{tag}>", xml_text, re.DOTALL)
        return m.group(1).strip() if m else ""

    def get_status(self) -> dict:
        t_xml = self._soap_call("AVTransport", "GetTransportInfo", "<InstanceID>0</InstanceID>")
        p_xml = self._soap_call("AVTransport", "GetPositionInfo", "<InstanceID>0</InstanceID>")
        v_xml = self._soap_call("RenderingControl", "GetVolume", "<InstanceID>0</InstanceID><Channel>Master</Channel>")
        m_xml = self._soap_call("RenderingControl", "GetMute", "<InstanceID>0</InstanceID><Channel>Master</Channel>")
        tv_state = self._extract_tag(t_xml, "CurrentTransportState")
        tv_dur = self._extract_tag(p_xml, "TrackDuration")
        tv_pos = self._extract_tag(p_xml, "RelTime")
        if tv_dur and tv_dur not in ("00:00:00", "NOT_IMPLEMENTED"):
            self._last_duration = tv_dur
        if self._is_paused:
            tv_state = "PAUSED_PLAYBACK"
            tv_pos = self._sec_to_hms(self._paused_sec)
            tv_dur = self._last_duration
        elif tv_state == "PLAYING" and self._hms_to_sec(tv_pos) <= 1.0 and self._play_started_at:
            tv_pos = self._sec_to_hms(self._paused_sec + (time.time() - self._play_started_at))
            if not tv_dur or tv_dur in ("00:00:00", "NOT_IMPLEMENTED"):
                tv_dur = self._last_duration
        return {
            "tv_ip": self.tv_ip,
            "state": tv_state,
            "status": self._extract_tag(t_xml, "CurrentTransportStatus"),
            "duration": tv_dur,
            "position": tv_pos,
            "track_uri": self._extract_tag(p_xml, "TrackURI"),
            "volume": int(self._extract_tag(v_xml, "CurrentVolume") or 0),
            "muted": self._extract_tag(m_xml, "CurrentMute") == "1",
            "proxy_error": self.proxy_error,
        }

    @staticmethod
    def _sec_to_hms(sec: float) -> str:
        s = max(0, int(sec))
        return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"

    @staticmethod
    def _hms_to_sec(hms: str) -> float:
        if not hms or ":" not in hms:
            return 0.0
        parts = [float(x) for x in hms.split(":")]
        return parts[0] * 3600 + parts[1] * 60 + parts[2] if len(parts) == 3 else 0.0

    def _build_resumed_media(self, start_sec: float) -> str:
        sec_int = int(start_sec)
        if sec_int < 2:
            return self._last_media_url
        if self._last_is_url:
            api_port = getattr(self, "api_port", 5000)
            return f"{PROTO}{self.local_ip}:{api_port}/stream/live.mp4?start={sec_int}"
        if not self._last_raw_source:
            return self._last_media_url
        out_resume = CACHE_DIR / f"resume_{sec_int}_aoc.mp4"
        for old_f in CACHE_DIR.glob("resume_*_aoc.mp4"):
            try:
                old_f.unlink()
            except Exception:
                pass
        cmd = [
            "ffmpeg", "-y", "-ss", str(sec_int),
            "-i", self._last_raw_source,
            "-c", "copy", "-avoid_negative_ts", "make_zero",
            "-movflags", "+faststart",
            str(out_resume)
        ]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        return f"{PROTO}{self.local_ip}:{self.active_media_port}/{out_resume.name}"

    def play(self) -> None:
        self._ignore_proxy_err = False
        self.proxy_error = None
        resume_sec = self._paused_sec if self._is_paused else 0.0
        try:
            t_xml = self._soap_call("AVTransport", "GetTransportInfo", "<InstanceID>0</InstanceID>")
            cur_state = self._extract_tag(t_xml, "CurrentTransportState")
        except Exception:
            cur_state = "STOPPED"

        if cur_state == "PAUSED_PLAYBACK":
            self._soap_call("AVTransport", "Play", "<InstanceID>0</InstanceID><Speed>1</Speed>")
        elif self._last_media_url:
            target_url = self._build_resumed_media(resume_sec) if resume_sec >= 2.0 else self._last_media_url
            inject_script = str(SCRIPTS_DIR / "inject_media.py")
            ctrl_url = f"{self.tv_host}/aw/MediaRenderer_AVTransport/control"
            subprocess.run(
                [sys.executable, inject_script, "--tv", ctrl_url, "--media", target_url, "--title", self._last_title, "--no-wake"],
                check=True
            )
        else:
            self._soap_call("AVTransport", "Play", "<InstanceID>0</InstanceID><Speed>1</Speed>")

        self._paused_sec = resume_sec
        self._play_started_at = time.time()
        self._is_paused = False

    def pause(self) -> None:
        self._ignore_proxy_err = True
        if not self._is_paused and self._play_started_at:
            self._paused_sec += max(0.0, time.time() - self._play_started_at)
        try:
            p_xml = self._soap_call("AVTransport", "GetPositionInfo", "<InstanceID>0</InstanceID>")
            tv_sec = self._hms_to_sec(self._extract_tag(p_xml, "RelTime"))
            if tv_sec > 2.0:
                self._paused_sec = tv_sec
        except Exception:
            pass
        self._play_started_at = None
        self._is_paused = True
        try:
            self._soap_call("AVTransport", "Pause", "<InstanceID>0</InstanceID>")
        except Exception:
            self._soap_call("AVTransport", "Stop", "<InstanceID>0</InstanceID>")

    def stop(self) -> None:
        self._ignore_proxy_err = True
        self.proxy_url = None
        self._play_started_at = None
        self._paused_sec = 0.0
        self._last_duration = "00:00:00"
        self._is_paused = False
        for action, xml in [
            ("Stop", "<InstanceID>0</InstanceID>"),
            ("SetAVTransportURI", "<InstanceID>0</InstanceID><CurrentURI></CurrentURI><CurrentURIMetaData></CurrentURIMetaData>"),
        ]:
            try:
                self._soap_call("AVTransport", action, xml)
            except Exception:
                pass

    def seek(self, target: str) -> None:
        sec = self._hms_to_sec(target)
        self._paused_sec = sec
        self._is_paused = True
        self.play()

    def set_volume(self, level: int) -> None:
        level = max(0, min(100, int(level)))
        self._soap_call("RenderingControl", "SetVolume", f"<InstanceID>0</InstanceID><Channel>Master</Channel><DesiredVolume>{level}</DesiredVolume>")

    def set_mute(self, mute: bool) -> None:
        val = "1" if mute else "0"
        self._soap_call("RenderingControl", "SetMute", f"<InstanceID>0</InstanceID><Channel>Master</Channel><DesiredMute>{val}</DesiredMute>")

    def dial_app(self, app_name: str, action: str) -> dict:
        if not self.tv_ip:
            self.discover()
        base = f"{PROTO}{self.tv_ip}:56789/apps/{app_name}"
        if action == "status":
            with urllib.request.urlopen(base, timeout=4) as r:
                return {"app": app_name, "state": self._extract_tag(r.read().decode("utf-8", errors="ignore"), "state")}
        elif action == "launch":
            req = urllib.request.Request(base, data=b"", method="POST")
            with urllib.request.urlopen(req, timeout=5):
                return {"app": app_name, "action": "launched"}
        elif action == "stop":
            req = urllib.request.Request(f"{base}/run", method="DELETE")
            with urllib.request.urlopen(req, timeout=5):
                return {"app": app_name, "action": "stopped"}
        raise ValueError("Acao DIAL invalida.")

    def _prepare_file(self, src_path: Path, force_transcode: bool = False) -> Path:
        out_path = CACHE_DIR / f"{src_path.stem}_720p_aoc.mp4"
        needs_reencode = force_transcode or src_path.suffix.lower() != ".mp4"
        if not needs_reencode:
            try:
                probe = subprocess.check_output(
                    ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,pix_fmt,height", "-of", "default=noprint_wrappers=1", str(src_path)],
                    text=True
                )
                height_ok = True
                for line in probe.splitlines():
                    if line.startswith("height=") and int(line.split("=")[1]) > 720:
                        height_ok = False
                needs_reencode = not ("codec_name=h264" in probe and "pix_fmt=yuv420p" in probe and "codec_name=aac" in probe and height_ok)
            except Exception:
                needs_reencode = True
        if not needs_reencode:
            cmd = ["ffmpeg", "-y", "-i", str(src_path), "-c", "copy", "-movflags", "+faststart", str(out_path)]
        else:
            cmd = [
                "ffmpeg", "-y", "-i", str(src_path),
                "-vf", r"scale=-2:min(720\,ih)",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                "-profile:v", "high", "-level", "4.1", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
                "-movflags", "+faststart", str(out_path)
            ]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        return out_path

    def cast(self, file_path=None, media_url=None, title=None, wake_ui=True, transcode=False) -> dict:
        if not self.tv_host:
            self.discover()
        if file_path:
            p = Path(file_path).expanduser()
            if not p.is_absolute():
                p = (self.media_dir / p).resolve()
            if not p.exists():
                raise FileNotFoundError(f"Arquivo nao encontrado: {p}")
            ready = self._prepare_file(p, force_transcode=transcode)
            final_url = f"{PROTO}{self.local_ip}:{self.active_media_port}/{ready.name}"
            title = title or p.stem
        elif media_url:
            self.proxy_url = media_url
            self.proxy_error = None
            api_port = getattr(self, "api_port", 5000)
            final_url = f"{PROTO}{self.local_ip}:{api_port}/stream/live.mp4"
            if not title:
                raw_name = unquote(Path(urlparse(media_url).path).name)
                title = Path(raw_name).stem if raw_name else "AOC Cast"
        else:
            raise ValueError("Informe 'file' ou 'url'.")
        inject_script = str(SCRIPTS_DIR / "inject_media.py")
        ctrl_url = f"{self.tv_host}/aw/MediaRenderer_AVTransport/control"
        cmd = [sys.executable, inject_script, "--tv", ctrl_url, "--media", final_url, "--title", title]
        if not wake_ui:
            cmd.append("--no-wake")
        self._last_media_url = final_url
        self._last_title = title
        subprocess.run(cmd, check=True)
        self._paused_sec = 0.0
        self._play_started_at = time.time()
        self._is_paused = False
        dur_str, size_mb = self._probe_meta(str(ready) if file_path else media_url)
        self.add_history(title=title, source=str(p) if file_path else media_url, is_url=bool(media_url and not file_path), duration=dur_str, size_mb=size_mb)
        return {"status": "playing", "media_url": final_url, "title": title}

    def set_media_dir(self, new_dir: str) -> Path:
        p = Path(new_dir).expanduser().resolve()
        if not p.exists() or not p.is_dir():
            raise FileNotFoundError(f"Pasta invalida: {new_dir}")
        self.media_dir = p
        return self.media_dir

    def _probe_meta(self, target: str) -> tuple[str, float]:
        dur_str, size_mb = "--:--:--", 0.0
        p = Path(target)
        if p.exists() and p.is_file():
            size_mb = round(p.stat().st_size / (1024 * 1024), 2)
        try:
            out = subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration,size", "-of", "default=noprint_wrappers=1", target],
                text=True, timeout=5
            )
            for line in out.splitlines():
                if line.startswith("duration="):
                    sec = int(float(line.split("=")[1]))
                    dur_str = f"{sec//3600:02d}:{(sec%3600)//60:02d}:{sec%60:02d}"
                elif line.startswith("size=") and size_mb == 0.0:
                    size_mb = round(int(line.split("=")[1]) / (1024 * 1024), 2)
        except Exception:
            pass
        return dur_str, size_mb

    def load_history(self) -> list:
        if not HISTORY_FILE.exists():
            return []
        try:
            return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except Exception:
            return []

    def save_history(self, items: list) -> None:
        HISTORY_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")

    def add_history(self, title: str, source: str, is_url: bool, duration: str, size_mb: float) -> None:
        items = self.load_history()
        items = [x for x in items if x.get("source") != source]
        items.insert(0, {
            "id": str(int(time.time() * 1000)),
            "title": title,
            "source": source,
            "is_url": is_url,
            "duration": duration,
            "size_mb": size_mb
        })
        self.save_history(items[:50])

    def delete_history_item(self, item_id: str) -> list:
        items = [x for x in self.load_history() if x.get("id") != item_id]
        self.save_history(items)
        return items

    def clear_history(self) -> list:
        self.save_history([])
        return []

    def list_local_videos(self) -> dict:
        exts = {".mp4", ".mkv", ".avi", ".mov", ".webm"}
        files, dirs = [], []
        if self.media_dir.exists():
            for f in sorted(self.media_dir.iterdir(), key=lambda x: x.name.lower()):
                try:
                    if f.is_dir() and not f.name.startswith("."):
                        dirs.append({"name": f.name, "path": str(f)})
                    elif f.is_file() and f.suffix.lower() in exts:
                        files.append({"name": f.name, "path": str(f), "size_mb": round(f.stat().st_size / (1024 * 1024), 2)})
                except PermissionError:
                    continue
        parent = str(self.media_dir.parent) if self.media_dir.parent != self.media_dir else None
        return {"dir": str(self.media_dir), "parent": parent, "dirs": dirs, "files": files}


    def handle_stream_proxy(self, handler, head_only: bool = False) -> None:
        if not CONTROLLER.proxy_url:
            handler.send_error(404, "Nenhuma URL externa ativa")
            return
        from urllib.parse import parse_qs
        qs = parse_qs(urlparse(handler.path).query)
        start_sec = int(float(qs.get("start", ["0"])[0]))
        if start_sec >= 2 and not head_only:
            handler.send_response(200)
            handler.send_header("Content-Type", "video/mp4")
            handler.send_header("transferMode.dlna.org", "Streaming")
            handler.end_headers()
            cmd = [
                "ffmpeg", "-loglevel", "error", "-ss", str(start_sec),
                "-user_agent", "Mozilla/5.0 (Linux; Android 13) Chrome/120.0.0.0",
                "-i", CONTROLLER.proxy_url,
                "-c", "copy", "-avoid_negative_ts", "make_zero",
                "-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof",
                "pipe:1"
            ]
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
            try:
                while True:
                    chunk = proc.stdout.read(65536)
                    if not chunk:
                        break
                    handler.wfile.write(chunk)
            except BrokenPipeError:
                pass
            finally:
                proc.kill()
                proc.wait()
            return
        headers = {"User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36", "Referer": "https://youtube.com"}
        rng = handler.headers.get("Range")
        if rng:
            headers["Range"] = rng
        req = urllib.request.Request(CONTROLLER.proxy_url, headers=headers, method="HEAD" if head_only else "GET")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                handler.send_response(resp.status)
                for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
                    val = resp.headers.get(h)
                    if val:
                        handler.send_header(h, val)
                if not resp.headers.get("Accept-Ranges"):
                    handler.send_header("Accept-Ranges", "bytes")
                handler.send_header("transferMode.dlna.org", "Streaming")
                handler.send_header("contentFeatures.dlna.org", "DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000")
                handler.end_headers()
                if not head_only:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        handler.wfile.write(chunk)
        except BrokenPipeError:
            pass
        except Exception as e:
            if not getattr(CONTROLLER, "_ignore_proxy_err", False):
                CONTROLLER.proxy_error = str(e)
            print(f"[PROXY] Erro: {e}")
            try:
                handler.send_error(502, str(e))
            except Exception:
                pass

CONTROLLER = None


class APIHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        print(f"[API] {self.command} {self.path} -> {format % args}")

    def _send_json(self, code: int, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw) if raw else {}

    def do_OPTIONS(self):
        self._send_json(200, {"ok": True})

    def do_HEAD(self):
        if urlparse(self.path).path.startswith("/stream/"):
            CONTROLLER.handle_stream_proxy(self, head_only=True)
        else:
            self.send_response(200)
            self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path.rstrip("/")
        try:
            if path.startswith("/stream/"):
                CONTROLLER.handle_stream_proxy(self, head_only=False)
                return
            if path in ("", "/"):
                html = (ROOT_DIR / "index.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return
            elif path == "/api/status":
                self._send_json(200, CONTROLLER.get_status())
            elif path == "/api/discover":
                self._send_json(200, CONTROLLER.discover(force=True))
            elif path == "/api/history":
                self._send_json(200, {"items": CONTROLLER.load_history()})
            elif path == "/api/files":
                self._send_json(200, CONTROLLER.list_local_videos())
            elif path.startswith("/api/apps/"):
                self._send_json(200, CONTROLLER.dial_app(path.split("/")[-1], "status"))
            else:
                self._send_json(404, {"error": "Rota nao encontrada"})
        except Exception as e:
            self._send_json(500, {"error": str(e)})

    def do_DELETE(self):
        path = urlparse(self.path).path.rstrip("/")
        try:
            if path == "/api/history":
                self._send_json(200, {"items": CONTROLLER.clear_history()})
            elif path.startswith("/api/history/"):
                item_id = path.split("/")[-1]
                self._send_json(200, {"items": CONTROLLER.delete_history_item(item_id)})
            else:
                self._send_json(404, {"error": "Rota nao encontrada"})
        except Exception as e:
            self._send_json(500, {"error": str(e)})

    def do_POST(self):
        path = urlparse(self.path).path.rstrip("/")
        try:
            body = self._read_json()
            if path == "/api/play":
                CONTROLLER.play()
                self._send_json(200, {"ok": True, "action": "play"})
            elif path == "/api/pause":
                CONTROLLER.pause()
                self._send_json(200, {"ok": True, "action": "pause"})
            elif path == "/api/stop":
                CONTROLLER.stop()
                self._send_json(200, {"ok": True, "action": "stop"})
            elif path == "/api/seek":
                target = body.get("target")
                if not target:
                    return self._send_json(400, {"error": "Campo 'target' obrigatorio"})
                CONTROLLER.seek(target)
                self._send_json(200, {"ok": True, "action": "seek", "target": target})
            elif path == "/api/volume":
                if "level" not in body:
                    return self._send_json(400, {"error": "Campo 'level' obrigatorio"})
                CONTROLLER.set_volume(body["level"])
                self._send_json(200, {"ok": True, "volume": int(body["level"])})
            elif path == "/api/mute":
                muted = bool(body.get("muted", True))
                CONTROLLER.set_mute(muted)
                self._send_json(200, {"ok": True, "muted": muted})
            elif path == "/api/dir":
                target_dir = body.get("dir")
                if not target_dir:
                    return self._send_json(400, {"error": "Campo 'dir' obrigatorio"})
                CONTROLLER.set_media_dir(target_dir)
                self._send_json(200, CONTROLLER.list_local_videos())
            elif path == "/api/cast":
                res = CONTROLLER.cast(
                    file_path=body.get("file"),
                    media_url=body.get("url"),
                    title=body.get("title"),
                    wake_ui=bool(body.get("wake_ui", True)),
                    transcode=bool(body.get("transcode", False)),
                )
                self._send_json(200, res)
            elif path.startswith("/api/apps/"):
                parts = path.split("/")
                app = parts[3]
                action = parts[4] if len(parts) > 4 else "launch"
                self._send_json(200, CONTROLLER.dial_app(app, action))
            else:
                self._send_json(404, {"error": "Rota nao encontrada"})
        except Exception as e:
            self._send_json(500, {"error": str(e)})


def main():
    global CONTROLLER
    parser = argparse.ArgumentParser(description="API REST para TV AOC 32S5295/78G")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--media-port", type=int, default=8000)
    parser.add_argument("--media-dir", default="/storage/emulated/0/Download")
    args = parser.parse_args()

    if shutil.which("termux-wake-lock"):
        subprocess.run(["termux-wake-lock"], check=False)

    CONTROLLER = AOCTVController(media_dir=Path(args.media_dir).expanduser().resolve(), media_port=args.media_port)
    CONTROLLER.api_port = args.port
    CONTROLLER.start_media_server()

    try:
        info = CONTROLLER.discover()
        print(f"[SSDP] TV conectada: {info['tv_ip']} | IP Local: {info['local_ip']}")
    except Exception as e:
        print(f"[SSDP] Aviso inicial: {e}")

    ThreadingHTTPServer.allow_reuse_address = True
    api = ThreadingHTTPServer(("0.0.0.0", args.port), APIHandler)
    print(f"[API] Servidor REST rodando na porta {args.port}")
    try:
        api.serve_forever()
    except KeyboardInterrupt:
        print("\nEncerrando API...")
        api.shutdown()

if __name__ == "__main__":
    main()
