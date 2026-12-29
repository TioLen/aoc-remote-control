#!/usr/bin/env python3
"""Inject a media file into AOC Smart TV (SAPHI OS) native player via DIAL + UPnP/SOAP."""
import sys
import argparse
import subprocess
import time
import urllib.request
import urllib.error
from pathlib import Path


def discover_tv_aw_url() -> str:
    """Run ssdp_discovery.py in the same folder to locate the dynamic AwoX port."""
    script_dir = Path(__file__).resolve().parent
    ssdp_script = script_dir / "ssdp_discovery.py"
    out = subprocess.check_output([sys.executable, str(ssdp_script)], text=True, timeout=10).strip()
    if not out:
        raise RuntimeError("TV AOC não encontrada via SSDP na rede local.")
    return out


def wake_tv_ui(tv_ip: str, wait_open: float = 4.0, wait_close: float = 2.0) -> None:
    """Wake SAPHI OS graphical layer via DIAL so the native media player takes screen focus."""
    app_url = f"http://{tv_ip}:56789/apps/YouTube"
    run_url = f"{app_url}/run"
    print(f"[DIAL] Acordando interface gráfica da TV ({tv_ip})...")
    try:
        req_open = urllib.request.Request(app_url, data=b"", method="POST")
        with urllib.request.urlopen(req_open, timeout=5):
            pass
        time.sleep(wait_open)

        req_close = urllib.request.Request(run_url, method="DELETE")
        with urllib.request.urlopen(req_close, timeout=5):
            pass
        time.sleep(wait_close)
        print("[DIAL] Interface gráfica liberada.")
    except urllib.error.HTTPError as e:
        print(f"[DIAL] Aviso HTTP {e.code} ao alternar app DIAL (continuando...)", file=sys.stderr)
    except Exception as e:
        print(f"[DIAL] Aviso ao despertar UI via DIAL: {e} (continuando...)", file=sys.stderr)


def build_didl_lite(media_url: str, title: str = "AOC Cast") -> str:
    """Build the DIDL-Lite XML payload with HTML-escaped entities."""
    ns_didl = "urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/"
    ns_dc = "http://" + "purl.org/dc/elements/1.1/"
    ns_upnp = "urn:schemas-upnp-org:metadata-1-0/upnp/"

    didl = (
        f'<DIDL-Lite xmlns="{ns_didl}" xmlns:dc="{ns_dc}" xmlns:upnp="{ns_upnp}">'
        f'<item id="0" parentID="-1" restricted="1">'
        f'<dc:title>{title}</dc:title>'
        f'<upnp:class>object.item.videoItem</upnp:class>'
        f'<res protocolInfo="http-get:*:video/mp4:*">{media_url}</res>'
        f'</item>'
        f'</DIDL-Lite>'
    )
    return (
        didl
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def send_soap(control_url: str, action: str, inner_body: str) -> bool:
    """Send a UPnP AVTransport SOAP action to the TV."""
    ns_soap = "http://" + "schemas.xmlsoap.org/soap/envelope/"
    ns_enc = "http://" + "schemas.xmlsoap.org/soap/encoding/"

    envelope = (
        f'<?xml version="1.0" encoding="utf-8"?>'
        f'<s:Envelope s:encodingStyle="{ns_enc}" xmlns:s="{ns_soap}">'
        f'  <s:Body>{inner_body}</s:Body>'
        f'</s:Envelope>'
    ).encode("utf-8")

    req = urllib.request.Request(
        control_url,
        data=envelope,
        method="POST",
        headers={
            "Content-Type": "text/xml; charset=utf-8",
            "SOAPACTION": f'"urn:schemas-upnp-org:service:AVTransport:1#{action}"',
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read().decode("utf-8", errors="ignore")
            if resp.status == 200 and f"{action}Response" in body:
                print(f"[UPnP] {action}: 200 OK")
                return True
            print(f"[UPnP] {action} resposta inesperada ({resp.status}): {body[:200]}", file=sys.stderr)
            return False
    except Exception as e:
        print(f"[UPnP] Erro em {action}: {e}", file=sys.stderr)
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Inject media into AOC Smart TV via DIAL + UPnP/SOAP")
    parser.add_argument("--tv", default=None, help="TV control URL (opcional; se omitido, descobre via SSDP)")
    parser.add_argument("--media", required=True, help="HTTP URL of the media file (ex: http://192.168.1)")
    parser.add_argument("--title", default="AOC Cast", help="Título exibido no player da TV")
    parser.add_argument("--no-wake", action="store_true", help="Pula o gatilho DIAL de despertar tela (use se o player já estiver aberto)")
    args = parser.parse_args()

    if args.tv:
        tv_control = args.tv.rstrip("/")
        tv_ip = tv_control.replace("http://", "").split(":")[0]
    else:
        aw_url = discover_tv_aw_url().rstrip("/")
        tv_host = aw_url[:-3] if aw_url.endswith("/aw") else aw_url
        tv_ip = tv_host.replace("http://", "").split(":")[0]
        tv_control = f"{tv_host}/aw/MediaRenderer_AVTransport/control"
        print(f"[SSDP] TV detectada em {tv_control}")

    media_url = args.media.rstrip("/")

    if not args.no_wake:
        wake_tv_ui(tv_ip)

    didl = build_didl_lite(media_url, title=args.title)
    print(f"[UPnP] DIDL-Lite payload built ({len(didl)} chars)")

    set_uri_body = (
        f'<u:SetAVTransportURI xmlns:u="urn:schemas-upnp-org:service:AVTransport:1">'
        f'  <InstanceID>0</InstanceID>'
        f'  <CurrentURI>{media_url.replace("&", "&amp;")}</CurrentURI>'
        f'  <CurrentURIMetaData>{didl}</CurrentURIMetaData>'
        f'</u:SetAVTransportURI>'
    )
    if not send_soap(tv_control, "SetAVTransportURI", set_uri_body):
        sys.exit(1)

    time.sleep(1.5)

    play_body = (
        f'<u:Play xmlns:u="urn:schemas-upnp-org:service:AVTransport:1">'
        f'  <InstanceID>0</InstanceID>'
        f'  <Speed>1</Speed>'
        f'</u:Play>'
    )
    if not send_soap(tv_control, "Play", play_body):
        sys.exit(1)

    print("[UPnP] Flow complete - vídeo reproduzindo na TV AOC.")


if __name__ == "__main__":
    main()
