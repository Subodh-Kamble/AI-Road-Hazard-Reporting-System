"""Lightweight single local review interface and CLI batch workflow for A02 pre-labels."""

from __future__ import annotations

import argparse
import html
import json
import mimetypes
from collections import Counter
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from common import DATA_DIR, REPORTS_DIR

INGESTED_DIR = DATA_DIR / "ingested_public"
PRELABEL_DIR = DATA_DIR / "prelabelled_for_review"
REVIEWED_DIR = DATA_DIR / "reviewed"

VALID_DECISIONS = {
    "accepted",
    "corrected",
    "confirmed_background",
    "confirmed_contrast",
    "rejected",
}

ALLOWED_REVIEW_CLASSES = (
    "pothole",
    "damaged_road",
    "waterlogging",
    "broken_streetlight",
    "damaged_traffic_signal",
    "fallen_utility_pole",
    "streetlight_ok",
    "signal_ok",
    "pole_upright",
)


def load_proposals(prelabel_dir: Path = PRELABEL_DIR) -> list[dict[str, Any]]:
    p = prelabel_dir / "proposals.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_reviews(reviewed_dir: Path = REVIEWED_DIR) -> dict[str, dict[str, Any]]:
    p = reviewed_dir / "reviews.jsonl"
    if not p.exists():
        return {}
    out: dict[str, dict[str, Any]] = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        out[rec["id"]] = rec
    return out


def save_reviews(reviews: dict[str, dict[str, Any]], reviewed_dir: Path = REVIEWED_DIR) -> Path:
    reviewed_dir.mkdir(parents=True, exist_ok=True)
    p = reviewed_dir / "reviews.jsonl"
    rows = [reviews[k] for k in sorted(reviews)]
    p.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""),
        encoding="utf-8",
    )
    return p


def record_review_decision(
    *,
    item_id: str,
    decision: str,
    reviewer: str,
    boxes: list[dict[str, Any]] | None = None,
    notes: str = "",
    prelabel_dir: Path = PRELABEL_DIR,
    reviewed_dir: Path = REVIEWED_DIR,
) -> dict[str, Any]:
    """Validate and persist a single human review decision into `ml/data/reviewed/reviews.jsonl`."""
    if decision not in VALID_DECISIONS:
        raise ValueError(f"Unsupported review decision: {decision!r}")
    reviewer_clean = reviewer.strip()
    if not reviewer_clean:
        raise ValueError("A non-empty reviewer identifier is required.")

    proposals = {p["id"]: p for p in load_proposals(prelabel_dir)}
    if item_id not in proposals:
        raise KeyError(f"Unknown proposal id: {item_id}")

    prop = proposals[item_id]
    prop_boxes_path = prelabel_dir / prop["proposal_file"]
    raw_boxes = json.loads(prop_boxes_path.read_text(encoding="utf-8")) if prop_boxes_path.exists() else []
    final_boxes = raw_boxes if boxes is None else boxes

    if decision in {"confirmed_background", "rejected"}:
        final_boxes = []
    else:
        for b in final_boxes:
            lbl = b.get("label")
            if lbl not in ALLOWED_REVIEW_CLASSES:
                raise ValueError(f"Unsupported label in reviewed box: {lbl!r}")
            xc, yc, bw, bh = (float(v) for v in b["bbox_yolo"])
            if not (0.0 <= xc <= 1.0 and 0.0 <= yc <= 1.0 and 0.0 < bw <= 1.0 and 0.0 < bh <= 1.0):
                raise ValueError(f"Invalid normalized YOLO box: {b['bbox_yolo']}")

    reviews = load_reviews(reviewed_dir)
    entry = {
        "id": item_id,
        "bucket": prop.get("bucket"),
        "source_id": prop.get("source_id"),
        "image_file": prop.get("image_file"),
        "image_group": prop.get("image_group"),
        "ingested_sha256": prop.get("ingested_sha256"),
        "is_contrast": bool(prop.get("is_contrast")),
        "decision": decision,
        "reviewed_by": reviewer_clean,
        "reviewed_at_utc": datetime.now(UTC).isoformat(),
        "verified_ground_truth": decision != "rejected",
        "boxes": final_boxes,
        "notes": notes.strip(),
    }
    reviews[item_id] = entry
    save_reviews(reviews, reviewed_dir)
    return entry


