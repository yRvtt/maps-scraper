# Publica o banco local (onde você coleta) no portal da VPS e reinicia os serviços.
# Uso:  .\publicar_vps.ps1
$ErrorActionPreference = 'Stop'
$key = Join-Path $env:USERPROFILE '.ssh\vps_key'
$tmp = Join-Path $env:TEMP 'leads-publicar.db'

Write-Host '1/3 snapshot consistente do SQLite...'
python -c "import sqlite3; src=sqlite3.connect(r'data\leads.db'); dst=sqlite3.connect(r'$tmp'); src.backup(dst); dst.close(); src.close()"

Write-Host '2/3 parando serviços e enviando...'
ssh -i $key -o BatchMode=yes root@62.84.182.179 'systemctl stop leadshub-portal leadshub-linkedin'
scp -i $key -o BatchMode=yes $tmp root@62.84.182.179:/opt/leadshub/data/leads.db
Remove-Item $tmp -Force

Write-Host '3/3 subindo de novo...'
ssh -i $key -o BatchMode=yes root@62.84.182.179 'systemctl start leadshub-linkedin leadshub-portal && sleep 2 && systemctl is-active leadshub-portal leadshub-linkedin'

Write-Host 'publicado: https://leadshub.yrvt.com.br'
