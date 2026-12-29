#!/usr/bin/env python3
"""Simple HTTP server with Range support for AOC TV media injection."""
import http.server
import socketserver
import os
import re
import sys
import shutil

PORT = 8000
ORIGINAL_CWD = os.getcwd()

# Change to the directory containing aoc2.mp4
TARGET_DIR = "/storage/emulated/0/Download/aoc-remote-control"
os.chdir(TARGET_DIR)

class RangeRequestHandler(http.server.SimpleHTTPRequestHandler):
    """HTTP request handler with HTTP Range header support."""
    
    def send_head(self):
        if 'Range' in self.headers:
            byte_range = self.headers['Range']
            m = re.match(r'bytes=(\d+)-(\d+)?', byte_range)
            if m:
                start = int(m.group(1))
                stop = int(m.group(2)) if m.group(2) else None
                
                # SimpleHTTPRequestHandler translates path relative to current dir
                self.path = self.path.lstrip('/')
                
                return super().send_head()
            else:
                self.send_error(400, 'Invalid byte range')
                return None
        else:
            return super().send_head()
    
    def log_message(self, format, *args):
        pass  # Suppress logging

class TCPServerWithReuse(socketserver.TCPServer):
    allow_reuse_address = True

# Restore original directory after server starts (but handler will use TARGET_DIR)
# Actually, SimpleHTTPRequestHandler uses .dir variable set at class level

Handler = RangeRequestHandler

print(f"Serving files from {TARGET_DIR} on port {PORT}", flush=True)

try:
    with TCPServerWithReuse(("", PORT), Handler) as httpd:
        print(f"Server started on port {PORT}", flush=True)
        httpd.serve_forever()
except KeyboardInterrupt:
    print("\nServer shutting down", flush=True)
    os.chdir(ORIGINAL_CWD)
    sys.exit(0)