def apply_batch_decisions(
    decisions_json: Path,
    *,
    prelabel_dir: Path = PRELABEL_DIR,
    reviewed_dir: Path = REVIEWED_DIR,
) -> dict[str, int]:
    """Apply a human-authored batch review JSON list `[{\"id\": ..., \"decision\": ..., \"reviewer\": ..., \"boxes\": ...}]`."""
    payload = json.loads(decisions_json.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError("Batch decisions JSON must be a list of objects.")
    applied = 0
    for row in payload:
        record_review_decision(
            item_id=str(row["id"]),
            decision=str(row["decision"]),
            reviewer=str(row["reviewer"]),
            boxes=row.get("boxes"),
            notes=str(row.get("notes", "")),
            prelabel_dir=prelabel_dir,
            reviewed_dir=reviewed_dir,
        )
        applied += 1
    return {"applied": applied}


def summarize_review_queue(
    *,
    prelabel_dir: Path = PRELABEL_DIR,
    reviewed_dir: Path = REVIEWED_DIR,
    reports_dir: Path = REPORTS_DIR,
) -> dict[str, Any]:
    """Summarize pending vs human-reviewed counts per bucket."""
    proposals = load_proposals(prelabel_dir)
    reviews = load_reviews(reviewed_dir)

    by_bucket: dict[str, Counter[str]] = {}
    for prop in proposals:
        b = str(prop.get("bucket") or "misc")
        c = by_bucket.setdefault(b, Counter())
        rev = reviews.get(prop["id"])
        status = rev["decision"] if rev else "pending_review"
        c[status] += 1

    summary = {
        "total_candidates": len(proposals),
        "reviewed_count": sum(1 for p in proposals if p["id"] in reviews),
        "pending_review_count": sum(1 for p in proposals if p["id"] not in reviews),
        "by_bucket": {k: dict(v) for k, v in sorted(by_bucket.items())},
    }
    reports_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "review_status.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


_UI_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>A02 Local Pre-Label Reviewer</title>
<style>
body{font-family:system-ui,sans-serif;background:#111;color:#eee;margin:20px}
.row{display:flex;gap:20px;align-items:flex-start}
canvas{border:1px solid #444;max-width:760px;background:#000}
.panel{min-width:340px;background:#1b1b1b;padding:16px;border-radius:8px}
button{padding:8px 12px;margin:4px;cursor:pointer;border:none;border-radius:4px;font-weight:600}
.ok{background:#16a34a;color:#fff}.bg{background:#2563eb;color:#fff}.rej{background:#dc2626;color:#fff}
select,input{padding:6px;background:#222;color:#eee;border:1px solid #555;border-radius:4px}
</style></head>
<body>
<h2>A02 Local Annotation Reviewer</h2>
<div>Reviewer: <input id="reviewer" value="team_reviewer"> Bucket filter: <select id="bucket"></select>
<span id="progress"></span></div><hr>
<div class="row">
  <canvas id="cv" width="760" height="540"></canvas>
  <div class="panel">
    <div id="meta"></div>
    <pre id="boxes_pre" style="max-height:220px;overflow:auto;font-size:12px"></pre>
    <div>
      <button class="ok" onclick="submitDecision('accepted')">Accept Proposals</button>
      <button class="bg" onclick="submitDecision('confirmed_background')">Confirm Background (No Hazard)</button>
      <button class="bg" onclick="submitDecision('confirmed_contrast')">Confirm Contrast</button>
      <button class="rej" onclick="submitDecision('rejected')">Reject / Exclude</button>
    </div>
    <div style="margin-top:8px"><button onclick="nextItem(1)">Skip Next</button></div>
  </div>
</div>
<script>
let items=[], idx=0;
async function init(){
  const r=await fetch('/api/queue'); const d=await r.json();
  items=d.items; const bSel=document.getElementById('bucket');
  ['ALL', ...d.buckets].forEach(b=>{const o=document.createElement('option');o.value=b;o.textContent=b;bSel.appendChild(o);});
  bSel.onchange=()=>{idx=0;render();}; render();
}
function filtered(){const b=document.getElementById('bucket').value;return b==='ALL'?items:items.filter(x=>x.bucket===b);}
async function render(){
  const list=filtered(); document.getElementById('progress').textContent=`Pending: ${list.length}`;
  const cv=document.getElementById('cv'), ctx=cv.getContext('2d');
  if(!list.length){ctx.clearRect(0,0,cv.width,cv.height);document.getElementById('meta').textContent='Queue empty.';return;}
  if(idx>=list.length) idx=0; const it=list[idx];
  document.getElementById('meta').innerHTML=`<b>${it.id}</b><br>Bucket: ${it.bucket}<br>Status: ${it.review_status}`;
  document.getElementById('boxes_pre').textContent=JSON.stringify(it.boxes,null,2);
  const img=new Image(); img.onload=()=>{
    cv.width=img.width; cv.height=img.height; ctx.drawImage(img,0,0);
    ctx.strokeStyle='#facc15'; ctx.lineWidth=3; ctx.font='16px sans-serif'; ctx.fillStyle='#facc15';
    it.boxes.forEach(b=>{const [xc,yc,w,h]=b.bbox_yolo;
      ctx.strokeRect((xc-w/2)*img.width,(yc-h/2)*img.height,w*img.width,h*img.height);
      ctx.fillText(`${b.label} (${b.confidence})`,(xc-w/2)*img.width,Math.max(16,(yc-h/2)*img.height-4));
    });
  }; img.src='/img/'+encodeURIComponent(it.image_file);
}
async function submitDecision(decision){
  const list=filtered(); if(!list.length) return; const it=list[idx];
  await fetch('/api/decide',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({id:it.id,decision,reviewer:document.getElementById('reviewer').value})});
  items=items.filter(x=>x.id!==it.id); render();
}
function nextItem(step){idx=(idx+step)%Math.max(1,filtered().length); render();}
init();
</script></body></html>"""


def serve_local_reviewer(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    ingested_dir: Path = INGESTED_DIR,
    prelabel_dir: Path = PRELABEL_DIR,
    reviewed_dir: Path = REVIEWED_DIR,
) -> None:
    """Launch a single-user local HTTP review interface for A02 pre-labelled photos."""

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/":
                raw = _UI_HTML.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if parsed.path == "/api/queue":
                qs = parse_qs(parsed.query)
                include_reviewed = qs.get("all", ["0"])[0] == "1"
                reviews = load_reviews(reviewed_dir)
                queue = []
                buckets = set()
                for prop in load_proposals(prelabel_dir):
                    buckets.add(prop["bucket"])
                    if not include_reviewed and prop["id"] in reviews:
                        continue
                    box_path = prelabel_dir / prop["proposal_file"]
                    boxes = json.loads(box_path.read_text(encoding="utf-8")) if box_path.exists() else []
                    queue.append({**prop, "boxes": boxes})
                self._send_json({"items": queue, "buckets": sorted(buckets)})
                return
            if parsed.path.startswith("/img/"):
                rel = parsed.path.removeprefix("/img/").lstrip("/\\")
                target = (ingested_dir / "images" / rel).resolve()
                base = (ingested_dir / "images").resolve()
                if not str(target).startswith(str(base)) or not target.is_file():
                    self.send_error(HTTPStatus.NOT_FOUND, html.escape(rel))
                    return
                ctype = mimetypes.guess_type(target.name)[0] or "image/jpeg"
                raw = target.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            if self.path != "/api/decide":
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            try:
                saved = record_review_decision(
                    item_id=str(body["id"]),
                    decision=str(body["decision"]),
                    reviewer=str(body["reviewer"]),
                    boxes=body.get("boxes"),
                    notes=str(body.get("notes", "")),
                    prelabel_dir=prelabel_dir,
                    reviewed_dir=reviewed_dir,
                )
                self._send_json(saved)
            except (KeyError, ValueError) as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Serving A02 Local Reviewer at http://{host}:{port}/ (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Local review workflow for A02 AI pre-labels.")
    parser.add_argument("--serve", action="store_true", help="Start lightweight local browser reviewer")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--apply-decisions", type=Path, help="Apply batch JSON decisions file")
    parser.add_argument("--status", action="store_true", help="Write and print ml/reports/review_status.json")
    args = parser.parse_args()

    if args.apply_decisions:
        print(json.dumps(apply_batch_decisions(args.apply_decisions), indent=2))
    if args.status or (not args.serve and not args.apply_decisions):
        print(json.dumps(summarize_review_queue(), indent=2))
    if args.serve:
        serve_local_reviewer(host=args.host, port=args.port)


if __name__ == "__main__":
    main()
