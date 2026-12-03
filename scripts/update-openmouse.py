#!/usr/bin/python3 -I
"""Vendor one pinned release of @openmouse/protocol into vendor/.

Maintainer tool, never run by the plugin. Usage:

    /usr/bin/python3 -I scripts/update-openmouse.py 0.66.0

Fetches the npm metadata for exactly that version, downloads its tarball
(size-capped), checks it against the registry's sha512 integrity, and
replaces vendor/openmouse-protocol/ with the package's built JavaScript
(dist/**/*.js, no source maps or type files), its package.json (the
package imports itself by name, which needs its exports map) and its LICENSE. UPSTREAM
records the version, the tarball's integrity and the upstream commit, so a
reviewer can rebuild the same tree. Review the diff, run the tests, commit.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.request

PACKAGE = "@openmouse/protocol"
REGISTRY = "https://registry.npmjs.org/"
MAX_METADATA = 1 << 20
MAX_TARBALL = 32 << 20
MAX_FILES = 2000
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEST = os.path.join(ROOT, "vendor", "node_modules", "@openmouse", "protocol")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_MEMBER_RE = re.compile(r"^package/dist/[A-Za-z0-9._/-]+\.js$")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _fetch(url: str, limit: int) -> bytes:
    if not url.startswith(REGISTRY):
        raise SystemExit(f"refusing {url}: not the npm registry")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    with opener.open(url, timeout=30) as resp:
        data = resp.read(limit + 1)
    if len(data) > limit:
        raise SystemExit(f"{url} is larger than {limit} bytes")
    return data


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not _VERSION_RE.match(argv[1]):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    version = argv[1]
    meta = json.loads(_fetch(f"{REGISTRY}{PACKAGE.replace('/', '%2f')}/{version}", MAX_METADATA))
    if meta.get("version") != version or meta.get("license") != "AGPL-3.0-or-later":
        raise SystemExit(f"unexpected metadata: version {meta.get('version')}, license {meta.get('license')}")
    integrity = meta["dist"]["integrity"]
    algo, _, digest = integrity.partition("-")
    if algo != "sha512":
        raise SystemExit(f"unexpected integrity {integrity}")
    tarball = _fetch(meta["dist"]["tarball"], MAX_TARBALL)
    if base64.b64encode(hashlib.sha512(tarball).digest()).decode() != digest:
        raise SystemExit("tarball does not match the registry's integrity hash")

    os.makedirs(os.path.dirname(DEST), exist_ok=True)
    staging = tempfile.mkdtemp(prefix=".openmouse-", dir=os.path.dirname(DEST))
    try:
        count = 0
        with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as tar:
            for member in tar:
                name = member.name
                if name in ("package/LICENSE", "package/package.json"):
                    target = name[len("package/"):]
                elif _MEMBER_RE.match(name) and ".." not in name.split("/"):
                    target = name[len("package/"):]
                else:
                    continue
                if not member.isfile():
                    raise SystemExit(f"{name} is not a regular file")
                count += 1
                if count > MAX_FILES:
                    raise SystemExit("too many files")
                path = os.path.join(staging, target)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with tar.extractfile(member) as src, open(path, "xb") as dst:
                    shutil.copyfileobj(src, dst)
        if not os.path.exists(os.path.join(staging, "LICENSE")):
            raise SystemExit("the package has no LICENSE")
        with open(os.path.join(staging, "UPSTREAM"), "x", encoding="utf-8") as fh:
            fh.write(
                f"package: {PACKAGE}\n"
                f"version: {version}\n"
                f"license: AGPL-3.0-or-later\n"
                f"tarball: {meta['dist']['tarball']}\n"
                f"integrity: {integrity}\n"
                f"commit: {meta.get('gitHead', 'unknown')} "
                f"(https://github.com/OpenMouse-Project/mouse-protocol)\n"
                f"contents: dist/**/*.js, package.json and LICENSE, unmodified\n"
            )
        if not os.path.exists(os.path.join(staging, "package.json")):
            raise SystemExit("the package has no package.json")
        if os.path.exists(DEST):
            shutil.rmtree(DEST)
        os.rename(staging, DEST)
        staging = None
        print(f"vendored {PACKAGE} {version}: {count - 1} files")
        return 0
    finally:
        if staging:
            shutil.rmtree(staging, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
