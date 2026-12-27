# 다른 사람에게 줄 dist\autodig.zip 을 만든다.  실행: powershell -File release\build.ps1
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot; Set-Location $root
$py = "$root\.venv\Scripts\python.exe"
$meta = 'mutagen','pyrekordbox','sqlcipher3-wheels','rapidfuzz','requests','Send2Trash','psutil','SQLAlchemy','numpy','certifi' | ForEach-Object { '--copy-metadata', $_ }
& $py -m PyInstaller --noconfirm --clean --onedir --windowed --name autodig --log-level WARN `
  --icon "$root\autodig\web\autodig.ico" --add-data "$root\autodig\web;autodig\web" `
  --collect-all sqlcipher3 --collect-data pyrekordbox $meta `
  --exclude-module tkinter --exclude-module pytest `
  --paths $root --distpath dist --workpath build --specpath build release\entry.py
if ($LASTEXITCODE) { throw 'PyInstaller 실패' }
$out = "$root\dist\autodig"
# 이 PC 의 설정이 섞이지 않게 넣을 파일만 골라서 복사한다
New-Item -ItemType Directory -Force "$out\slskd","$out\source" | Out-Null
Copy-Item slskd\slskd.exe,slskd\LICENSE "$out\slskd"
Copy-Item slskd\wwwroot,slskd\config,slskd\etc "$out\slskd" -Recurse
Copy-Item autodig,release "$out\source" -Recurse
Copy-Item requirements.txt "$out\source"
Get-ChildItem "$out\source" -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
Copy-Item (Get-ChildItem release -Filter *.txt).FullName $out
$zip = "$root\dist\autodig.zip"; if (Test-Path $zip) { Remove-Item $zip }
& "$env:SystemRoot\System32\tar.exe" -a -c -f $zip -C "$root\dist" autodig
if ($LASTEXITCODE) { throw '압축 실패' }
"{0:N0} MB  {1}" -f ((Get-Item $zip).Length / 1MB), $zip
