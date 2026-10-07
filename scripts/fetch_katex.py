"""Restore the pinned KaTeX browser assets; no Node.js installation required."""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
from pathlib import Path, PurePosixPath
import tarfile
import urllib.request

VERSION = "0.19.0"
URL = f"https://registry.npmjs.org/katex/-/katex-{VERSION}.tgz"
INTEGRITY = "v6Tznz3zJ7u3niRCoDTsumM2+HA2XXcCu+WAacCeHD2z3p9A9Ks987o5FzfTGBN0e8A0vjEgIDvLbICrXpdw/Q=="
DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "src/litterature_assistant/static/vendor/katex"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    output = parser.parse_args().output
    with urllib.request.urlopen(URL, timeout=60) as response:
        payload = response.read()
    actual = base64.b64encode(hashlib.sha512(payload).digest()).decode()
    if actual != INTEGRITY:
        raise SystemExit("KaTeX archive integrity mismatch; no assets were written.")
    assets = {}
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        for member in archive.getmembers():
            if not member.isfile():
                continue
            path = PurePosixPath(member.name)
            if path == PurePosixPath("package/LICENSE"):
                relative = Path("LICENSE")
            elif path.parts[:2] == ("package", "dist"):
                relative = Path(*path.parts[2:])
                is_font = (len(relative.parts) == 2 and relative.parts[0] == "fonts"
                           and relative.name.startswith("KaTeX_")
                           and relative.suffix in {".woff2", ".woff", ".ttf"})
                if relative.as_posix() not in {"katex.min.js", "katex.min.css"} and not is_font:
                    continue
            else:
                continue
            if relative.is_absolute() or ".." in relative.parts:
                raise SystemExit("Unsafe KaTeX archive path.")
            assets[relative] = archive.extractfile(member).read()
    required = {Path(name) for name in ["LICENSE", "katex.min.js", "katex.min.css", "fonts/KaTeX_Main-Regular.woff2"]}
    if not required <= assets.keys():
        raise SystemExit("KaTeX archive is missing required assets; no assets were written.")
    for relative, content in assets.items():
        destination = output / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
    (output / "VERSION.txt").write_text(
        f"KaTeX {VERSION}\nSource: {URL}\nIntegrity: sha512-{INTEGRITY}\nLicense: MIT (see LICENSE)\n"
    )
    print(f"Installed KaTeX {VERSION}: {len(assets)} assets in {output}")


if __name__ == "__main__":
    main()
