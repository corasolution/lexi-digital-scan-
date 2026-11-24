"""A per-station certificate authority for the phone's live-camera link (HTTPS on the LAN).

Browsers only allow ``getUserMedia`` (live camera) on HTTPS. A LAN IP cannot get a public
certificate, so each scan station makes its OWN small CA once and signs a short-lived server
certificate for its current LAN address(es). The phone installs the CA once (a QR on the Scan
screen opens the download) and from then on the live page opens without warnings.

Safety: the CA is **name-constrained** to private IPv4 ranges (10/8, 172.16/12, 192.168/16,
169.254/16, 127/8) and to ``.local``/``.lan`` names, so even if its key leaked it could not
vouch for any public website. Its key never leaves the station (0600, under the user's config
directory, next to storage-secrets.json). The server certificate lasts 397 days (Apple's limit)
and is re-issued whenever the station's IP changes.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import os
import socket
from pathlib import Path

from .storage_backends import secrets_path

PRIVATE_NETS = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "127.0.0.0/8"]


def ca_dir() -> Path:
    d = secrets_path().parent / "phone-ca"
    d.mkdir(parents=True, exist_ok=True)
    return d


def available() -> bool:
    try:
        import cryptography  # noqa: F401
        return True
    except ImportError:
        return False


def _write_key(path: Path, key) -> None:
    from cryptography.hazmat.primitives import serialization

    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def ensure_ca() -> dict:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    d = ca_dir()
    kp, cp = d / "ca-key.pem", d / "ca.pem"
    if not (kp.exists() and cp.exists()):
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Lexi Core"),
                          x509.NameAttribute(NameOID.COMMON_NAME, f"Lexi Digital Scan station CA ({socket.gethostname()[:30]})")])
        now = dt.datetime.now(dt.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
                .not_valid_after(now + dt.timedelta(days=3650))
                .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                             content_commitment=False, key_encipherment=False, data_encipherment=False,
                                             key_agreement=False, encipher_only=False, decipher_only=False), critical=True)
                .add_extension(x509.NameConstraints(
                    permitted_subtrees=[x509.IPAddress(ipaddress.ip_network(n)) for n in PRIVATE_NETS]
                    + [x509.DNSName("local"), x509.DNSName("lan")], excluded_subtrees=None), critical=True)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                .sign(key, hashes.SHA256()))
        _write_key(kp, key)
        cp.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    cert = x509.load_pem_x509_certificate(cp.read_bytes())
    der = cert.public_bytes(serialization.Encoding.DER)
    return {"pem_path": str(cp), "key_path": str(kp), "der": der,
            "sha256": ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest()),
            "subject": cert.subject.rfc4514_string(), "not_after": cert.not_valid_after_utc.isoformat()}


def server_cert(ips: list[str], dns: list[str] | tuple = (), stem: str = "server",
                label: str = "Lexi Digital Scan phone link") -> tuple[str, str]:
    """(cert_chain_path, key_path) for these LAN IPs (and *.local / *.lan names), re-issued when they
    change or near expiry. stem keeps the phone link's and the Lexi Hub's certificates apart."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    ca = ensure_ca()
    d = ca_dir()
    cp, kp, tag = d / f"{stem}.pem", d / f"{stem}-key.pem", d / f"{stem}.ips"
    bad = [n for n in dns if not (n.endswith(".local") or n.endswith(".lan"))]
    if bad:
        raise ValueError(f"the station CA only signs private IPs and *.local / *.lan names, not {', '.join(bad)} — "
                         "use the organisation's own certificate for other names")
    want = ",".join(sorted(set(ips)) + sorted(set(dns)))
    if cp.exists() and kp.exists() and tag.exists() and tag.read_text() == want + ";v2":
        c = x509.load_pem_x509_certificate(cp.read_bytes())
        if c.not_valid_after_utc - dt.datetime.now(dt.timezone.utc) > dt.timedelta(days=30):
            return str(cp), str(kp)
    ca_key = serialization.load_pem_private_key(Path(ca["key_path"]).read_bytes(), None)
    ca_cert = x509.load_pem_x509_certificate(Path(ca["pem_path"]).read_bytes())
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.timezone.utc)
    sans = [x509.IPAddress(ipaddress.ip_address(i)) for i in sorted(set(ips))] + [x509.DNSName(n) for n in sorted(set(dns))]
    cert = (x509.CertificateBuilder()
            # not a host-name-like CN: OpenSSL would check it against the CA's DNS name constraints
            .subject_name(x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Lexi Core"),
                                     x509.NameAttribute(NameOID.COMMON_NAME, label)]))
            .issuer_name(ca_cert.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(hours=1)).not_valid_after(now + dt.timedelta(days=397))
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=False, crl_sign=False,
                                         content_commitment=False, key_encipherment=False, data_encipherment=False,
                                         key_agreement=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    _write_key(kp, key)
    cp.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + ca_cert.public_bytes(serialization.Encoding.PEM))
    tag.write_text(want + ";v2")
    return str(cp), str(kp)


def private(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(a in ipaddress.ip_network(n) for n in PRIVATE_NETS)
