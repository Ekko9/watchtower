"""Disposable loopback SMTP receiver, using a private test trust store."""
import base64
import contextlib
import email
import email.policy
import os
from pathlib import Path
import socketserver
import ssl
import subprocess
import threading


@contextlib.contextmanager
def mail_fixture(openssl, location):
    if not openssl:
        yield [], [], None
        return
    cert = Path(location) / "fixture.pem"
    key = Path(location) / "fixture.key"

    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(key), "-out", str(cert)], check=True, stderr=subprocess.PIPE)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    received = []

    class Mailbox(socketserver.BaseRequestHandler):
        def handle(self):
            sock = self.request
            sock.settimeout(12)
            if self.server.implicit:
                sock = tls.wrap_socket(sock, server_side=True)
            buf = sock.makefile("rb")
            sock.sendall(b"220 localhost SMTP test\r\n")
            authenticated = False
            try:
                while line := buf.readline():
                    cmd = line.split()[0].upper()
                    if cmd == b"EHLO":
                        reply = b"250-localhost\r\n250 AUTH LOGIN" if isinstance(sock, ssl.SSLSocket) else b"250-localhost\r\n250 STARTTLS"
                    elif cmd == b"STARTTLS":
                        sock.sendall(b"220 Start TLS\r\n")
                        buf.close()
                        sock = tls.wrap_socket(sock, server_side=True)
                        buf = sock.makefile("rb")
                        continue
                    elif cmd == b"AUTH" and isinstance(sock, ssl.SSLSocket):
                        sock.sendall(b"334 VXNlcm5hbWU6\r\n")
                        user = base64.b64decode(buf.readline())
                        sock.sendall(b"334 UGFzc3dvcmQ6\r\n")
                        password = base64.b64decode(buf.readline())
                        authenticated = (user, password) == (b"fixture", b"mail-fixture-only")
                        reply = b"235 OK" if authenticated else b"535 Invalid test login"
                    elif cmd == b"QUIT":
                        sock.sendall(b"221 Bye\r\n")
                        return
                    elif not authenticated:
                        reply = b"530 Authentication required"
                    elif cmd == b"DATA":
                        sock.sendall(b"354 Send message\r\n")
                        rows = []
                        while part := buf.readline():
                            if part == b".\r\n":
                                break
                            rows.append(part)
                        received.append(email.message_from_bytes(b"".join(rows), policy=email.policy.default))
                        reply = b"250 Accepted"
                    else:
                        reply = b"250 OK"
                    sock.sendall(reply + b"\r\n")
            finally:
                buf.close()
                sock.close()

    with contextlib.ExitStack() as stack:
        ports = []
        for implicit in (True, False):
            server = stack.enter_context(socketserver.ThreadingTCPServer(("127.0.0.1", 0), Mailbox))
            server.implicit = implicit
            server.daemon_threads = True
            threading.Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
            ports.append(server.server_address[1])
        yield ports, received, str(cert)
