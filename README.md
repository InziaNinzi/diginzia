# slsk-autodig

곡 이름 입력 → Soulseek 검색 → 들어보고 고르기 → `Music\Music\26.12` 같은 이번 달 폴더에 저장 → Rekordbox `Genre` 폴더의 `26.12` 플레이리스트에 자동 추가.

설계 의도와 점수 규칙은 [PROMPT.md](PROMPT.md).

## 다른 사람에게 주기
```powershell
powershell -ExecutionPolicy Bypass -File release\build.ps1
```
`dist\autodig.zip` 이 만들어집니다. 받은 사람은 압축을 풀고 `autodig.exe`를 켠 뒤 Soulseek 계정과 음악 폴더만 입력하면 됩니다. 설정은 그 사람의 `%LOCALAPPDATA%\autodig` 에 저장되고, 이 PC의 계정과 설정은 들어가지 않습니다.

slskd(AGPL)와 mutagen(GPL)이 들어 있어서 라이선스 파일과 autodig 소스(`source` 폴더)를 함께 넣습니다. 빼지 마세요.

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
바탕화면의 **autodig** 아이콘(또는 `autodig-ui.cmd`) 더블클릭 → 브라우저에 http://127.0.0.1:5031 이 열립니다. slskd 가 꺼져 있으면 알아서 켭니다. 이미 켜져 있으면 화면만 다시 엽니다. 아이콘으로 켜면 검은 창이 없습니다. 끄려면 화면의 **끄기**를 누릅니다. 화면을 닫고 30분 동안 하는 일이 없으면 저절로 꺼집니다.
- 노래 이름을 입력하고 Enter를 누르면 찾은 음원이 모두 나옵니다. 여러 곡은 한 줄에 하나씩 붙여넣습니다.
- 순서는 MP3 320(초록), 그 외 MP3(노랑, 128 등), 다른 형식(회색, WAV·FLAC 등)입니다. 회색도 받을 수 있습니다.
- 검색은 충분히 찾으면 일찍 끝납니다 (보통 2~6초, 응답이 없으면 8초). 원하는 파일이 없으면 **더 오래 찾아보기**를 누르세요.
- ▶ 를 누르면 임시 폴더에 받은 뒤 재생합니다. 받는 동안에는 재생할 수 없습니다. AIFF와 WMA는 재생되지 않습니다.
- "받기"를 누른 곡만 이번 달 폴더에 저장됩니다. 들어본 곡은 다시 받지 않습니다. 듣기만 한 파일은 목록에서 지우거나 다음에 켤 때 삭제됩니다.
- 받은 곡 목록: ▶ 바로 들어보기, 📂 탐색기에서 보기.
- 받는 중에는 카드의 "취소"로 멈출 수 있습니다. ×로 지워도 다운로드가 멈춥니다.
- "다른 파일로 바꾸기"로 새 파일을 받으면 이전 파일은 휴지통으로 갑니다. 새 파일은 원래 있던 폴더에 들어갑니다.
- 위쪽에 Rekordbox 추가 상태가 나옵니다. 받은 곡 목록에 "RB ✓"가 보이면 추가된 곡입니다.
- 켜져 있는 동안 공유기의 50300 포트를 UPnP 로 엽니다. 상단에 "포트 막힘"이 보이면 검색 결과가 적게 나옵니다.
- 끄려면 검은 cmd 창을 닫으세요.

## 터미널로 쓰기
```powershell
cd C:\Users\kimhy\slsk-autodig
.\autodig.cmd get "Reform (IT) - Sick Bounce"
.\autodig.cmd batch wants.txt          # 확신 낮은 곡은 표를 보여주고 번호를 물음
.\autodig.cmd batch wants.txt --auto   # 확신 낮은 곡은 건너뛰고 끝에 목록 출력
.\autodig.cmd xml                      # rekordbox.xml 만 다시 생성
```
`wants.txt` 예시:
```
# 한 줄에 한 곡
Reform (IT) - Sick Bounce
Enur ft. Natasja - Calabria (BVRNOUT 2023 Rework)
NewJeans - Supernatural
```

## Rekordbox 자동 추가
받은 곡은 컬렉션과 `Genre` 폴더 맨 위의 월별 플레이리스트(`26.12`)에 들어갑니다. 설정은 `config.toml`의 `[rekordbox]`에 있습니다.
- Rekordbox가 켜져 있으면 기다렸다가, 끈 뒤에 추가합니다. 그때 autodig가 꺼져 있었으면 다음에 켤 때 추가합니다.
- 추가하기 전에 라이브러리를 `rekordbox-backup`에 백업합니다(최근 10개). 추가한 뒤 기존 곡, 큐, 플레이리스트가 달라졌으면 백업으로 되돌립니다.
- 직접 되돌리려면 Rekordbox를 끄고 백업 폴더의 파일을 `%APPDATA%\Pioneer\rekordbox`에 덮어씁니다. 그 폴더에 `master.db-wal`과 `master.db-shm`이 남아 있으면 먼저 지웁니다.
- 새 곡은 분석 전 상태라 BPM과 파형이 없습니다. Rekordbox에서 곡을 선택하고 트랙 분석을 실행하세요.
- OGG, OPUS, WMA, AAC 파일은 폴더에만 저장됩니다.

자동 추가를 쓰지 않으면 `rekordbox xml`에 `C:\Users\kimhy\Music\Music\autodig_rekordbox.xml`을 지정해 플레이리스트를 가져올 수 있습니다.

## 저작권
Soulseek에서 받는 음원의 권리는 각자 확인하세요. 이 도구는 검색·정리 자동화만 합니다.
