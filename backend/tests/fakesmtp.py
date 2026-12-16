"""A small SMTP server for tests: EHLO, STARTTLS, AUTH PLAIN, one message per connection or more."""
import base64
import contextlib
import datetime as dt
import ipaddress
import socketserver
import ssl
import threading

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def self_signed(path) -> tuple[ssl.SSLContext, str]:
    """(server context, certificate PEM) for 127.0.0.1."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fake smtp")])
    now = dt.datetime.now(dt.UTC)
    pub = key.public_key()
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(pub)
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(pub), critical=False)
            .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                           critical=False).sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    f = path / "smtp.pem"
    f.write_text(pem + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()).decode())
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(f)
    return ctx, pem


class FakeSmtp(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, ctx=None, implicit=False, login=None, refuse=False):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.ctx, self.implicit, self.login, self.refuse = ctx, implicit, login, refuse
        self.mails: list[dict] = []
        self.port = self.server_address[1]

    def handle_error(self, request, client_address):  # a client that hangs up is part of the tests
        pass


@contextlib.contextmanager
def serve(**kw):
    srv = FakeSmtp(**kw)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        srv, conn, tls = self.server, self.request, False
        if srv.implicit:
            conn, tls = srv.ctx.wrap_socket(conn, server_side=True), True
        f = conn.makefile("rb")

        def say(line):
            conn.sendall(line.encode() + b"\r\n")

        say("220 fake")
        rcpt, user = [], None
        while raw := f.readline():
            line = raw.decode().strip()
            cmd = line.split(" ")[0].upper()
            if cmd == "EHLO":
                ext = ["fake"] + (["STARTTLS"] if srv.ctx and not tls else []) + (["AUTH PLAIN"] if srv.login else [])
                for i, e in enumerate(ext):
                    say(f"250{' ' if i == len(ext) - 1 else '-'}{e}")
            elif cmd == "STARTTLS":
                say("220 go")
                conn, tls = srv.ctx.wrap_socket(conn, server_side=True), True
                f = conn.makefile("rb")
            elif cmd == "AUTH":
                _, u, p = base64.b64decode(line.split(" ")[2]).decode().split("\0")
                if (u, p) == srv.login:
                    user = u
                    say("235 ok")
                else:
                    say(f"535 wrong password {p}")  # a server that quotes the password
            elif cmd == "RCPT":
                rcpt.append(line.split(":", 1)[1])
                say("550 no such user" if srv.refuse else "250 ok")
            elif cmd == "DATA":
                say("354 go")
                data = b""
                while (row := f.readline()) != b".\r\n":
                    data += row
                srv.mails.append({"data": data.decode(), "rcpt": rcpt, "user": user, "tls": tls})
                rcpt = []
                say("250 ok")
            elif cmd == "QUIT":
                say("221 bye")
                return
            else:
                say("250 ok")
