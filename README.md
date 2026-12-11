# NewsPodcast — Dual-Track Android & AI/Tech Daily Podcast Generator

매일 국내외 AI·기술 및 안드로이드 개발 뉴스를 수집해 **2개의 독립된 한국어 2인 대담 팟캐스트**와 **RSS 2.0 피드**를 자동 생성하는 CLI 도구입니다.

## 두 가지 트랙 구성

1. **`android` (안드로이드 데일리 브리프)** — 기본 15~20분 (`target_minutes: 18`)
   - 소스: Android Developers Blog, Kotlin Blog, ProAndroidDev, `r/androiddev`, GeekNews/HN/테크 미디어 내 안드로이드·모바일 기사
   - 미보도 기사가 `min_articles: 4`건 이상 모였을 때만 에피소드를 생성하며, 미만일 경우 다음 실행을 위해 기사를 보존합니다.
2. **`ai-tech` (AI·테크 데일리 딥다이브)** — 기본 30~40분 (`target_minutes: 35`)
   - 소스: GeekNews (`news.hada.io`), Hacker News (상위 글 + 베스트 댓글), TechCrunch, The Verge, Ars Technica
   - 최근 26시간 내 기사를 바탕으로 매일 생성합니다.

---

## 빠른 시작

### 1. 환경 변수 설정
```bash
cp .env.example .env
# .env 파일에 GEMINI_API_KEY 입력
```

### 2. 뉴스 수집 및 라우팅 미리보기 (API 비용 없음)
```bash
uv run newspodcast collect --topic all
```

### 3. 팟캐스트 생성
```bash
# 두 트랙 모두 생성 (기본 Gemini 3.8 Flash + Gemini 3.8 Flash TTS)
uv run newspodcast generate --topic all

# 특정 트랙만 생성
uv run newspodcast generate --topic android
uv run newspodcast generate --topic ai-tech

# 저비용 Gemini Flash-Lite TTS 또는 무료 Edge-TTS 사용
uv run newspodcast generate --topic ai-tech --tts gemini-lite
uv run newspodcast generate --topic ai-tech --tts edge

# 단축 스모크 테스트 (약 3분 분량)
uv run newspodcast generate --topic ai-tech --target-minutes 3 --tts edge

# 중단된 지점부터 캐시 재사용하여 이어 실행
uv run newspodcast generate --topic all --resume

# 안드로이드 기사 수가 4건 미만이어도 강제 생성
uv run newspodcast generate --topic android --force
```

### 4. 팟캐스트 앱(Pocket Casts / Apple Podcasts) 구독하기
```bash
uv run newspodcast serve --port 8765
```
출력된 LAN 주소(`http://<내-맥-IP>:8765/feed-android.xml`, `feed-ai-tech.xml`, `feed.xml`)를 같은 Wi-Fi(또는 Tailscale)의 팟캐스트 앱에 URL 구독으로 추가하세요. HTTP Range(206) 요청을 지원해 탐색(Seek)이 정상 동작합니다.

### 5. macOS 매일 자동 실행 등록 (`launchd`)
```bash
uv run newspodcast install-schedule --hour 7 --minute 0 --topic all --tts gemini
# 바로 등록하려면 --install 플래그 추가
```

---

## GitHub Actions 자동 생성 & YouTube 팟캐스트 RSS 연동 가이드

내 맥을 켜두지 않아도 외부 **Google Apps Script**가 **주중(월~금) 새벽 2~3시(KST · 주말 휴무)** 에 GitHub Actions의 `workflow_dispatch`를 트리거해 자동으로 에피소드를 생성하고 **GitHub Releases(MP3)** 와 **GitHub Pages(RSS)** 에 올리며, **YouTube Studio가 RSS를 읽어 자동으로 YouTube(및 YouTube Music)에 업로드**하도록 구성할 수 있습니다. (GitHub Actions 내장 `schedule` cron의 지연 실행과 중복을 피하기 위해 외부 `workflow_dispatch` 트리거를 사용하며, 기본 음성은 NotebookLM 스타일 대화 + `Jori`/`Mako` 보이스의 `gemini-3.8-flash-tts`이고 무료 한도 초과 시 `gemini-lite` → `edge`로 자동 전환됩니다.)

