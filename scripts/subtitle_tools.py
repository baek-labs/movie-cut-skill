"""
Subtitle Tools
scripts/subtitle_tools.py

movie-cut-skill Phase 3. 컷된 타임라인에 정렬된 SRT 생성(build) + 영상 합성(burn).

핵심: 컷을 하면 제거 구간만큼 타임라인이 앞당겨진다. 원본 transcript의
시각을 EDL keep 구간 기준으로 "컷 후 시각"으로 투영(re-timing)해야 자막이
영상과 맞는다. STT 재실행 없이 원본 word 타임스탬프를 매핑한다.

Usage:
    python subtitle_tools.py build --transcript <stt.json> --edl <snapped_edl.json> \
        --output <out.srt> [--glossary <glossary.json>] [--max-chars 42]
    python subtitle_tools.py burn --input <video> --srt <out.srt> --output <final.mp4> [--soft]
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path


# ---------- 공통 ----------

def _load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _keep_segments(edl):
    segs = [(float(k["start"]), float(k["end"])) for k in edl.get("keep", [])]
    segs.sort(key=lambda x: x[0])
    return segs


def _build_projector(keep):
    """원본 시각 t(어떤 keep 구간 내부) -> 컷 후 시각. 누적 보존."""
    # 각 keep 구간 시작 전까지의 누적 보존 길이
    cum = []
    acc = 0.0
    for (ks, ke) in keep:
        cum.append(acc)
        acc += (ke - ks)

    def project(t):
        for i, (ks, ke) in enumerate(keep):
            if ks <= t <= ke:
                return cum[i] + (t - ks)
        return None  # keep 밖

    return project


def _fmt_ts(seconds):
    if seconds < 0:
        seconds = 0.0
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int(round((seconds - int(seconds)) * 1000))
    if ms == 1000:
        ms = 0
        s += 1
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _apply_glossary(text, glossary):
    if not glossary:
        return text
    for wrong, right in glossary.items():
        text = text.replace(wrong, right)
    return text


def _wrap(text, max_chars):
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    words = text.split()
    lines, cur = [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > max_chars:
            lines.append(cur)
            cur = w
        else:
            cur = w if not cur else f"{cur} {w}"
    if cur:
        lines.append(cur)
    return "\n".join(lines)


# ---------- build ----------

def build(args):
    transcript = _load_json(args.transcript)
    edl = _load_json(args.edl)
    glossary = _load_json(args.glossary) if args.glossary else None
    keep = _keep_segments(edl)
    if not keep:
        print("Error: EDL에 keep 구간이 없음", file=sys.stderr)
        sys.exit(1)
    project = _build_projector(keep)

    cues = []  # (new_start, new_end, text)
    for seg in transcript.get("segments", []):
        s_start = float(seg["start"])
        s_end = float(seg["end"])
        text = (seg.get("text") or "").strip()
        words = seg.get("words") or []

        for (ks, ke) in keep:
            a = max(s_start, ks)
            b = min(s_end, ke)
            if b <= a:
                continue  # 이 keep 구간과 겹치지 않음

            # 경계에 걸친 세그먼트: word 단위로 [a,b] 안쪽 텍스트만 사용
            if words:
                inside = [w for w in words
                          if a <= (float(w["start"]) + float(w["end"])) / 2.0 <= b]
                if not inside:
                    continue
                seg_text = "".join(
                    (w["word"] if w["word"].startswith(" ") else w["word"])
                    for w in inside
                ).strip()
                # word 타임스탬프 기준으로 실제 표시 구간 좁힘
                a = max(a, float(inside[0]["start"]))
                b = min(b, float(inside[-1]["end"]))
            else:
                seg_text = text

            if not seg_text:
                continue
            na = project(a)
            nb = project(b)
            if na is None or nb is None or nb <= na:
                continue
            seg_text = _wrap(_apply_glossary(seg_text, glossary), args.max_chars)
            cues.append((na, nb, seg_text))

    cues.sort(key=lambda c: c[0])

    lines = []
    for i, (na, nb, txt) in enumerate(cues, 1):
        lines.append(str(i))
        lines.append(f"{_fmt_ts(na)} --> {_fmt_ts(nb)}")
        lines.append(txt)
        lines.append("")

    out = Path(args.output)
    if out.exists():
        print(f"Error: 출력 파일 이미 존재 — 덮어쓰기 거부: {out}", file=sys.stderr)
        sys.exit(1)
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"[subtitle.build] {len(cues)} 큐 -> {out}")


# ---------- burn ----------

def _escape_subs_path(path):
    """ffmpeg subtitles 필터용 경로 이스케이프 (Windows 콜론/백슬래시)."""
    p = str(Path(path).as_posix())
    p = p.replace("\\", "\\\\").replace(":", "\\:")
    return p


def burn(args):
    out = Path(args.output)
    if out.exists():
        print(f"Error: 출력 파일 이미 존재 — 덮어쓰기 거부: {out}", file=sys.stderr)
        sys.exit(1)

    if args.soft:
        cmd = [
            "ffmpeg", "-y", "-i", args.input, "-i", args.srt,
            "-c", "copy", "-c:s", "mov_text",
            "-metadata:s:s:0", "language=kor",
            str(out),
        ]
    else:
        style = "FontSize=18,Outline=2,Shadow=0,BorderStyle=1,MarginV=20"
        vf = f"subtitles='{_escape_subs_path(args.srt)}':force_style='{style}'"
        cmd = [
            "ffmpeg", "-y", "-i", args.input,
            "-vf", vf, "-c:a", "copy",
            str(out),
        ]

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        print(proc.stderr[-1500:], file=sys.stderr)
        print("Error: ffmpeg 자막 합성 실패", file=sys.stderr)
        sys.exit(1)
    print(f"[subtitle.burn] 저장: {out} ({'soft' if args.soft else 'hard'})")


def main():
    parser = argparse.ArgumentParser(description="movie subtitle tools (build/burn)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="컷 타임라인에 정렬된 SRT 생성")
    b.add_argument("--transcript", required=True)
    b.add_argument("--edl", required=True)
    b.add_argument("--output", required=True)
    b.add_argument("--glossary")
    b.add_argument("--max-chars", type=int, default=42)
    b.set_defaults(func=build)

    r = sub.add_parser("burn", help="SRT를 영상에 합성")
    r.add_argument("--input", required=True)
    r.add_argument("--srt", required=True)
    r.add_argument("--output", required=True)
    r.add_argument("--soft", action="store_true")
    r.set_defaults(func=burn)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
