# slsk-autodig

곡 이름 한 줄 → Soulseek 검색 → mp3 320 중 "그 곡"일 확률 최고 후보 선택 → 다운로드 → 진짜 320인지/맞는 곡인지 검증 → `Music\Music\<장르>` 로 이름 정리해 이동 → Rekordbox용 XML 갱신.

설계 의도와 점수 규칙은 [PROMPT.md](PROMPT.md).

## 1회 설정
1. **slskd 설치**: https://github.com/slskd/slskd/releases 에서 `slskd-*-win-x64.zip` 을 받아 `C:\Users\kimhy\slsk-autodig\slskd\` 에 압축 해제.
2. `slskd.example.yml` → `slskd-data\slskd.yml` 로 복사 후 Soulseek 계정과 API 키(아무 긴 랜덤 문자열) 입력.
   - 같은 계정으로 SoulseekQt 와 동시에 로그인할 수 없습니다. 자동화용 계정을 하나 더 만들거나, 쓸 때 SoulseekQt 를 끄세요.
3. `config.toml` 의 `api_key` 를 위와 같은 값으로.
4. slskd 실행 (창 하나 켜두기):
   ```powershell
   C:\Users\kimhy\slsk-autodig\slskd\slskd.exe --app-dir C:\Users\kimhy\slsk-autodig\slskd-data
   ```
5. 연결 확인: `.\autodig.cmd check`

## 화면으로 쓰기 (추천)
`autodig-ui.cmd` 더블클릭 → 브라우저에 http://127.0.0.1:5031 이 열립니다. slskd 가 꺼져 있으면 알아서 켭니다.
- 장르 칩을 고르고 노래 이름 입력 후 Enter. 여러 곡은 한 줄에 하나씩 붙여넣기.
- 진행 카드에서 검색/다운로드 % /확인 상태를 실시간으로 봅니다.
- 검색어가 짧거나 확신이 낮으면 카드가 노랗게 바뀌고 후보 목록이 뜹니다 → 맞는 줄 클릭.
- 받은 곡 목록: ▶ 바로 들어보기, 장르 드롭다운으로 폴더 옮기기, 📂 탐색기에서 보기.
- 받는 중에는 카드의 "취소"로 멈출 수 있습니다. ×로 지워도 다운로드가 멈춥니다.
- "다른 파일로 바꾸기"로 새 파일을 받으면 이전 파일은 휴지통으로 갑니다.
- 받거나 옮길 때마다 rekordbox.xml 이 자동 갱신됩니다.
- 켜져 있는 동안 공유기의 50300 포트를 UPnP 로 엽니다. 상단에 "포트 막힘"이 보이면 검색 결과가 적게 나옵니다.
- 끄려면 검은 cmd 창을 닫으세요.

## 터미널로 쓰기
```powershell
cd C:\Users\kimhy\slsk-autodig
.\autodig.cmd get "Reform (IT) - Sick Bounce" -g techno
.\autodig.cmd batch wants.txt          # 확신 낮은 곡은 표를 보여주고 번호를 물음
.\autodig.cmd batch wants.txt --auto   # 확신 낮은 곡은 건너뛰고 끝에 목록 출력
.\autodig.cmd genres                   # 쓸 수 있는 장르 이름
.\autodig.cmd xml                      # rekordbox.xml 만 다시 생성
```
`wants.txt` 예시:
```
# 장르 | 곡
techno | Reform (IT) - Sick Bounce
house  | Enur ft. Natasja - Calabria (BVRNOUT 2023 Rework)
kpop   | NewJeans - Supernatural
```

## Rekordbox 연결 (1회)
1. Rekordbox → 환경설정 → 고급 → 데이터베이스 → **rekordbox xml** 에 `C:\Users\kimhy\Music\Music\autodig_rekordbox.xml` 지정.
2. 환경설정 → 보기 → 레이아웃 → **rekordbox xml** 체크 → 왼쪽 트리에 나타남.
3. 새 곡을 받은 뒤: 트리의 `rekordbox xml` 에서 해당 장르 플레이리스트(또는 `autodig 최근`)를 우클릭 → **플레이리스트 가져오기**. 곡이 컬렉션에 추가되고 받은 시간순으로 정렬된 플레이리스트가 생깁니다. (XML 트리가 안 바뀌면 새로고침 아이콘 클릭)

Rekordbox 7의 `master.db` 에 직접 쓰는 방식은 라이브러리 손상 위험이 있어 쓰지 않았습니다.

## 저작권
Soulseek에서 받는 음원의 권리는 각자 확인하세요. 이 도구는 검색·정리 자동화만 합니다.
