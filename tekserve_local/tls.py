"""Self-signed HTTPS: create, reuse and renew a local certificate.

Generating a certificate needs the `cryptography` package, imported lazily so the plain-HTTP
build of the app never pays for it. Using an existing certificate needs only the standard library.
"""

from __future__ import annotations

import datetime
import hashlib
import ipaddress
import os
import socket
import ssl
import tempfile
from typing import Iterable, NamedTuple, Optional

VALID_DAYS = 365          # under the 398-day limit Apple platforms apply to server certificates
RENEW_BEFORE_DAYS = 30
CERT_NAME = "cert.pem"
KEY_NAME = "key.pem"


class TlsError(RuntimeError):
    """HTTPS could not be set up. The message is safe to show to the user."""


class Certificate(NamedTuple):
    cert_path: str
    key_path: str
    fingerprint: str  # SHA-256 of the DER certificate, as AA:BB:CC:...


def fingerprint(cert_path: str) -> str:
    """SHA-256 fingerprint a person can compare against what their browser shows."""
    with open(cert_path, "r", encoding="ascii") as fh:
        der = ssl.PEM_cert_to_DER_cert(fh.read())
    digest = hashlib.sha256(der).hexdigest().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def _crypto():
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    except ImportError as exc:
        raise TlsError("HTTPS needs the 'cryptography' package (pip install cryptography)") from exc
    return x509, hashes, serialization, ec, ExtendedKeyUsageOID, NameOID


def _wanted(ips: Iterable[str]) -> tuple[set, set]:
    addresses = {ipaddress.ip_address("127.0.0.1")}
    for ip in ips:
        try:
            addresses.add(ipaddress.ip_address(ip))
        except ValueError:
            pass  # a hostname or garbage: not an address we can put in the certificate
    names = {"localhost"}
    host = socket.gethostname().strip()
    if host:
        names.update({host, f"{host}.local"})
    return addresses, names


def _still_good(cert_path: str, key_path: str, addresses: set, now: datetime.datetime) -> bool:
    """Reuse only a readable, matching, unexpired certificate that covers every address we serve on."""
    x509, _, serialization, _, _, _ = _crypto()
    try:
        with open(cert_path, "rb") as fh:
            cert = x509.load_pem_x509_certificate(fh.read())
        with open(key_path, "rb") as fh:
            key = serialization.load_pem_private_key(fh.read(), password=None)
        if cert.not_valid_before_utc > now:
            return False
        if cert.not_valid_after_utc - now < datetime.timedelta(days=RENEW_BEFORE_DAYS):
            return False
        public = serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        if key.public_key().public_bytes(*public) != cert.public_key().public_bytes(*public):
            return False
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        return addresses <= set(san.get_values_for_type(x509.IPAddress))
    except (OSError, ValueError, x509.ExtensionNotFound):
        return False


def _write_private(path: str, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            os.chmod(tmp, 0o600)  # mkstemp already uses 0600; explicit for clarity and odd umasks
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_or_create(directory: str, ips: Iterable[str], now: Optional[datetime.datetime] = None) -> Certificate:
    """Return a usable certificate for `directory`, generating or renewing it when needed."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    addresses, names = _wanted(ips)
    cert_path, key_path = os.path.join(directory, CERT_NAME), os.path.join(directory, KEY_NAME)

    if os.path.exists(cert_path) and os.path.exists(key_path) and _still_good(cert_path, key_path, addresses, now):
        return Certificate(cert_path, key_path, fingerprint(cert_path))

    x509, hashes, serialization, ec, eku, oid = _crypto()
    try:
        os.makedirs(directory, exist_ok=True)
        key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(oid.COMMON_NAME, "TekServe Local")])
        san = [x509.DNSName(n) for n in sorted(names)] + [x509.IPAddress(a) for a in sorted(addresses, key=str)]
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))  # tolerate devices with a slightly slow clock
            .not_valid_after(now + datetime.timedelta(days=VALID_DAYS))
            .add_extension(x509.SubjectAlternativeName(san), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([eku.SERVER_AUTH]), critical=False)
            .sign(key, hashes.SHA256())
        )
        key_pem = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        _write_private(key_path, key_pem)  # key first: a crash between the two files is detected as a mismatch
        _write_private(cert_path, cert.public_bytes(serialization.Encoding.PEM))
    except OSError as exc:
        raise TlsError(f"Could not save the HTTPS certificate ({exc.strerror or exc})") from exc
    return Certificate(cert_path, key_path, fingerprint(cert_path))


def server_context(cert_path: str, key_path: str) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        ctx.load_cert_chain(cert_path, key_path)
    except (ssl.SSLError, OSError) as exc:
        raise TlsError(f"Could not load the HTTPS certificate ({exc})") from exc
    return ctx
