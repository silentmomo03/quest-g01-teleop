"""Generate the receiver's private TLS key, IPv4 certificate and Quest pairing token."""

import argparse
import os
import re
import secrets
import ssl
import subprocess
import tempfile
from ipaddress import IPv4Address
from pathlib import Path


def ipv4(host):
    address = IPv4Address(host)
    if address.is_unspecified or address.is_multicast or address.is_loopback:
        raise ValueError("use a reachable IPv4 address")
    return str(address)


def validate_pairing(pair, host):
    host = ipv4(host)
    for name in ("receiver.crt", "tls.key", "pair.txt"):
        path = pair / name
        if not path.is_file() or path.is_symlink():
            raise ValueError("missing or linked pairing file: " + name)
        if os.name == "posix" and name != "receiver.crt" and path.stat().st_mode & 0o077:
            raise ValueError("restrict pairing secret permissions to 0600: " + name)
    if not re.fullmatch(r"[A-Za-z0-9_-]{24,80}", (pair / "pair.txt").read_text().strip()):
        raise ValueError("invalid pairing token")
    cert = str(pair / "receiver.crt")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, str(pair / "tls.key"), password="")
    subprocess.run(
        ["openssl", "verify", "-CAfile", cert, "-verify_ip", host, cert],
        check=True,
        stdout=subprocess.DEVNULL,
    )


def create_pairing(pair, host):
    host = ipv4(host)
    if pair.exists() or pair.is_symlink():
        raise FileExistsError(f"refusing to replace an existing pairing: {pair}")
    pair.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=pair.parent) as work:
        private = Path(work) / "pairing"
        private.mkdir(mode=0o700)
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:3072",
                "-nodes",
                "-sha256",
                "-days",
                "365",
                "-subj",
                "/CN=Quest G01",
                "-config",
                os.devnull,
                "-addext",
                f"subjectAltName=IP:{host}",
                "-addext",
                "basicConstraints=critical,CA:FALSE",
                "-addext",
                "extendedKeyUsage=serverAuth",
                "-keyout",
                str(private / "tls.key"),
                "-out",
                str(private / "receiver.crt"),
            ],
            check=True,
        )
        (private / "pair.txt").write_text(secrets.token_urlsafe(32) + "\n", encoding="ascii")
        for name in ("receiver.crt", "tls.key", "pair.txt"):
            (private / name).chmod(0o600)
        validate_pairing(private, host)
        private.rename(pair)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host", type=ipv4, required=True, help="G01 IPv4 address reachable from Quest"
    )
    parser.add_argument(
        "--pair-dir", type=Path, required=True, help="New private directory on the receiver"
    )
    args = parser.parse_args()
    create_pairing(args.pair_dir, args.host)
    print(
        "Pairing created. Only transfer receiver.crt and pair.txt to the private APK build directory."
    )
    print(
        "Keep tls.key on the receiver. Renew the pairing and rebuild the APK before expiry (365 days)."
    )
