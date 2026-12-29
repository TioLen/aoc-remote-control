#!/usr/bin/env python3
"""SSDP Discovery for AOC Smart TV UPnP/DLNA discovery.

Discover the TV's media renderer endpoint via SSDP M-SEARCH.
Never hardcode the port - always discover dynamically.
"""
import socket
import re
import sys
import time


def discover(timeout: float = 5.0, retries: int = 3) -> str | None:
    """Perform SSDP M-SEARCH to discover AOC MediaRenderer.

    Returns the LOCATION URL (e.g. http://192.168.1.106:56232 description.xml)
    or None if discovery fails.
    """
    msg = (
        'M-SEARCH * HTTP/1.1\r\n'
        'HOST: 239.255.255.250:1900\r\n'
        'MAN: "ssdp:discover"\r\n'
        'MX: 2\r\n'
        'ST: urn:schemas-upnp-org:device:MediaRenderer:1\r\n'
        '\r\n'
    )

    loc = None
    for attempt in range(retries):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(timeout)
            s.sendto(msg.encode("utf-8"), ("239.255.255.250", 1900))

            while True:
                data, _ = s.recvfrom(8192)
                txt = data.decode(errors="ignore")
                if "AwoX" in txt or "MediaRenderer" in txt:
                    m = re.search(r"LOCATION:\s*(http://[^\r\n]+)", txt, re.I)
                    if m:
                        loc = m.group(1).strip()
                        break
            s.close()
            if loc:
                return loc
        except socket.timeout:
            continue
        except Exception as e:
            print(f"[SSDP] Error on attempt {attempt+1}: {e}", file=sys.stderr)
            continue

    return loc


if __name__ == "__main__":
    location = discover()
    if location:
        print(location)
    else:
        print("[SSDP] Discovery failed - no AOC MediaRenderer found", file=sys.stderr)
        sys.exit(1)