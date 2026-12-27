"""Build or verify a G01 deployment directory offline. Print the manifest SHA-256."""

import argparse
import hashlib
import json
import tempfile
from pathlib import Path

if __package__:
    from .install_service import FILES, verified_payloads
else:
    from install_service import FILES, verified_payloads


def build_release(destination, source=Path(__file__).resolve().parents[1]):
    """Only copy the declared runtime files. Never reuse a possibly dirty directory."""
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"choose a new release directory: {destination}")
    source = source.resolve(strict=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as work:
        staging = Path(work) / "release"
        manifest = {}
        for name in sorted(FILES):
            path = source / name
            if path.resolve(strict=True) != path or not path.is_file():
                raise ValueError("expected a regular source file: " + name)
            # All release files are text, including Linux shell scripts and units.
            data = path.read_bytes().replace(b"\r\n", b"\n")
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            manifest[name] = hashlib.sha256(data).hexdigest()

        raw = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
        (staging / "manifest.json").write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        verified_payloads(staging, digest)
        staging.rename(destination)
    return digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory", type=Path, help="New output directory or existing directory to verify"
    )
    parser.add_argument(
        "--verify", metavar="SHA256", help="Verify against a previously trusted checksum"
    )
    args = parser.parse_args()
    if args.verify is None:
        print(build_release(args.directory))
    else:
        verified_payloads(args.directory, args.verify)
        print(args.verify)


if __name__ == "__main__":
    main()
