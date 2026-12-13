"""Panel files with one fingerprint per build.

A release can never mix old styles with new scripts: the page, the stylesheet and the
modules are all addressed as ``...?v=<build>``. Versioned addresses never change content,
so browsers may keep them for a year. The page itself and unversioned addresses must be
revalidated on every visit.
"""

import hashlib
import json
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, Response

# Later layers win over earlier ones, whatever the selector specificity. ``legacy`` holds the
# style rules from before the design system; new code goes into the later layers.
LAYERS = ("legacy", "tokens", "base", "layout", "components", "pages")
IMMUTABLE = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache"
TRIAL = (
    '<div class="trial" role="note"><strong>WERSJA TESTOWA</strong> '
    "To nie jest system obsługujący klientów.</div>"
)


class PanelAssets:
    def __init__(self, static: Path, module_directories=(), trial=False):
        self.static = static
        self.trial = trial
        digest = hashlib.sha256()
        for root in (static, *module_directories):
            for path in sorted(p for p in root.rglob("*") if p.is_file()):
                if "__pycache__" in path.parts:
                    continue
                digest.update(f"{root.name}/{path.relative_to(root).as_posix()}".encode())
                digest.update(path.read_bytes())
        self.build = digest.hexdigest()[:12]
        self.stylesheet = self._bundle()
        page = (static / "index.html").read_text(encoding="utf-8")
        if trial:
            page = page.replace("<title>", "<title>[TEST] ").replace("<body>", "<body>" + TRIAL)
        self.page = page.replace("%BUILD%", self.build)

    def _bundle(self):
        parts = [f"@layer {', '.join(LAYERS)};"]
        for name in LAYERS:
            path = self.static / "css" / f"{name}.css"
            if path.is_file():
                parts.append(f"@layer {name} {{\n{path.read_text(encoding='utf-8')}\n}}")
        return "\n".join(parts) + "\n"

    def versioned(self, request):
        return request.query_params.get("v") == self.build

    def cache_control(self, request):
        return IMMUTABLE if self.versioned(request) else REVALIDATE

    def index(self):
        return HTMLResponse(self.page, headers={"Cache-Control": REVALIDATE})

    def manifest(self):
        """The development copy installs on a phone under a name of its own."""
        data = json.loads((self.static / "manifest.webmanifest").read_text(encoding="utf-8"))
        if self.trial:
            data |= {"name": "TEST " + data["name"], "short_name": "TEST " + data["short_name"]}
        return JSONResponse(data, media_type="application/manifest+json")

    def css(self, request):
        return Response(
            self.stylesheet,
            media_type="text/css",
            headers={"Cache-Control": self.cache_control(request), "ETag": f'"{self.build}"'},
        )

    def module_urls(self, modules):
        return [m | {"ui": f"{m['ui']}?v={self.build}"} if m.get("ui") else m for m in modules]

    def not_found(self):
        raise HTTPException(404)
