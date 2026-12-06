"""Verify and privately unpack the optional Windows LAN TLS dependency kit.

No runtime pip, package discovery, executable installer or .pth execution is
used. The release builder downloads these exact official PyPI wheels; the
installed embedded/ordinary runtime imports the selected files from app/vendor.
Official metadata checked 10 October 2026:
https://pypi.org/pypi/cryptography/50.0.2/json
https://pypi.org/pypi/cffi/2.0.0/json
https://pypi.org/pypi/pycparser/2.23/json
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import stat
import zipfile

WHEEL_LOCKS = {
    "cryptography-50.0.2-cp311-abi3-win_amd64.whl": "7afa5a6602a9f29af1f3a2965f831bae7c9d5d597b7cbb716d41ab3b7d89879c",
    "cffi-2.0.0-cp311-cp311-win_amd64.whl": "66f011380d0e49ed280c789fbd08ff0d40968ee7b665575489afa95c98196ab5",
    "cffi-2.0.0-cp313-cp313-win_amd64.whl": "19f705ada2530c1167abacb171925dd886168931e0a7b78f5bffcae5c6b5be75",
    "pycparser-2.23-py3-none-any.whl": "e5c6e8d3fbad53479cab09ac03729e0a9faf2bee3db8208a550daf5af81a5934",
}


def bundle_entries(bundle_dir, *, python_version=(3, 13), architecture="amd64"):
    """Select three supported wheels, verifying manifest and real wheel bytes."""
    bundle_dir = Path(bundle_dir)
    if architecture != "amd64":
        return []  # Native ARM64 remains supported for stdlib-only VPN mode.
    version = tuple(python_version[:2])
    if version not in ((3, 11), (3, 13)):
        raise ValueError("Windows offline TLS kit supports CPython 3.11 and 3.13")
    manifest = bundle_dir / "manifest.json"
    if not manifest.exists():
        return []
    value = json.loads(manifest.read_text(encoding="utf-8"))
    if value.get("schema") != 1 or not isinstance(value.get("wheels"), list):
        raise ValueError("Invalid offline TLS wheel manifest")
    supplied = {}
    for entry in value["wheels"]:
        filename, checksum = entry.get("filename"), entry.get("sha256")
        if filename not in WHEEL_LOCKS or checksum != WHEEL_LOCKS[filename] or filename in supplied:
            raise ValueError("Wheel manifest contains an unknown, modified or duplicate dependency")
        supplied[filename] = checksum
    selected = ["cryptography-50.0.2-cp311-abi3-win_amd64.whl",
                f"cffi-2.0.0-cp{version[0]}{version[1]}-cp{version[0]}{version[1]}-win_amd64.whl",
                "pycparser-2.23-py3-none-any.whl"]
    result = []
    for filename in selected:
        path = bundle_dir / filename
        if filename not in supplied or not path.is_file() or path.is_symlink():
            raise ValueError("Public bundle is missing a pinned Windows dependency")
        checksum = hashlib.sha256(path.read_bytes()).hexdigest()
        if checksum != supplied[filename]:
            raise ValueError("Bundled Windows dependency failed its SHA-256 check")
        result.append({"filename": filename, "sha256": checksum, "path": path})
    return result


def extract_vendor(entries, target_dir):
    """Extract only locked wheel contents into a confined private directory."""
    from peer_platform import SecureRoot, make_private_directory, validate_relative
    secure = SecureRoot(make_private_directory(target_dir))
    written, total = set(), 0
    for entry in entries:
        filename, checksum, source = entry["filename"], entry["sha256"], Path(entry["path"])
        if filename not in WHEEL_LOCKS or checksum != WHEEL_LOCKS[filename]:
            raise ValueError("Cannot extract an unlocked dependency")
        raw = source.read_bytes()
        if hashlib.sha256(raw).hexdigest() != checksum:
            raise ValueError("Dependency changed between verification and extraction")
        import io
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            for item in archive.infolist():
                relative = item.filename.rstrip("/")
                if not relative:
                    continue
                validate_relative(relative)
                if stat.S_ISLNK(item.external_attr >> 16) or ".data/" in relative:
                    raise ValueError("Wheel contains an unsupported install layout or symlink")
                if item.is_dir():
                    continue
                if relative in written or item.file_size > 64 * 1024 * 1024:
                    raise ValueError("Wheel files overlap or exceed the private extraction limit")
                total += item.file_size
                if total > 256 * 1024 * 1024:
                    raise ValueError("Wheel bundle exceeds the extraction limit")
                secure.atomic_write(relative, archive.read(item), expected_stat=False)
                written.add(relative)
    return {"available": bool(entries), "packages": [entry["filename"] for entry in entries], "bytes": total}
