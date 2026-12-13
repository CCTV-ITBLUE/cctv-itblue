"""Spakuj sondę, publiczną konfigurację i opcjonalne koła ARM64."""

import argparse
import hashlib
import tarfile
from pathlib import Path

from cryptography import x509

from agent import __version__

ROOT = Path(__file__).resolve().parents[1]


def build(runtime, output, wheels):
    ca = runtime / "pilot-ca.pem"
    config = runtime / "probe.ini"
    if b"PRIVATE KEY" in ca.read_bytes():
        raise ValueError("Pakiet może zawierać tylko publiczny certyfikat serwera.")
    x509.load_pem_x509_certificate(ca.read_bytes())
    output.mkdir(parents=True, exist_ok=True)
    name = f"itblue-sonda-{__version__}-arm64"
    archive = output / f"{name}.tar.gz"
    sources = {
        "requirements-probe.txt": ROOT / "requirements-probe.txt",
        "install-probe-v2.sh": ROOT / "deploy/install-probe-v2.sh",
        "cctv-probe-v2.service": ROOT / "deploy/cctv-probe-v2.service",
        "probe.ini": config,
        "pilot-ca.pem": ca,
        "INSTRUKCJA.md": ROOT / "docs/SONDA.md",
    }
    for path in sorted((ROOT / "agent").glob("*.py")):
        sources["agent/" + path.name] = path
    if wheels:
        wheel_sources = sorted(wheels.glob("*.whl"))
        if not wheel_sources:
            raise ValueError("Katalog pakietów offline nie zawiera żadnych kół.")
        sources.update({"wheels/" + path.name: path for path in wheel_sources})
    with tarfile.open(archive, "x:gz") as tar:
        for target, source in sources.items():
            tar.add(source, arcname=f"{name}/{target}", recursive=False)
    with archive.open("rb") as file:
        checksum = hashlib.file_digest(file, "sha256").hexdigest()
    (output / (archive.name + ".sha256")).write_text(
        f"{checksum}  {archive.name}\n", encoding="ascii", newline="\n"
    )
    return archive


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--wheels", type=Path)
    args = parser.parse_args(argv)
    print(build(args.runtime, args.output, args.wheels).resolve())


if __name__ == "__main__":
    main()
