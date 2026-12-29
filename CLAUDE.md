# DigInzia

Soulseek(slskd)에서 곡을 찾아 받고, 월별 폴더(`26.12`)에 정리하고, rekordbox.xml을 만드는 개인용 Windows 도구. 다른 프로젝트와 관련 없는 독립 프로젝트다.

- 현황과 할 일: `ROADMAP.md` (기능을 끝내면 갱신). 받은 사람용 사용법: `README.md` (화면 문구가 바뀌면 함께 고침). 개발과 배포: `docs/개발.md`. 최초 명세: `PROMPT.md`.
- 테스트: `.\.venv\Scripts\python -m pytest -q`
- 화면 실행: `.\diginzia-ui.cmd` → http://127.0.0.1:5031 (slskd는 5030)

## 구조
- `diginzia/pipeline.py`: 한 곡 처리 엔진. CLI와 웹이 함께 쓰므로 다운로드 로직은 여기에만 둔다.
- `diginzia/scoring.py`: 검색어 정리, 후보 점수
- `diginzia/organize.py`: 파일 검사, 이름 정리, 이동
- `diginzia/rekordbox_db.py`: 받은 곡을 Rekordbox `master.db`에 추가 (백업, 확인, 되돌리기 포함)
- `diginzia/rekordbox_xml.py`: XML 생성
- `diginzia/slskd_client.py`: slskd REST API
- `diginzia/upnp.py`: 공유기에 slskd 수신 포트 열기 (1시간 임대, 켜져 있는 동안 갱신)
- `diginzia/app.py`: 검은 창 없이 켜는 시작점 (바탕화면 아이콘, 배포용 exe). `diginzia/setup.py`: 처음 설정 화면이 쓰는 저장 로직
- `release/build.ps1`: 배포용 `dist\diginzia.zip` 만들기
- `diginzia/server.py`, `diginzia/web/index.html`: 로컬 웹 화면

## 주의
- 배포본 시험은 `DIGINZIA_HOME`(설정 폴더), `DIGINZIA_PORT`, `DIGINZIA_NO_CONNECT=1`(Soulseek 로그인 안 함)로 한다. slskd는 PC에서 하나만 켜지므로 쓰던 DigInzia를 먼저 끈다.
- Rekordbox `master.db`는 `rekordbox_db.add_tracks`로만 쓴다. 곡과 플레이리스트를 더하기만 하고, 시험은 `[rekordbox] db_dir`에 사본을 지정해서 한다.
- `config.toml`과 `slskd-data/`에는 API 키와 Soulseek 비밀번호가 있다. 커밋하거나 출력하지 않는다.
- `C:\Users\kimhy\Music\Music`은 실제 음악 라이브러리다. 테스트는 임시 폴더에서 한다.
- Soulseek는 처음 보는 아이디로 로그인하면 계정을 새로 만든다. 예시 계정으로 slskd를 켜지 않는다.
- slskd의 HTTPS 기본 포트가 5031이라 DigInzia 화면과 겹친다. `slskd.yml`의 `web.https.disabled: true`를 유지한다.
- slskd 설정의 폴더 경로는 `C:\...` 형식이어야 한다. `C:/...`는 다운로드가 실패한다.
