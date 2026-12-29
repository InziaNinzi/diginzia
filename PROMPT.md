# 빌드 프롬프트: DigInzia

> 이 문서는 사용자 요청을 정리해 만든 "구현용 프롬프트"이고, 이 프로젝트의 코드는 이 프롬프트를 그대로 따라 작성됐다.

## 역할
너는 Windows에서 동작하는 Python CLI 도구를 만드는 엔지니어다. DJ가 Soulseek에서 곡을 찾고, 받고, 확인하고, 장르 폴더에 넣고, Rekordbox에 넣는 수작업을 한 줄 명령으로 줄인다.

## 현재 수작업 흐름 (병목)
1. SoulseekQt 실행 → 곡 이름 검색
2. 결과에서 mp3 320kbps 파일을 눈으로 골라 다운로드 (`Downloads\<폴더>`에 저장됨)
3. 받은 파일이 원하던 곡이 맞는지 확인 (리믹스/에디트/라이브 버전 혼동)
4. `C:\Users\kimhy\Music\Music\<장르>\<세부장르>` 로 직접 분류해 옮김
   - 예: `ELECTRONIC\Techno`, `ELECTRONIC\House Disco Moombathon Bigroom`, `HIP HOP`, `KPOP`, `POP`
5. Rekordbox에 다시 드래그앤드롭, 시간순으로 정렬해 하나하나 배치

## 목표
```
diginzia get "Reform (IT) - Sick Bounce" -g techno
```
한 줄로 2~5단계를 끝낸다. 여러 곡은 텍스트 파일로 일괄 처리한다.

## 결정된 제약 (추천안 채택)
- **Soulseek 연동은 slskd** (오픈소스 헤드리스 클라이언트, REST API). SoulseekQt는 외부 API가 없어 GUI 자동화는 불안정하므로 쓰지 않는다. 같은 계정으로 SoulseekQt와 동시 접속은 불가 → 자동화용 계정을 따로 두거나 SoulseekQt를 끄고 사용.
- **포맷**: 기본은 mp3 + 320kbps만 허용. 설정으로 flac 허용 가능.
- **장르는 사람이 정한다**: `-g` 로 지정. 기존 폴더 이름에 퍼지 매칭(`techno` → `ELECTRONIC\Techno`). 자동 장르 추측은 하지 않는다(틀리면 정리 의미가 없음).
- **Rekordbox 연동은 rekordbox.xml**: Rekordbox 7의 `master.db`는 암호화돼 있고 직접 쓰면 라이브러리가 깨질 위험이 있다. 대신 `Music\Music` 폴더 구조를 그대로 본뜬 플레이리스트(파일 날짜순 정렬)를 담은 rekordbox.xml을 매번 갱신한다. Rekordbox에서는 XML 트리의 플레이리스트를 한 번 Import하면 된다.
- 비밀번호·API 키는 코드나 채팅에 남기지 않고 사용자가 설정 파일에 직접 입력한다.

## 기능 명세
### 1. 검색 (`slskd_client.py`)
- `POST /api/v0/searches` 로 검색, 완료될 때까지 폴링(기본 15초 타임아웃), `GET .../responses` 로 결과 수집.

### 2. 후보 점수화 (`scoring.py`) — 핵심
각 파일에 0~100점을 매긴다.
- **하드 필터**: 확장자/비트레이트 불일치, 잠긴 파일(`isLocked`), 너무 작은 파일(1MB 미만) 제외.
- **이름 일치도 (가중치 최대)**: 쿼리와 파일명(+상위 폴더명)을 정규화(소문자, 트랙 번호·확장자·특수문자 제거) 후 `rapidfuzz.token_set_ratio`.
- **버전 함정 감점**: `remix, edit, bootleg, vip, live, acapella, instrumental, extended, radio, dub, rework, flip, mashup, sped up, slowed, cover, karaoke` 중 쿼리에 없는 단어가 파일명에 있으면 큰 감점. 쿼리에 있는 단어가 파일에 없어도 감점.
- **길이 합의**: 후보들의 재생 길이 중앙값과 ±10초 이내면 가점(대다수가 가진 버전이 정답일 확률이 높음). 30초 이상 벗어나면 감점.
- **다운로드 가능성**: 빈 업로드 슬롯, 짧은 대기열, 빠른 업로드 속도에 소폭 가점.
### 3. 선택
- 1위 점수가 임계값(기본 80) 이상이고 2위와의 이름 점수 차이가 명확하면 자동 선택.
- 아니면 상위 5개를 표로 보여주고 번호 선택(`--auto` 면 1위 강제, 임계값 미만이면 건너뜀).
### 4. 다운로드
- `POST /api/v0/transfers/downloads/{username}` 후 상태 폴링. 실패/타임아웃 시 다음 후보로 최대 3회 재시도.
### 5. 다운로드 후 검증
- mutagen으로 실제 비트레이트·길이·태그 확인. 비트레이트가 기대치보다 낮거나(가짜 320) 길이가 검색 결과와 크게 다르면 경고 후 다음 후보.
### 6. 정리 (`organize.py`)
- 태그 기준 `Artist - Title.mp3` 로 이름 변경(태그 없으면 쿼리 사용), 금지문자 제거, 중복이면 ` (2)` 붙임.
- 대상: `<library_root>\<장르 폴더>`. 이동 후 파일 수정시각을 지금으로 맞춰 "시간순" 정렬에서 맨 뒤에 오게 한다.
- `history.jsonl` 에 쿼리·선택 파일·점수·최종 경로 기록.
### 7. Rekordbox XML (`rekordbox_xml.py`)
- `library_root` 전체를 스캔해 COLLECTION + 폴더 구조와 같은 PLAYLISTS(노드)를 생성. 각 플레이리스트는 파일 수정시각 오름차순.
- 추가로 `DigInzia 최근` 플레이리스트: 이 도구로 받은 곡을 받은 순서대로.
### 8. CLI (`cli.py`)
- `get "<query>" -g <genre> [--auto]`
- `batch <file.txt>` — 줄 형식: `genre | Artist - Title` (`#` 주석 허용)
- `genres` — 매칭 가능한 장르 폴더 목록
- `xml` — rekordbox.xml만 다시 생성
- `check` — slskd 연결/로그인 상태 확인

## 완료 기준
- slskd 없이도 점수화·장르 매칭·정리·XML 생성이 단위 테스트로 검증된다.
- 실제 다운로드는 slskd 실행 + 계정 입력 후 `diginzia check` → `diginzia get` 으로 확인한다.
