"""
EDL Tools (/movie Phase 2 safety rail)
scripts/edl_tools.py

LLM이 STT JSON을 보고 "어디를 자를지" 판단해 내놓은 EDL(keep 구간 리스트)을
결정론적으로 검증/보정하는 안전 레일. "판단"은 하지 않는다 — 받은 EDL을 안전하게 만든다.

  validate : EDL 무결성 검사 (범위/순서/겹침/최소길이). 위반 시 exit 1.
  snap     : LLM이 대충 찍은 컷 경계를 단어 경계로 스냅 + 호흡 여백 + 인접 병합.

표준 라이브러리만 사용. 외부 의존성 0.

STT JSON 스키마 (audio_transcriber.py --json 산출, 입력):
  {"language":str, "duration":float,
   "segments":[{"start":float,"end":float,"text":str,
                "words":[{"start":float,"end":float,"word":str}]}]}
  ※ words 는 세그먼트별 optional — 없으면 segment 경계로 폴백.

EDL 스키마 (video_editor.py cut 가 받는 형식 — 고정):
  {"mode":"cut", "keep":[{"start":float,"end":float}, ...]}

Usage:
    python edl_tools.py validate --edl <edl.json> --transcript <stt.json> [--min-len 0.3]
    python edl_tools.py snap --edl <edl.json> --transcript <stt.json> --output <out.json> \
        [--pad 0.15] [--min-gap 0.4]

파이프라인 순서: STT -> 브리프 -> LLM판단(EDL) -> snap -> validate -> video_editor.py cut
"""

import argparse
import json
import sys
from pathlib import Path

MIN_LEN_DEFAULT = 0.3
PAD_DEFAULT = 0.15
MIN_GAP_DEFAULT = 0.4


def _load_json(path_str: str, label: str) -> dict:
    """JSON 파일 로드 + graceful 실패 (GATE_1 process crash)."""
    p = Path(path_str)
    if not p.exists():
        print(f"Error: {label} 파일 없음 — {p}", file=sys.stderr)
        sys.exit(1)
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        print(f"Error: {label} JSON 파싱 실패 — {p}: {e}", file=sys.stderr)
        sys.exit(1)


def _extract_keep(edl: dict) -> list:
    """EDL 에서 keep 리스트 추출 + 기본 형태 검증."""
    keep = edl.get("keep")
    if not isinstance(keep, list) or not keep:
        print("Error: EDL 에 keep 구간 리스트 없음", file=sys.stderr)
        sys.exit(1)
    out = []
    for i, k in enumerate(keep):
        try:
            out.append({"start": float(k["start"]), "end": float(k["end"])})
        except (KeyError, TypeError, ValueError):
            print(f"Error: keep[{i}] 의 start/end 형식 오류 — {k}", file=sys.stderr)
            sys.exit(1)
    return out


def _duration(transcript: dict) -> float:
    """STT 에서 영상 길이(초) 추출."""
    dur = transcript.get("duration")
    if not isinstance(dur, (int, float)) or dur <= 0:
        print(f"Error: transcript duration 무효 — {dur!r}", file=sys.stderr)
        sys.exit(1)
    return float(dur)


def _word_boundaries(transcript: dict) -> list:
    """STT segments/words 의 모든 start/end 시각을 정렬된 경계 후보로 수집.

    words 가 있는 세그먼트는 단어 경계를, 없는 세그먼트는 segment 경계를 사용한다.
    """
    bounds = set()
    for seg in transcript.get("segments", []):
        words = seg.get("words")
        if words:
            for w in words:
                try:
                    bounds.add(round(float(w["start"]), 3))
                    bounds.add(round(float(w["end"]), 3))
                except (KeyError, TypeError, ValueError):
                    continue
        else:
            try:
                bounds.add(round(float(seg["start"]), 3))
                bounds.add(round(float(seg["end"]), 3))
            except (KeyError, TypeError, ValueError):
                continue
    return sorted(bounds)


def _snap_value(t: float, boundaries: list) -> float:
    """시각 t 를 가장 가까운 경계로 스냅. 경계 없으면 원값 유지."""
    if not boundaries:
        return t
    return min(boundaries, key=lambda b: abs(b - t))


# --- validate ---------------------------------------------------------------

