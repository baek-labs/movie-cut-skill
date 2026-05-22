---
name: movie
description: 영상 자동 컷편집 + 자막. 한 영상은 잡담·NG를 잘라 자연스럽게 잇고(컷 모드), 여러 클립은 규격 통일해 이어붙임(조립 모드). STT → 컷판단 → 보정/검증 → 컷 → 자막 파이프라인.
---

# /movie — 영상 컷편집 + 자막 스킬

> 이 스킬의 스크립트는 이 폴더의 `scripts/` 안에 번들돼 있다.
> 아래 명령의 `scripts/...` 경로는 **이 스킬 폴더 기준 상대경로**다. 다른 위치에서 호출하면 절대경로로 바꿔라.

사용법:
- `/movie <영상파일>` — **컷 모드**: 한 방 촬영본에서 잡담·말더듬·NG를 잘라내고 자연스럽게 이어붙임 + 자막
- `/movie <폴더 또는 여러 영상>` — **조립 모드**: 이미 컷된 클립들을 규격 통일해 자연스럽게 이어붙임 + 자막

옵션(자연어로 함께 전달): 주제 / 핵심 키워드 / 결론 / 도메인 용어집(오인식 교정) / 자막 언어(기본 ko).

## 핵심 원칙
- **원본 절대 손대지 않음.** 작업은 `<영상폴더>/.movie_work/`에서, 최종은 `<원본이름>_movie.mp4` 새 파일.
- "자연스러움"은 컷 판단보다 **이음새 처리**에서 결정됨. 엔진(`video_editor.py`)이 프레임 정확 컷 + 오디오 마이크로 페이드 + 정규화 담당. LLM은 **어디를 자를지만** 판단.
- 컷은 보수적으로. 확신 없으면 살린다.

## 실행 순서

**Step 0 — 인자 파싱 / 모드 결정**
- 인자가 비면 "영상 파일 또는 폴더 경로를 주세요" 요청 후 대기.
- 단일 파일 → 컷 모드. 폴더/2개 이상 → 조립 모드.
- 경로 확인, 작업 폴더 `<dir>/.movie_work/` 생성.

### A. 컷 모드 (단일 영상)

**A1 — 음성 추출 + STT**
```bash
ffmpeg -y -i "<입력영상>" -vn -ar 16000 -ac 1 "<work>/audio.wav"
python scripts/audio_transcriber.py "<work>/audio.wav" --language ko --model medium --json "<work>/transcript.json"
```
- 영어 영상이면 `--language en`. transcript.json은 word-level 타임스탬프 포함.

**A2 — 컨텍스트 브리프 (컷 판단 근거, 편집용 아님)**
transcript 전체를 읽고 채움(사용자 인자 우선): 주제 / 핵심_키워드 / 결론 / 전달_의도 / 도메인_용어집{오인식어:정정어}.

**A3 — 컷 판단 (LLM → EDL)**
브리프+transcript 근거로 **남길 구간** 판단. 5규칙 엄수:
1. 편집점은 사운드·자막 유무와 무관(무음=삭제 단순규칙 금지).
2. 말(자막)을 보고 문맥상 불필요한 곳만 컷 — 잡담·말더듬·의미 없는 반복.
3. 말 없는 화면 = b-roll/제품샷일 수 있으니 함부로 자르지 않음.
4. 같은 문장 반복 = NG 재촬영 → 마지막 깨끗한 테이크만 keep.
5. 확신 없으면 살린다.

출력 `<work>/edl_raw.json`: `{"mode":"cut","keep":[{"start":0.0,"end":5.2},...]}` (keep=남길 구간, 시간순·겹침 없이. 경계는 대략 — 다음 단계가 보정).

**A4 — 보정 + 검증**
```bash
python scripts/edl_tools.py snap --edl "<work>/edl_raw.json" --transcript "<work>/transcript.json" --output "<work>/edl.json" --pad 0.15 --min-gap 0.4
python scripts/edl_tools.py validate --edl "<work>/edl.json" --transcript "<work>/transcript.json"
```
validate FAIL(exit 1) → A3 재판단.

**A5 — 컷 렌더**
```bash
python scripts/video_editor.py cut --input "<입력영상>" --edl "<work>/edl.json" --output "<work>/cut.mp4"
```
점프컷 거슬리면 `--dissolve 0.3` 추가.

**A6 — 자막 생성 + 합성**
```bash
# 도메인_용어집을 {오인식어:정정어} JSON으로 <work>/glossary.json 저장(있으면)
python scripts/subtitle_tools.py build --transcript "<work>/transcript.json" --edl "<work>/edl.json" --output "<work>/subs.srt" --glossary "<work>/glossary.json"
python scripts/subtitle_tools.py burn --input "<work>/cut.mp4" --srt "<work>/subs.srt" --output "<원본폴더>/<원본이름>_movie.mp4"
```
끄고 켜는 자막은 `burn --soft`.

### B. 조립 모드 (여러 클립)

**B1 — 순서 결정**: 폴더면 파일명 정렬, 사용자 지정 시 그 순서.

**B2 — 규격 통일 + 이어붙이기**
```bash
python scripts/video_editor.py assemble --clips "<c1>" "<c2>" "<c3>" --output "<work>/assembled.mp4"
```
해상도/fps/코덱 + 라우드니스 자동 정규화. 컷 판단 없음.

**B3 — 자막 (조립본 전체)**
```bash
ffmpeg -y -i "<work>/assembled.mp4" -vn -ar 16000 -ac 1 "<work>/audio.wav"
python scripts/audio_transcriber.py "<work>/audio.wav" --language ko --model medium --json "<work>/transcript.json"
```
컷 없으므로 전체 keep EDL 생성: `{"mode":"cut","keep":[{"start":0.0,"end":<duration>}]}` → `<work>/edl.json`.
```bash
python scripts/subtitle_tools.py build --transcript "<work>/transcript.json" --edl "<work>/edl.json" --output "<work>/subs.srt" --glossary "<work>/glossary.json"
python scripts/subtitle_tools.py burn --input "<work>/assembled.mp4" --srt "<work>/subs.srt" --output "<원본폴더>/assembled_movie.mp4"
```

**Step 9 — 보고**
- 최종 산출물 경로.
- 컷 모드: 원본→컷 후 길이, 제거 구간 개수/유형 요약.
- 결과가 과/부족하면 브리프 보강 또는 EDL 수동 조정 후 A5부터 재실행(원본 안전).