### 1. GitHub 저장소 생성 및 푸시 (Public 권장)
무료 GitHub Pages 호스팅을 위해 **Public 저장소**로 생성하는 것을 권장합니다.
```bash
cd /Users/jiyoung/workspace/NewsPodcast
git init
git add .
git commit -m "feat: initial newspodcast dual-track generator"
git branch -M main
git remote add origin https://github.com/<내-아이디>/<저장소-이름>.git
git push -u origin main
```

### 2. GitHub Secrets 등록
저장소 **Settings → Secrets and variables → Actions → New repository secret** 에서 아래 2개를 추가하세요.
- `GEMINI_API_KEY`: Gemini API 키
- `PODCAST_OWNER_EMAIL`: 본인 이메일 주소 (YouTube Studio RSS 소유권 인증 메일 수신용 `<itunes:email>`)

*(참고: `<내-아이디>.github.io` 루트 사이트나 커스텀 도메인에 배포할 경우에만 Variables 탭에 `PODCAST_PAGES_URL`을 추가하세요. 일반 프로젝트 저장소는 기본값 `https://<내-아이디>.github.io/<저장소-이름>`이 자동 사용됩니다.)*

### 3. 첫 수동 실행 및 GitHub Pages 활성화
1. GitHub 저장소 **Actions** 탭 → **Daily Podcast Generator & YouTube RSS Publisher** → **Run workflow** 클릭 (테스트 시 `target_minutes: 3`, `tts: edge` 또는 기본값 그대로 실행 가능).
2. 완료되면 `gh-pages` 브랜치가 자동 생성됩니다.
3. **Settings → Pages → Source: Deploy from a branch → Branch: `gh-pages` / `(root)`** 로 저장하세요.
4. 잠시 후 아래 RSS 주소가 열립니다:
   - Android 편: `https://<내-아이디>.github.io/<저장소-이름>/feed-android.xml`
   - AI·테크 편: `https://<내-아이디>.github.io/<저장소-이름>/feed-ai-tech.xml`
   - 통합 피드: `https://<내-아이디>.github.io/<저장소-이름>/feed.xml`

### 4. YouTube Studio에 RSS 피드 등록 (최초 1회)
1. **YouTube Studio** → 우측 상단 **만들기(Create)** → **새 팟캐스트(New podcast)** → **RSS 피드 제출(Submit RSS feed)** 선택
2. 위 RSS URL(`feed-android.xml`, `feed-ai-tech.xml` 각각 별도 팟캐스트로 등록 권장)을 입력
3. `PODCAST_OWNER_EMAIL`로 온 6자리 인증 코드를 입력해 소유권 확인 완료
4. 이후 주중(월~금) 새벽 2~3시(KST, 주말 휴무) 외부 Google Apps Script가 `workflow_dispatch`로 GitHub Actions를 실행해 새 에피소드를 발행하면 YouTube가 자동으로 커버 이미지 + `00:00` 챕터 타임스탬프가 포함된 팟캐스트 영상을 채널에 업로드합니다.

---

## 생성 결과물 구조
- `output/episodes/<topic>/<YYYY-MM-DD>/episode.mp3` (`-16 LUFS` 정규화, 128kbps MP3 + ID3)
- `output/episodes/<topic>/<YYYY-MM-DD>/script.md` (전체 대화 대본)
- `output/episodes/<topic>/<YYYY-MM-DD>/script.html` (웹 대본 페이지 · YouTube 영상 설명란에 자동 링크)
- `output/episodes/<topic>/<YYYY-MM-DD>/transcript.txt` (YouTube Studio "타이밍 없이 업로드"용 순수 대본)
- `output/episodes/<topic>/<YYYY-MM-DD>/transcript.vtt` (WebVTT 자막 · RSS `<podcast:transcript>` 자동 연결)
- `output/episodes/<topic>/<YYYY-MM-DD>/shownotes.md` (챕터 타임스탬프 + 원문 링크)
- `output/feed-android.xml`, `output/feed-ai-tech.xml`, `output/feed.xml`
- `data/history.db` (기보도 기사 중복 방지 SQLite DB)
- `cache/<topic>/<YYYY-MM-DD>/` (단계별 체크포인트 및 TTS 청크 WAV 캐시)
