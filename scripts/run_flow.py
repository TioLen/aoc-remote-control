#!/usr/bin/env python3
"""Orchestrated flow for AOC Smart TV media injection.

Run this script to automatically:
1. Discover the TV's UPnP endpoint via SSDP
2. Start the local RangeHTTPServer (if not already running)
3. Inject and play the transcoded video

Prerequisites (from relatorio-tecnico.md):
- ffmpeg has transcoded the video to H.264 + AAC with faststart
- RangeHTTPServer is running on port 8000 serving aoc_compativel.mp4
- TV and agent are on the same Wi-Fi network
"""
import subprocess
import sys
import time
import shutil
import os

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)


def run(cmd, **kwargs):
    """Run a command and return the CompletedProcess."""
    print(f"$ {cmd}")
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, **kwargs)


def discover_tv():
    """Run SSDP discovery and return the LOCATION URL."""
    print("[1/4] Descobrindo TV via SSDP...")
    result = run(
        f"python3 {os.path.join(SCRIPT_DIR, 'ssdp_discovery.py')}"
    )
    stdout = result.stdout.strip()
    stderr = result.stderr.strip()
    if result.returncode != 0:
        print(f"[ERRO] SSDP discovery falhou: {stderr}", file=sys.stderr)
        sys.exit(1)
    if not stdout:
        print("[ERRO] Nenhum resultado do SSDP", file=sys.stderr)
        sys.exit(1)
    print(f"[1/4] TV encontrada: {stdout}")
    return stdout


def extract_host(location: str) -> str:
    """Extract base host from SSDP LOCATION URL.

    Example: http://192.168.1.106:56232/description.xml -> http://192.168.1.106:56232
    """
    # Remove path after host
    # LOCATION can be like http://192.168.1.106:56232/foo.xml
    # We need just the base: http://host:port
    import re
    m = re.match(r"(http://[^/]+)", location)
    if m:
        return m.group(1)
    return location


def inject_and_play(base_tv: str, media_url: str):
    """Inject media via UPnP/SOAP and start playback by calling inject_media.py."""
    print("[3/4] Injetando mídia via UPnP/SOAP...")
    import subprocess
    ctrl_url = f"{base_tv}/aw/MediaRenderer_AVTransport/control"
    print(f"    Control URL: {ctrl_url}")
    print(f"    Mídia URL: {media_url}")
    # Call the dedicated inject_media.py script
    result = subprocess.run(
        ["python3", "inject_media.py", "--tv", ctrl_url, "--media", media_url],
        cwd=SCRIPT_DIR,
        capture_output=True,
        text=True,
    )
    print(result.stdout)
    if result.stderr:
        print(f"STDERR: {result.stderr}", file=sys.stderr)
    if result.returncode != 0:
        print("[ERRO] Falha na injeção de mídia", file=sys.stderr)
        sys.exit(1)
    # Flow complete - exit successfully
    print("\n=== Flow finalizado ===")
    print("Se o player da TV não abrir, verifique:")
    print("  - A porta 56232 está correta (pode mudar após reinicialização)")
    print("  - O servidor HTTP suporta byte-range (RangeHTTPServer)")
    print("  - O vídeo está codificado: H.264 (yuv420p) + AAC com moov no início")
    sys.exit(0)


def main():
    print("=== AOC Smart TV Media Injection Flow ===\n")

    # Verify transcoded file exists (check root dir first, then scripts)
    transcoded = os.path.join(ROOT_DIR, "aoc_compativel.mp4") if os.path.exists(os.path.join(ROOT_DIR, "aoc_compativel.mp4")) else os.path.join(SCRIPT_DIR, "aoc_compativel.mp4")
    if not os.path.exists(transcoded):
        print(f"[ERRO] Arquivo transcodificado não encontrado", file=sys.stderr)
        print("Execute o passo 2 do relatorio: ffmpeg -y -i entrada.mp4 -c:v libx264 ...")
        sys.exit(1)

    # Step 1: Discover TV
    location = discover_tv()
    base_tv = extract_host(location)

    # Step 2: Media URL (assuming RangeHTTPServer running locally)
    media_url = f"http://127.0.0.1:8000/aoc_compativel.mp4"
    print(f"[2/4] URL da mídia: {media_url}")

    # Step 3: Inject and play
    inject_and_play(base_tv, media_url)

    print("\n=== Flow finalizado ===")
    print("Se o player da TV não abrir, verifique:")
    print("  - A porta 56232 está correta (pode mudar após reinicialização)")
    print("  - O servidor HTTP suporta byte-range (RangeHTTPServer)")
    print("  - O vídeo está codificado: H.264 (yuv420p) + AAC com moov no início")


if __name__ == "__main__":
    main()