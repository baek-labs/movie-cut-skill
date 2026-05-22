"""
Video Editor (/movie Phase 1 render engine)
scripts/video_editor.py

EDL(컷 결정 목록)대로 영상을 자르고 자연스럽게 이어붙이는 순수 렌더 엔진.
"어디를 자를지" 판단(Phase 2)은 포함하지 않는다 — 이 엔진은 받은 EDL을 충실히 렌더만 한다.

표준 라이브러리 + ffmpeg subprocess만 사용. 외부 의존성 0.

설계 원칙(자연스러운 이음새):
  1. 프레임 정확 컷 — `-c copy` 금지, filtergraph trim 으로 재인코딩.
  2. 오디오 마이크로 페이드 — 모든 keep 구간 양끝에 afade(기본 30ms)로 클릭/팝 제거.
  3. 점프컷 완화 — --dissolve <sec> 켜면 구간 전환에 xfade/acrossfade 디졸브.
  4. 조립 정규화 — assemble 시 해상도/fps/코덱 + loudnorm 통일 (안 하면 concat 깨짐).

Usage:
    python video_editor.py cut --input <video> --edl <edl.json> --output <out.mp4> [--dissolve 0]
    python video_editor.py assemble --clips a.mp4 b.mp4 ... --output <out.mp4> [--dissolve 0]

EDL 스키마 (cut):
    {"mode": "cut", "keep": [{"start": 0.0, "end": 5.2}, {"start": 8.0, "end": 12.5}]}

Phase 2 인계: Phase 2 자동 판단기는 STT JSON(audio_transcriber --json)을 읽어
위 EDL 스키마(keep 구간 리스트)를 생성해 이 엔진의 `cut` 에 넘기면 된다.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

# --- 렌더 규격 (assemble/cut 공통, 결정적 concat 보장) ---
FPS = 30
WIDTH = 1280
HEIGHT = 720
VCODEC = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-crf", "20"]
ACODEC = ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
FADE = 0.03  # 이음새 오디오 마이크로 페이드 (초)


def _run_ffmpeg(args: list, label: str) -> None:
    """ffmpeg subprocess 실행 + 실패 시 graceful 종료 (GATE_1 process crash)."""
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args]
    print(f"[video_editor] {label} 렌더 중...", file=sys.stderr, flush=True)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        print("Error: ffmpeg 실행 불가 — PATH 확인 필요", file=sys.stderr)
        sys.exit(1)
    if proc.returncode != 0:
        print(f"Error: ffmpeg 실패 ({label})\n{proc.stderr.strip()}", file=sys.stderr)
        sys.exit(1)


def _guard_output(out: Path) -> None:
    """원본 덮어쓰기 방지 (GATE_1 data loss)."""
    if out.exists():
        print(f"Error: 출력 파일이 이미 존재 — 덮어쓰기 거부: {out}", file=sys.stderr)
        sys.exit(1)
    out.parent.mkdir(parents=True, exist_ok=True)


def _norm_chain(idx: int, tag: str) -> str:
    """입력 스트림을 공통 규격(scale/fps/sar)으로 정규화하는 비디오 필터 노드."""
    return (
        f"[{idx}:v]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,"
        f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={FPS}[{tag}]"
    )


def _hard_concat(v_tags: list, a_tags: list) -> str:
    """페이드 처리된 세그먼트들을 hard concat 하는 필터 (디졸브 0일 때)."""
    n = len(v_tags)
    pairs = "".join(f"[{v}][{a}]" for v, a in zip(v_tags, a_tags))
    return f"{pairs}concat=n={n}:v=1:a=1[vout][aout]"


def _xfade_chain(v_tags: list, a_tags: list, durs: list, dissolve: float) -> str:
    """세그먼트들을 xfade/acrossfade 로 디졸브 연결 (디졸브 > 0일 때)."""
    steps = []
    cur_v, cur_a = v_tags[0], a_tags[0]
    offset = durs[0] - dissolve
    for i in range(1, len(v_tags)):
        ov, oa = f"vx{i}", f"ax{i}"
        steps.append(f"[{cur_v}][{v_tags[i]}]xfade=transition=fade:duration={dissolve}:offset={offset:.3f}[{ov}]")
        steps.append(f"[{cur_a}][{a_tags[i]}]acrossfade=d={dissolve}[{oa}]")
        cur_v, cur_a = ov, oa
        offset += durs[i] - dissolve
    steps.append(f"[{cur_v}]copy[vout]")
    steps.append(f"[{cur_a}]anull[aout]")
    return ";".join(steps)


def _build_filter(segments: list, dissolve: float, from_single_input: bool) -> str:
    """keep 구간(또는 클립) 리스트 → 전체 filter_complex 문자열 생성.

    segments: [{"in": ffmpeg입력idx, "start": s|None, "end": e|None, "dur": float}]
    from_single_input: cut 모드(단일 입력 trim) vs assemble 모드(다중 입력).
    """
    parts, v_tags, a_tags, durs = [], [], [], []
    for i, seg in enumerate(segments):
        v, a = f"v{i}", f"a{i}"
        src = seg["in"]
        if from_single_input:  # cut: trim + 정규화
            trim = f"trim=start={seg['start']}:end={seg['end']},setpts=PTS-STARTPTS,"
            atrim = f"atrim=start={seg['start']}:end={seg['end']},asetpts=PTS-STARTPTS,"
        else:  # assemble: 전체 클립 정규화 + loudnorm
            trim, atrim = "", "loudnorm,"
        parts.append(
            f"[{src}:v]{trim}scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,"
            f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={FPS}[{v}]"
        )
        d = seg["dur"]
        fo = max(0.0, d - FADE)
        parts.append(
            f"[{src}:a]{atrim}aresample=48000,afade=t=in:st=0:d={FADE},"
            f"afade=t=out:st={fo:.3f}:d={FADE}[{a}]"
        )
        v_tags.append(v); a_tags.append(a); durs.append(d)

    if dissolve > 0 and len(v_tags) > 1:
        parts.append(_xfade_chain(v_tags, a_tags, durs, dissolve))
    else:
        parts.append(_hard_concat(v_tags, a_tags))
    return ";".join(parts)


def cmd_cut(args) -> None:
    inp, out = Path(args.input), Path(args.output)
    if not inp.exists():
        print(f"Error: 입력 영상 없음 — {inp}", file=sys.stderr); sys.exit(1)
    _guard_output(out)
    edl = json.loads(Path(args.edl).read_text(encoding="utf-8"))
    keep = edl.get("keep", [])
    if not keep:
        print("Error: EDL 에 keep 구간 없음", file=sys.stderr); sys.exit(1)
    segments = [
        {"in": 0, "start": float(k["start"]), "end": float(k["end"]),
         "dur": float(k["end"]) - float(k["start"])}
        for k in keep
    ]
    fc = _build_filter(segments, args.dissolve, from_single_input=True)
    ff = ["-i", str(inp), "-filter_complex", fc,
          "-map", "[vout]", "-map", "[aout]", "-r", str(FPS),
          *VCODEC, *ACODEC, str(out)]
    _run_ffmpeg(ff, "cut")
    print(f"[video_editor] 저장: {out}", file=sys.stderr)


def cmd_assemble(args) -> None:
    out = Path(args.output)
    clips = [Path(c) for c in args.clips]
    for c in clips:
        if not c.exists():
            print(f"Error: 클립 없음 — {c}", file=sys.stderr); sys.exit(1)
    _guard_output(out)
    segments = [{"in": i, "start": None, "end": None, "dur": _probe_dur(c)}
                for i, c in enumerate(clips)]
    fc = _build_filter(segments, args.dissolve, from_single_input=False)
    inputs = []
    for c in clips:
        inputs += ["-i", str(c)]
    ff = [*inputs, "-filter_complex", fc,
          "-map", "[vout]", "-map", "[aout]", "-r", str(FPS),
          *VCODEC, *ACODEC, str(out)]
    _run_ffmpeg(ff, "assemble")
    print(f"[video_editor] 저장: {out}", file=sys.stderr)


def _probe_dur(path: Path) -> float:
    """ffprobe 로 클립 길이(초) 조회 — assemble 디졸브 오프셋 계산용."""
    cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration",
           "-of", "default=noprint_wrappers=1:nokey=1", str(path)]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()
        return float(out)
    except (subprocess.CalledProcessError, ValueError, FileNotFoundError):
        print(f"Error: ffprobe 길이 조회 실패 — {path}", file=sys.stderr); sys.exit(1)


def main():
    parser = argparse.ArgumentParser(description="Hames /movie Phase 1 render engine")
    sub = parser.add_subparsers(dest="command", required=True)

    pc = sub.add_parser("cut", help="단일 영상에서 EDL keep 구간만 잘라 이어붙임")
    pc.add_argument("--input", required=True)
    pc.add_argument("--edl", required=True)
    pc.add_argument("--output", required=True)
    pc.add_argument("--dissolve", type=float, default=0.0, help="구간 전환 디졸브 길이(초). 0=끔")
    pc.set_defaults(func=cmd_cut)

    pa = sub.add_parser("assemble", help="여러 클립을 규격 통일 후 이어붙임")
    pa.add_argument("--clips", nargs="+", required=True)
    pa.add_argument("--output", required=True)
    pa.add_argument("--dissolve", type=float, default=0.0, help="클립 전환 디졸브 길이(초). 0=끔")
    pa.set_defaults(func=cmd_assemble)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
