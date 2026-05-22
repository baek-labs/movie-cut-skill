# 🎬 movie-cut-skill — 영상 자동 컷편집 + 자막 (Claude Code Skill)

영상을 던지면 **잡담·NG·반복을 잘라내고 자연스럽게 이어붙여 자막까지** 입히는 Claude Code 스킬.
강의가 아니라 **홍보/마케팅 영상**을 염두에 두고 설계됨 — "말 없는 구간 = 삭제" 같은 단순 규칙 대신 **문맥 기반 컷 판단**을 쓴다.

```
/movie 촬영본.mp4     →  컷 모드: 잡담·NG 잘라 자연스럽게 잇기 + 자막
/movie clips/         →  조립 모드: 여러 클립 규격 통일해 잇기 + 자막
```

---

## ✨ 특징

- **모드 자동 감지** — 파일 1개면 컷 모드, 폴더/여러 개면 조립 모드.
- **문맥 기반 컷** — STT로 말을 텍스트화하고, LLM이 의미를 보고 군더더기만 제거. 무음이라고 무조건 자르지 않음(b-roll·제품샷 보호).
- **"자연스러운" 이음새** — 프레임 정확 컷 + 이음새 오디오 마이크로 페이드 + (옵션) 점프컷 디졸브 + 조립 시 해상도/볼륨 정규화.
- **컷 타임라인 자막 재정렬** — 컷으로 밀린 타임스탬프를 자동 보정해 자막이 안 어긋남. STT 재실행 없음.
- **원본 안전** — 원본은 절대 덮어쓰지 않고 항상 새 파일 출력.

## 🧠 파이프라인

```
STT(audio_transcriber) → 컨텍스트 브리프 → LLM 컷 판단(EDL)
   → edl_tools snap(단어경계·호흡여백·병합) → edl_tools validate(검사)
   → video_editor cut(렌더) → subtitle_tools build/burn(자막)
```
컷 판단 규칙은 [`docs/cut_rubric.md`](docs/cut_rubric.md) 참고.

---

## 📦 요구사항

| 항목 | 설치 |
|---|---|
| Python 3.9+ | https://www.python.org |
| **ffmpeg** | https://ffmpeg.org/download.html (PATH 등록 필요) |
| **faster-whisper** | `pip install -r requirements.txt` |

> STT는 로컬 faster-whisper(CPU)를 쓴다. 짧은 홍보 영상(1~3분)은 수 분 내. 긴 영상은 `--model medium`이 속도/정확도 균형이 좋다(`large-v3`는 정확하지만 느림).

## 🚀 설치

```bash
# 1. 클론
git clone https://github.com/<your-id>/movie-cut-skill.git

# 2. 파이썬 의존성
pip install -r movie-cut-skill/requirements.txt

# 3. ffmpeg 설치 (OS별, PATH 등록)

# 4. Claude Code 스킬로 등록 — 폴더째 복사
#    (사용자 전역)  ~/.claude/skills/movie/
#    (프로젝트)     <project>/.claude/skills/movie/
cp -r movie-cut-skill ~/.claude/skills/movie
```

등록 후 Claude Code에서 `/movie <영상경로>` 로 호출.

> 스킬 폴더명/경로는 자유. 핵심은 `SKILL.md`와 `scripts/`가 같은 폴더에 함께 있는 것.

## 🛠 스크립트 단독 사용 (CLI)

스킬 없이 각 도구를 직접 쓸 수도 있다.

```bash
# STT (word-level 타임스탬프 JSON)
python scripts/audio_transcriber.py audio.wav --model medium --json transcript.json

# 컷 결정(EDL) 보정·검증
python scripts/edl_tools.py snap --edl edl_raw.json --transcript transcript.json --output edl.json
python scripts/edl_tools.py validate --edl edl.json --transcript transcript.json

# 컷 / 조립
python scripts/video_editor.py cut --input in.mp4 --edl edl.json --output cut.mp4
python scripts/video_editor.py assemble --clips a.mp4 b.mp4 --output joined.mp4

# 자막 생성·합성
python scripts/subtitle_tools.py build --transcript transcript.json --edl edl.json --output subs.srt
python scripts/subtitle_tools.py burn --input cut.mp4 --srt subs.srt --output final.mp4
```

## ⚠️ 한계 / 튜닝

- 자동 컷은 **첫 영상에서 튜닝이 필요**할 수 있다. 컷이 과하면 `--pad`를 늘리거나 컷 판단을 더 보수적으로, 부족하면 반대로.
- STT 정확도는 음질·발음에 좌우된다. 도메인 용어는 글로서리(`--glossary`)로 교정.
- 결과가 마음에 안 들면 원본은 그대로이니 EDL만 수정해 재렌더하면 된다.

## 📄 라이선스

MIT — 자유롭게 쓰고 수정·재배포 가능.