def cmd_validate(args) -> None:
    edl = _load_json(args.edl, "EDL")
    transcript = _load_json(args.transcript, "transcript")
    keep = _extract_keep(edl)
    duration = _duration(transcript)
    min_len = args.min_len

    errors = []
    warnings = []
    prev_end = None
    for i, k in enumerate(keep):
        s, e = k["start"], k["end"]
        if s < 0 or e > duration:
            errors.append(f"keep[{i}] 범위 벗어남: [{s}, {e}] (영상 0~{duration})")
        if s >= e:
            errors.append(f"keep[{i}] start>=end: start={s}, end={e}")
        if prev_end is not None and s < prev_end:
            errors.append(f"keep[{i}] 정렬/겹침 위반: start={s} < 이전 end={prev_end}")
        if (e - s) < min_len:
            warnings.append(f"keep[{i}] 최소 길이 미만: {e - s:.3f}s < {min_len}s")
        prev_end = e

    for w in warnings:
        print(f"[validate] WARN  {w}", file=sys.stderr)
    if errors:
        for er in errors:
            print(f"[validate] ERROR {er}", file=sys.stderr)
        print(f"[validate] FAIL — {len(errors)} error(s), {len(warnings)} warning(s)", file=sys.stderr)
        sys.exit(1)

    total = sum(k["end"] - k["start"] for k in keep)
    print(f"[validate] OK — {len(keep)} keep 구간, 합계 {total:.3f}s / 영상 {duration}s, "
          f"warning {len(warnings)}건")
    sys.exit(0)


# --- snap -------------------------------------------------------------------

def cmd_snap(args) -> None:
    out_path = Path(args.output)
    if out_path.exists():
        print(f"Error: 출력 파일 이미 존재 — 덮어쓰기 거부: {out_path}", file=sys.stderr)
        sys.exit(1)

    edl = _load_json(args.edl, "EDL")
    transcript = _load_json(args.transcript, "transcript")
    keep = _extract_keep(edl)
    duration = _duration(transcript)
    boundaries = _word_boundaries(transcript)
    pad, min_gap = args.pad, args.min_gap

    # 1) 단어 경계 스냅 + 호흡 여백(end 에 pad) + duration 클램프
    snapped = []
    for k in keep:
        s = _snap_value(k["start"], boundaries)
        e = _snap_value(k["end"], boundaries)
        e = min(e + pad, duration)
        s = max(0.0, s)
        if s < e:
            snapped.append({"start": round(s, 3), "end": round(e, 3)})

    if not snapped:
        print("Error: 스냅 후 유효한 keep 구간이 없음", file=sys.stderr)
        sys.exit(1)

    # 2) 시간순 정렬 후 인접 병합 (간격 < min_gap, 겹침 포함)
    snapped.sort(key=lambda x: x["start"])
    merged = [snapped[0]]
    for cur in snapped[1:]:
        last = merged[-1]
        if cur["start"] - last["end"] < min_gap:
            last["end"] = max(last["end"], cur["end"])
        else:
            merged.append(cur)

    result = {"mode": "cut", "keep": merged}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[snap] 입력 {len(keep)}구간 -> 보정 {len(merged)}구간 "
          f"(pad={pad}s, min-gap={min_gap}s), 저장: {out_path}", file=sys.stderr)
    sys.exit(0)


def main():
    parser = argparse.ArgumentParser(description="Hames /movie Phase 2 EDL 안전 레일")
    sub = parser.add_subparsers(dest="command", required=True)

    pv = sub.add_parser("validate", help="EDL 무결성 검사")
    pv.add_argument("--edl", required=True)
    pv.add_argument("--transcript", required=True)
    pv.add_argument("--min-len", type=float, default=MIN_LEN_DEFAULT,
                    help=f"최소 keep 길이 경고 임계(초). 기본 {MIN_LEN_DEFAULT}")
    pv.set_defaults(func=cmd_validate)

    ps = sub.add_parser("snap", help="컷 경계 단어 스냅 + 여백 + 병합")
    ps.add_argument("--edl", required=True)
    ps.add_argument("--transcript", required=True)
    ps.add_argument("--output", required=True)
    ps.add_argument("--pad", type=float, default=PAD_DEFAULT,
                    help=f"keep 끝 호흡 여백(초). 기본 {PAD_DEFAULT}")
    ps.add_argument("--min-gap", type=float, default=MIN_GAP_DEFAULT,
                    help=f"인접 구간 병합 임계 간격(초). 기본 {MIN_GAP_DEFAULT}")
    ps.set_defaults(func=cmd_snap)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
