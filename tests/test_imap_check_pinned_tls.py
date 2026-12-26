"""_PinnedIMAP4SSL against a real TLS socket.

The other tests patch the class out, which is how a version that never
started TLS went unnoticed: every IMAPS connection test timed out.
"""

import datetime
import socket
import ssl
import threading

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from mailfallback.services import imap_check

HOST = "imap.example.test"


@pytest.fixture
def tls_imap_server(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(cert_file, key_file)
    seen_sni = []
    server_ctx.sni_callback = lambda _sock, sni, _ctx: seen_sni.append(sni)

    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        try:
            raw, _ = listener.accept()
            with raw, server_ctx.wrap_socket(raw, server_side=True) as conn:
                conn.sendall(b"* OK ready\r\n")
                stream = conn.makefile("rb")
                for line in stream:
                    tag, command = line.split()[:2]
                    if command.upper() == b"CAPABILITY":
                        conn.sendall(b"* CAPABILITY IMAP4rev1 AUTH=LOGIN\r\n")
                    if command.upper() == b"LOGOUT":
                        conn.sendall(b"* BYE\r\n")
                    conn.sendall(tag + b" OK done\r\n")
        except OSError:
            pass  # the client refused the certificate, or never started TLS

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield listener.getsockname()[1], cert_file, seen_sni
    listener.close()
    thread.join(timeout=5)


def test_pinned_imaps_speaks_tls_with_the_hostname(tls_imap_server, monkeypatch):
    port, cert_file, seen_sni = tls_imap_server
    trusted = ssl.create_default_context(cafile=str(cert_file))
    monkeypatch.setattr(imap_check.ssl, "create_default_context", lambda: trusted)

    conn = imap_check._PinnedIMAP4SSL(HOST, port, "127.0.0.1", timeout=3)

    assert conn.welcome == b"* OK ready"
    assert seen_sni == [HOST]
    conn.logout()


def test_pinned_imaps_rejects_an_untrusted_certificate(tls_imap_server):
    port, _, _ = tls_imap_server
    with pytest.raises(ssl.SSLCertVerificationError):
        imap_check._PinnedIMAP4SSL(HOST, port, "127.0.0.1", timeout=3)
