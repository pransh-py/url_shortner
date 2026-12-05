"""Owned TCP/HTTP fault server for real SDK timeout and retry observations."""

import json
import socket
import socketserver
import struct
import threading


class FaultServer:
    def __init__(self, mode="hang", *, responder=None):
        self.mode, self.responder = mode, responder
        self.connections = 0
        self.requests = []
        self.stop = threading.Event()
        owner = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                owner.connections += 1
                if owner.mode == "reset":
                    self.request.setsockopt(
                        socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                    )
                    return
                if owner.mode == "hang":
                    owner.stop.wait(30)
                    return
                self.request.settimeout(3)
                data = b""
                while b"\r\n\r\n" not in data:
                    part = self.request.recv(65536)
                    if not part:
                        return
                    data += part
                header, body = data.split(b"\r\n\r\n", 1)
                length = next(
                    int(line.split(b":", 1)[1])
                    for line in header.split(b"\r\n")
                    if line.lower().startswith(b"content-length:")
                )
                while len(body) < length:
                    body += self.request.recv(65536)
                payload = json.loads(body[:length])
                owner.requests.append(payload)
                status, result = (
                    owner.responder(payload)
                    if owner.responder
                    else (503, {"__type": "ServiceUnavailable", "message": "lab fault"})
                )
                encoded = json.dumps(result).encode()
                self.request.sendall(
                    (
                        f"HTTP/1.1 {status} Lab\r\nContent-Type: application/x-amz-json-1.0\r\n"
                        f"Content-Length: {len(encoded)}\r\nConnection: close\r\n\r\n"
                    ).encode()
                    + encoded
                )

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self.server = Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.endpoint = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
