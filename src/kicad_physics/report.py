"""Study records: one folder per check, with the report, the plots, the numbers and the inputs.

A record is what goes into a board's design data: `report.html` (one self-contained page), `report.md`
(the same, for a repository to render), `summary.json` (every number, for scripts), the plots as PNG
files, and `inputs/` (what the run was given). It says which board file it was made from, by checksum
and by git commit, so the study can be traced and repeated.
"""
import base64
import datetime
import hashlib
import html
import json
import re
import subprocess
from pathlib import Path

from . import __version__

SCHEMA = 1      # of summary.json: goes up when a key changes meaning or goes away, not when one is added


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git_state(path):
    """{'commit', 'dirty'} of the repository `path` is in, or None. dirty: the file differs from the commit."""
    path = Path(path).resolve()

    def git(*args):
        r = subprocess.run(["git", "-C", str(path.parent), *args], capture_output=True, text=True, timeout=20)
        return r.stdout.strip() if r.returncode == 0 else None
    try:
        commit = git("rev-parse", "HEAD")
        if not commit:
            return None
        return {"commit": commit, "dirty": bool(git("status", "--porcelain", "--", path.name))}
    except (OSError, subprocess.SubprocessError):
        return None


def provenance(board, sidecar=None, command=None):
    """Where a result came from: the tool, the board file and the sidecar file."""
    out = {"schema": SCHEMA, "tool": {"name": "kicad-physics", "version": __version__},
           "generated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "board": {"file": board.path.name, "sha256": sha256(board.path), "format": board.version,
                     "git": git_state(board.path)}}
    if sidecar:
        out["sidecar"] = {"file": Path(sidecar).name, "sha256": sha256(sidecar)}
    if command:
        out["command"] = command
    return out


def provenance_rows(prov):
    b = prov["board"]
    rows = [("Board file", f"`{b['file']}`"), ("Board checksum (SHA-256)", f"`{b['sha256']}`")]
    if b.get("git"):
        rows.append(("Board commit", f"`{b['git']['commit']}`" + (", plus uncommitted changes to the board file"
                                                                    if b["git"]["dirty"] else "")))
    rows.append(("Board format", b["format"]))
    if "sidecar" in prov:
        rows.append(("Sidecar file", f"`{prov['sidecar']['file']}` (SHA-256 `{prov['sidecar']['sha256'][:16]}…`)"))
    rows.append(("Tool", f"kicad-physics {prov['tool']['version']}"))
    for s in prov.get("solvers", []):
        rows.append(("Solver", s))
    if "command" in prov:
        rows.append(("Command", f"`{prov['command']}`"))
    rows.append(("Run at", prov["generated"].replace("T", " ").replace("Z", " UTC")))
    return rows


# ---- a report is a list of blocks, written out as Markdown and as HTML
#   ("h", text)  ("p", text)  ("list", [text])  ("table", [header], [[cell]])  ("img", file name, caption)
#   ("status", ok, text). Text may hold `code` spans.

def _md(title, blocks):
    out = [f"# {title}", ""]
    for b in blocks:
        if b[0] == "h":
            out += [f"## {b[1]}", ""]
        elif b[0] == "p":
            out += [b[1], ""]
        elif b[0] == "status":
            out += [f"**{'✓' if b[1] else '✗'} {b[2]}**", ""]
        elif b[0] == "list":
            out += [f"- {t}" for t in b[1]] + [""]
        elif b[0] == "table":
            esc = [[str(c).replace("|", "\\|") for c in row] for row in b[2]]
            out += ["| " + " | ".join(b[1]) + " |", "|" + "---|" * len(b[1])]
            out += ["| " + " | ".join(row) + " |" for row in esc] + [""]
        elif b[0] == "img":
            out += [f"![{b[2]}]({b[1]})", "", f"*{b[2]}*", ""]
    return "\n".join(out)


def _inline(text):
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", html.escape(str(text)))


