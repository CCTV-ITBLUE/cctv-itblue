"""Signed agent packages the central offers to its probes.

A package is three files made by scripts/agent_package.py, run as root at deployment:
agent-<version>.tar, agent-<version>.json (the manifest) and agent-<version>.sig (the
manifest's Ed25519 signature). The key stays root-only; this code only reads what was signed.
"""

import base64
import json
import re
from pathlib import Path

VERSION = re.compile(r"\d{1,3}\.\d{1,3}\.\d{1,3}")
# The first agent with the update service.
FIRST_UPDATABLE = (1, 5, 0)


def version_key(version):
    return tuple(int(part) for part in version.split("."))


def valid_version(version):
    return isinstance(version, str) and bool(VERSION.fullmatch(version))


def package(directory, version):
    """The files of one signed version, or None when anything is missing."""
    if not valid_version(version):
        return None
    folder = Path(directory)
    files = {kind: folder / f"agent-{version}.{kind}" for kind in ("tar", "json", "sig")}
    if not all(path.is_file() for path in files.values()):
        return None
    manifest_bytes = files["json"].read_bytes()
    signature = files["sig"].read_bytes()
    try:
        manifest = json.loads(manifest_bytes)
    except ValueError:
        return None
    if not isinstance(manifest, dict) or manifest.get("version") != version or len(signature) != 64:
        return None
    return {
        "version": version,
        "tar": files["tar"],
        "manifest": base64.b64encode(manifest_bytes).decode("ascii"),
        "signature": base64.b64encode(signature).decode("ascii"),
        "size": manifest.get("size"),
    }


def latest(directory):
    folder = Path(directory)
    if not folder.is_dir():
        return None
    versions = []
    for path in folder.glob("agent-*.json"):
        version = path.name[len("agent-") : -len(".json")]
        if valid_version(version):
            versions.append(version)
    for version in sorted(versions, key=version_key, reverse=True):
        found = package(folder, version)
        if found:
            return found
    return None


def updatable(software_version):
    return valid_version(software_version) and version_key(software_version) >= FIRST_UPDATABLE
