"""Download the links in fetch/request.txt (one per line, # = comment) into fetch/out/.

Each link becomes fetch/out/<12-char sha1 of the link>.jpg, at most 2400 px on the long side
(enough to judge a crop; the real post still downloads the original), plus a line in
fetch/out/index.txt: "<name> <width>x<height of the ORIGINAL> <link>" or "<name> ERROR <why> <link>".
Links with /w/api.php (Commons API) are saved as .txt instead. Links already fetched are skipped. Runs on GitHub Actions (Claude's workspace gets 429)."""
import hashlib
import io
import time
from pathlib import Path

from PIL import Image

from . import media
from .media import MediaError

ROOT = Path(__file__).resolve().parent.parent
REQ = ROOT / "fetch" / "request.txt"
OUT = ROOT / "fetch" / "out"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    index = OUT / "index.txt"
    lines = index.read_text().splitlines() if index.exists() else []
    done = {ln.split()[-1] for ln in lines if len(ln.split()) >= 3 and ln.split()[1] != "ERROR"}
    urls = [u.strip() for u in (REQ.read_text().splitlines() if REQ.exists() else [])]
    urls = [u for u in urls if u and not u.startswith("#")]
    new = []
    for url in urls:
        if url in done:
            continue
        is_api = "/w/api.php" in url  # Commons API lookups (licence, file URL) are saved as text
        name = hashlib.sha1(url.encode()).hexdigest()[:12] + (".txt" if is_api else ".jpg")
        try:
            data = media._fetch(url)
            if is_api:
                (OUT / name).write_bytes(data)
                new.append(f"{name} TEXT {url}")
                print("ok", name, "text")
                time.sleep(2)
                continue
            img = Image.open(io.BytesIO(data))
            w, h = img.size
            img = img.convert("RGB")
            img.thumbnail((2400, 2400))
            img.save(OUT / name, "JPEG", quality=88)
            new.append(f"{name} {w}x{h} {url}")
            print("ok", name, w, h)
        except (MediaError, OSError) as err:
            new.append(f"{name} ERROR {str(err).replace(' ', '_')[:80]} {url}")
            print("fail", url, err)
        time.sleep(2)
    redone = {n.split()[-1] for n in new}
    kept = [ln for ln in lines if ln.split() and ln.split()[-1] not in redone]
    rows = kept + new
    index.write_text("\n".join(rows) + ("\n" if rows else ""))


if __name__ == "__main__":
    main()
