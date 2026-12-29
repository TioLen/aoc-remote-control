#!/usr/bin/env python3
"""Orquestrador completo para transmitir qualquer vídeo local para a TV AOC 32S5295/78G.

Uso:
    python3 cast.py meu_video.mp4
    python3 cast.py /storage/emulated/0/Download/filme.mkv --transcode
    python3 cast.py outro_video.mp4 --no-wake
"""
import argparse
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from functools import partial
from http.server import HTTPServer
from pathlib import Path

from RangeHTTPServer import RangeRequestHandler

ROOT_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = ROOT_DIR / "scripts"


class QuietRangeHandler(RangeRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        print(f"[HTTP] {self.address_string()} - {format % args}")


def get_local_ip(target_ip: str) -> str:
    """Descobre o IP local da interface Wi-Fi sem usar netlink/ip addr (compatível com Termux)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target_ip, 80))
        return s.getsockname()[0]
    finally:
        s.close()


def discover_tv() -> tuple[str, str]:
    """Retorna (tv_ip, control_url) via ssdp_discovery.py."""
    aw_url = subprocess.check_output(
        [sys.executable, str(SCRIPTS_DIR / "ssdp_discovery.py")],
        text=True,
        timeout=10,
    ).strip().rstrip("/")
    if not aw_url:
        raise RuntimeError("TV AOC não encontrada na rede via SSDP.")
    tv_host = aw_url[:-3] if aw_url.endswith("/aw") else aw_url
    tv_ip = tv_host.replace("http://", "").split(":")[0]
    control_url = f"{tv_host}/aw/MediaRenderer_AVTransport/control"
    return tv_ip, control_url


def needs_transcode(video_path: Path) -> bool:
    """Verifica com ffprobe se o vídeo já está em H.264 + AAC + yuv420p."""
    if video_path.suffix.lower() != ".mp4":
        return True
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "stream=codec_name,pix_fmt",
                "-of", "default=noprint_wrappers=1",
                str(video_path),
            ],
            text=True,
        )
        has_h264 = "codec_name=h264" in out
        has_yuv = "pix_fmt=yuv420p" in out
        has_aac = "codec_name=aac" in out
        return not (has_h264 and has_yuv and has_aac)
    except Exception:
        return True


def prepare_media(input_path: Path, force_transcode: bool = False) -> Path:
    """Garante um MP4 compatível com Fast Start (+faststart)."""
    cache_dir = ROOT_DIR / ".cast_cache"
    cache_dir.mkdir(exist_ok=True)
    output_path = cache_dir / f"{input_path.stem}_aoc.mp4"

    if not force_transcode and not needs_transcode(input_path):
        print(f"[FFmpeg] Vídeo já compatível; aplicando apenas +faststart...")
        cmd = [
            "ffmpeg", "-y", "-i", str(input_path),
            "-c", "copy", "-movflags", "+faststart",
            str(output_path),
        ]
    else:
        print(f"[FFmpeg] Convertendo para H.264 High@4.1 + AAC + faststart...")
        cmd = [
            "ffmpeg", "-y", "-i", str(input_path),
            "-vf", "scale=-2:min(720\\,ih)", "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-profile:v", "high", "-level", "4.1", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
            "-movflags", "+faststart",
            str(output_path),
        ]

    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    return output_path


def start_http_server(serve_dir: Path, port: int = 8000) -> tuple[HTTPServer, int]:
    """Inicia o servidor HTTP/1.1 com Byte-Range em background, buscando uma porta livre se necessário."""
    handler = partial(QuietRangeHandler, directory=str(serve_dir))
    HTTPServer.allow_reuse_address = True
    for candidate_port in range(port, port + 20):
        try:
            server = HTTPServer(("0.0.0.0", candidate_port), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            print(f"[HTTP] RangeHTTPServer ativo na porta {candidate_port} servindo {serve_dir}")
            return server, candidate_port
        except OSError as e:
            if e.errno == 98:
                continue
            raise
    raise RuntimeError(f"Nenhuma porta livre encontrada entre {port} e {port + 19}.")



def main() -> None:
    parser = argparse.ArgumentParser(description="Transmite vídeo local para TV AOC 32S5295/78G")
    parser.add_argument("video", help="Caminho do arquivo de vídeo (.mp4, .mkv, etc.)")
    parser.add_argument("--port", type=int, default=8000, help="Porta HTTP local (padrão: 8000)")
    parser.add_argument("--transcode", action="store_true", help="Força re-codificação completa H.264/AAC")
    parser.add_argument("--no-wake", action="store_true", help="Não executa o gatilho DIAL antes de enviar")
    args = parser.parse_args()

    video_path = Path(args.video).expanduser().resolve()
    if not video_path.exists():
        print(f"Erro: arquivo não encontrado -> {video_path}", file=sys.stderr)
        sys.exit(1)

    if shutil.which("termux-wake-lock"):
        subprocess.run(["termux-wake-lock"], check=False)

    print("[1/4] Descobrindo TV AOC na rede...")
    tv_ip, control_url = discover_tv()
    local_ip = get_local_ip(tv_ip)
    print(f"      TV: {tv_ip} | Celular: {local_ip}")

    print("[2/4] Preparando arquivo MP4 (+faststart)...")
    ready_file = prepare_media(video_path, force_transcode=args.transcode)

    print("[3/4] Subindo servidor HTTP/1.1 Byte-Range...")
    #server = start_http_server(ready_file.parent, port=args.port)
    server, active_port = start_http_server(ready_file.parent, port=args.port)
    media_url = f"http://{local_ip}:{active_port}/{ready_file.name}"


    media_url = f"http://{local_ip}:{args.port}/{ready_file.name}"
    print(f"[4/4] Injetando mídia: {media_url}")

    inject_cmd = [
        sys.executable,
        str(SCRIPTS_DIR / "inject_media.py"),
        "--tv", control_url,
        "--media", media_url,
        "--title", video_path.stem,
    ]
    if args.no_wake:
        inject_cmd.append("--no-wake")

    subprocess.run(inject_cmd, check=True)

    print("\n✅ Reprodução iniciada! Mantenha este terminal aberto enquanto assiste (Ctrl+C para encerrar).")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nEncerrando servidor...")
        server.shutdown()


if __name__ == "__main__":
    main()