_CSS = """
body{font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;color:#191919;background:#f9f9f9;margin:0}
main{max-width:980px;margin:0 auto;padding:28px 24px 48px;background:#fff}
h1{font-size:24px;margin:0 0 4px} h2{font-size:18px;margin:32px 0 8px}
p{margin:8px 0} code{font:13px ui-monospace,Menlo,Consolas,monospace;background:#f3f3f3;padding:1px 4px;border-radius:3px}
table{border-collapse:collapse;margin:10px 0 14px;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:5px 14px 5px 0;border-bottom:1px solid #e7e7e7;vertical-align:top}
th{color:#666;font-weight:600;border-bottom-color:#c2c2c2}
figure{margin:14px 0} img{max-width:100%;border:1px solid #e7e7e7} figcaption{color:#666;font-size:13px;margin-top:4px}
.status{display:inline-block;font-weight:600;padding:4px 10px;border-radius:4px;margin:8px 0}
.ok{background:#e5f6e8;color:#006c10} .bad{background:#fbe6e6;color:#a31c1d}
"""


def _html(title, blocks, folder):
    out = ["<!DOCTYPE html>", '<html lang="en"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           f"<title>{html.escape(title)}</title>", f"<style>{_CSS}</style></head><body><main>",
           f"<h1>{html.escape(title)}</h1>"]
    for b in blocks:
        if b[0] == "h":
            out.append(f"<h2>{_inline(b[1])}</h2>")
        elif b[0] == "p":
            out.append(f"<p>{_inline(b[1])}</p>")
        elif b[0] == "status":
            out.append(f'<p class="status {"ok" if b[1] else "bad"}">{"✓" if b[1] else "✗"} {_inline(b[2])}</p>')
        elif b[0] == "list":
            out.append("<ul>" + "".join(f"<li>{_inline(t)}</li>" for t in b[1]) + "</ul>")
        elif b[0] == "table":
            out.append("<table><thead><tr>" + "".join(f"<th>{_inline(c)}</th>" for c in b[1]) + "</tr></thead><tbody>")
            out += ["<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in row) + "</tr>" for row in b[2]]
            out.append("</tbody></table>")
        elif b[0] == "img":
            data = base64.b64encode((folder / b[1]).read_bytes()).decode("ascii")
            out.append(f'<figure><img alt="{html.escape(b[2])}" src="data:image/png;base64,{data}">'
                       f"<figcaption>{_inline(b[2])}</figcaption></figure>")
    out.append("</main></body></html>")
    return "\n".join(out) + "\n"


class Record:
    """The folder a check writes its study record into."""

    def __init__(self, folder):
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.saved = set()

    def save(self, name, data):
        """Write a file into the record (text or bytes). Returns its path."""
        p = self.dir / name
        self.saved.add(p)
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, bytes):
            p.write_bytes(data)
        else:
            p.write_text(data, encoding="utf-8")
        return p

    def write(self, title, blocks, summary):
        """Write summary.json, report.md and report.html, and clear out the figures and inputs an earlier
        record left here that this one does not have (a loop or rail since renamed or removed). Returns the
        path of report.html."""
        shown = {self.dir / b[1] for b in blocks if b[0] == "img"}
        for old in [*self.dir.glob("*.png"), *(self.dir / "inputs").glob("*")]:
            if old.is_file() and old not in shown and old not in self.saved:
                old.unlink()
        self.save("summary.json", json.dumps(summary, indent=1, ensure_ascii=False) + "\n")
        self.save("report.md", _md(title, blocks))
        return self.save("report.html", _html(title, blocks, self.dir))


def previous(folder):
    """The summary of the record already in `folder`, or None if there is none that can be read."""
    try:
        prev = json.loads((Path(folder) / "summary.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return prev if isinstance(prev, dict) else None


def when(stamp):
    """2026-12-15T06:49:31Z -> 2026-12-15 06:49 UTC"""
    return str(stamp or "an unknown time").replace("T", " ")[:16] + (" UTC" if stamp else "")


def since_head(since):
    """'the record of <time> (<same board file or not>)' for a result's `since` entry."""
    return (f"the record of {when(since['record'])} "
            f"({'the board file has changed since' if since['board_changed'] else 'same board file'})")


def record_folder(board_path, check, out=None):
    """Where a check's record goes: <out>/<check>, and <board>.physics/<check> beside the board by default."""
    base = Path(out) if out else Path(board_path).with_suffix(".physics")
    return base / check
