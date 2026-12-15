# YT 다운로더 (중복 방지)

[![최신 버전](https://img.shields.io/github/v/release/goodmoo02/yt_download?label=%EC%B5%9C%EC%8B%A0%20%EB%B2%84%EC%A0%84)](https://github.com/goodmoo02/yt_download/releases/latest)

유튜브 영상·채널·재생목록과 X(트위터) 영상을 받는 Windows용 프로그램 + 브라우저 확장입니다.
**한 번 받은 영상은 다시 받지 않습니다.** 제목은 쓰지 않고, 영상 ID와 파일 내용(SHA-256)으로 확인합니다.

- 유튜브 썸네일이나 영상 위에 마우스를 올리면 **[⬇ 영상] [⬇ 채널 전체]** 버튼
- X 영상은 오른쪽 클릭 메뉴 맨 위에 **Download video** (한국어 X에서는 **동영상 다운로드**)
- 이미 받은 영상 썸네일에 **✓ 받음** 표시
- 프로그램, yt-dlp, 확장 프로그램 **자동 업데이트**

![유튜브: 마우스를 올린 썸네일에 다운로드 버튼, 이미 받은 영상에 ✓ 받음](docs/screenshots/youtube.png)

| 툴바 팝업 | X 영상 오른쪽 클릭 |
|:---:|:---:|
| <img src="docs/screenshots/popup.png" alt="팝업: 지금 페이지 받기, 진행 상황, 로그" width="380"> | <img src="docs/screenshots/x-menu.png" alt="X 영상 오른쪽 클릭 메뉴 맨 위의 동영상 다운로드" width="380"> |

## 설치

**준비물:** Windows 10/11, Brave·Chrome·Edge 중 하나

1. **[릴리스 페이지](https://github.com/goodmoo02/yt_download/releases/latest)** 의 Assets 에서 `YTDownloader-버전.zip` 받기 → 압축 풀기
   - 릴리스 페이지가 안 열리면: [저장소 zip 받기](https://github.com/goodmoo02/yt_download/archive/refs/heads/main.zip) (내용 같음)
2. 폴더 안의 **`install.bat`** 더블클릭
   - 필요한 것을 자동으로 설치합니다: 파이썬(없을 때만), yt-dlp, deno, ffmpeg
   - 프로그램은 `%LOCALAPPDATA%\YTDownloader` 에 설치되므로, 끝나면 압축 푼 폴더는 지워도 됩니다.
3. 브라우저에 확장 프로그램 추가 (한 번만)
   1. 주소창에 `brave://extensions` 입력 (크롬 `chrome://extensions`, 엣지 `edge://extensions`)
   2. 오른쪽 위 **개발자 모드** 켜기
   3. **압축해제된 확장 프로그램 로드** → `%LOCALAPPDATA%\YTDownloader\extension` 폴더 선택
      (설치 창이 이 폴더를 열어 주고, 경로도 클립보드에 복사해 둡니다)
   4. 브라우저를 완전히 껐다 켜기
4. 툴바의 퍼즐 조각 아이콘 → **YT 다운로더** 옆 핀을 눌러 고정하면 편합니다.

## 사용법

| 하고 싶은 것 | 방법 |
|---|---|
| 유튜브 영상 받기 | 썸네일/영상에 마우스 → **⬇ 영상** |
| 그 영상 채널의 영상 전부 받기 | 썸네일/영상에 마우스 → **⬇ 채널 전체** (이미 받은 건 건너뜀) |
| X(트위터) 영상 받기 | 영상 오른쪽 클릭 → **Download video** (한국어 X: **동영상 다운로드**) |
| 주소로 받기 | 툴바 아이콘(팝업) → 입력칸에 영상·채널·재생목록·X 게시물 주소 |
| 진행 상황 / 저장 폴더 | 팝업에서 확인, **폴더 열기** |
| 받은 기록 보기·수정, 기존 파일 등록 | 팝업 → **DB 보기/수정 · 기존 파일 매칭** |

- 저장 위치 기본값: `다운로드\YouTube` (팝업 → 옵션에서 변경)
- 저장 폴더 구조: `<저장 폴더>\<채널 이름>\제목 [영상ID].mp4`, X 영상은 `<저장 폴더>\<X 계정>\`
- PC 프로그램(GUI)도 있습니다: `%LOCALAPPDATA%\YTDownloader\run.bat`

![DB 보기/수정: 받은 영상 목록, 열 제목을 눌러 정렬, 더블클릭으로 수정](docs/screenshots/db.png)

<sub>스크린샷의 다운로드 기록과 경로는 예시 데이터입니다.</sub>

## 19세(나이 제한) 영상

**Firefox**에서 **성인 인증된 구글 계정**으로 유튜브에 로그인해 두면 받을 수 있습니다.

1. 팝업 → 옵션 → 쿠키: **firefox** 선택
2. **쿠키 확인**으로 로그인 상태를 봅니다. Firefox가 없거나 로그인이 안 돼 있으면 고치는 버튼이 나옵니다.

> 다른 사람의 쿠키(cookies.txt)를 받아 쓰지 마세요. 그 사람의 구글 계정 전체(메일, 드라이브 등)가 넘어가고, 계정이 잠길 수 있습니다.

## 업데이트

자동입니다. 프로그램은 6시간마다, yt-dlp는 하루에 한 번 확인합니다.
확장 프로그램도 할 일이 없을 때 스스로 다시 로드됩니다.
바로 확인하려면 팝업의 **업데이트 확인**을 누르세요.
버전별 변경 내역은 [릴리스 페이지](https://github.com/goodmoo02/yt_download/releases)에 있습니다.

유튜브 페이지에 "확장 프로그램이 다시 로드되었습니다"가 뜨면, 그 페이지만 새로고침하면 됩니다.

## 문제 해결

| 증상 | 해결 |
|---|---|
| 팝업에 "다운로더가 설치(등록)되지 않았습니다" | `install.bat` 다시 실행 → 브라우저 다시 시작 |
| 19세 영상이 안 받아짐 | 팝업 → 옵션 → **쿠키 확인** |
| 설치 폴더를 지웠거나 옮김 | zip을 다시 받아 `install.bat` 실행 |

`install.bat`은 다시 실행해도 됩니다. 설정과 받은 기록은 그대로 남습니다.

## 제거

1. `%LOCALAPPDATA%\YTDownloader\uninstall.bat` 실행
2. 브라우저 확장 프로그램 페이지에서 **YT 다운로더** 삭제
3. `%LOCALAPPDATA%\YTDownloader` 폴더 삭제

받은 영상과 기록(저장 폴더의 `downloads.db`)은 지워지지 않습니다.

## 중복 판단 방식

1. **영상 ID** — 유튜브 11자리 ID(X는 `x_<숫자>`)를 다운로드 **전에** DB에서 확인합니다. 어느 폴더에 받았든 하나의 DB로 확인합니다.
2. **파일 내용(SHA-256)** — 다운로드 **후** 내용이 완전히 같은 파일이 이미 있으면 새 파일을 지웁니다.

파일을 옮기거나 이름을 바꿔도 파일명에 `[영상ID]`가 남아 있으면 다음 다운로드 때 자동으로 경로를 다시 찾습니다.

## 주의

개인 용도로 만든 도구입니다. 영상의 저작권은 각 제작자에게 있고, 유튜브 이용약관은 허가 없는 다운로드를 금지합니다. 받은 영상을 다시 배포하지 마세요.

## 개발자용

```
py -3.13 release.py 1.4.0   # 버전 올리기(version.json + manifest.json) + 문법 검사 + dist\ zip 생성
git commit -am "..." && git push   # 설치한 PC들은 6시간 안에 자동 업데이트
py -3.13 release.py --publish --notes 변경사항.md   # GitHub 릴리스 페이지 만들고 zip 올리기
```

- 버전을 올리지 않은 push는 자동 업데이트되지 않습니다.
- `.git` 또는 `.dev`가 있는 폴더(개발 폴더)는 자동 업데이트로 덮어쓰지 않습니다.
- 구성: `yt_downloader.py`(다운로드 엔진·GUI·명령줄), `ytdl_host.py`(확장과 Native Messaging으로 통신), `extension/`(MV3 확장), `app_update.py`(자동 업데이트), `setup_app.py`(설치)
