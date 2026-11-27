"""Command line.

  python -m autopost                      one normal run (what GitHub Actions does)
  python -m autopost --check [files...]   check job files without sending anything (default: all of queue/)
  python -m autopost --render JOB.json [--image PICTURE] [--out OUT.jpg]
                                          draw the final picture of one job locally to look at it
"""
import re
import sys
from pathlib import Path

from . import config, util

URL_RE = re.compile(r"https?://|www\.|\b[\w-]+\.(com|net|org|th|io|co|gov|edu)\b", re.I)


def check(paths: list[str]) -> int:
    from .store import Job
    files = []
    for p in paths:
        p = Path(p)
        files += sorted(p.rglob("*.json")) if p.is_dir() else [p]
    if not paths:
        files = sorted(config.QUEUE_DIR.rglob("*.json"))
    bad = 0
    ids = {}
    known_ids = set()
    for p in list(files) + sorted(config.QUEUE_DIR.rglob("*.json")):
        d = util.read_json(p)
        if isinstance(d, dict) and d.get("id"):
            known_ids.add(str(d["id"]).strip())
    for path in files:
        data = util.read_json(path)
        if not isinstance(data, dict):
            print(f"✗ {path}: อ่าน JSON ไม่ได้")
            bad += 1
            continue
        job = Job(data, path)
        problems = job.problems()
        warn = []
        if job.id in ids:
            problems.append(f"id ซ้ำกับ {ids[job.id]}")
        ids[job.id] = str(path)
        if job.post:
            if URL_RE.search(job.message):
                warn.append("ข้อความโพสต์มีลิงก์/โดเมน (ทำให้ reach ลด) ย้ายไปไว้ในคอมเมนต์")
            if re.search(r"youtube|ยูทูบ", job.message, re.I):
                warn.append('ข้อความโพสต์มีคำว่า YouTube ให้ใช้ "บ้านแดง" แทน')
            if job.publish_at and job.publish_at < util.now():
                warn.append(f"publish_at ผ่านไปแล้ว ({util.th_time(job.publish_at)})")
            for line in job.card["lines"]:
                if len(line) > 26:
                    warn.append(f"บรรทัดการ์ดยาว {len(line)} ตัว ตัวหนังสือจะถูกย่อ: {line}")
        for c in job.comments:
            for ref in c["link_to"] + c["wait_for"]:
                if ref.startswith("job:") and ref[4:] not in known_ids:
                    warn.append(f"คอมเมนต์อ้างถึง {ref} ที่ไม่มีในคิว")
        mark = "✗" if problems else ("!" if warn else "✓")
        print(f"{mark} {path}  [{job.page or '?'}] {job.title}")
        for p in problems:
            print(f"    ✗ {p}")
        for w in warn:
            print(f"    ! {w}")
        bad += bool(problems)
    print(f"\n{len(files)} ไฟล์ · มีปัญหา {bad}")
    return 1 if bad else 0


def render(args: list[str]) -> int:
    from . import media
    from .store import Job
    if not args:
        print(__doc__)
        return 2
    job_path = Path(args[0])
    opts = dict(zip(args[1::2], args[2::2]))
    job = Job(util.read_json(job_path) or {}, job_path)
    if opts.get("--image"):
        data = Path(opts["--image"]).read_bytes()
    elif job.mode == "photo_url":
        data = media.download(job.url)
    else:
        print("งานนี้ต้องใช้ภาพที่ทำเอง ใส่ --image ภาพตัวอย่าง")
        return 2
    out = Path(opts.get("--out") or (config.RENDERED_DIR / f"{job.id}.jpg"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(media.prepare(data, job.template, job.card, job.fit))
    print(out)
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["--check"]:
        return check(argv[1:])
    if argv[:1] == ["--render"]:
        return render(argv[1:])
    if argv[:1] in (["-h"], ["--help"]):
        print(__doc__)
        return 0
    from .runner import Runner
    return Runner().run()
