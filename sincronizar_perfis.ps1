# Sincroniza os perfis do banco local (onde a conta roda) para o banco da VPS.
# Uso: .\sincronizar_perfis.ps1
$ErrorActionPreference = 'Stop'
$key = Join-Path $env:USERPROFILE '.ssh\vps_key'
$file = Join-Path $env:TEMP 'perfis-export.jsonl'

Write-Host '1/3 exportando perfis do banco local...'
python -m shared.export_profiles

Write-Host '2/3 enviando...'
scp -i $key -o BatchMode=yes (Join-Path (Get-Location) 'data\perfis-export.jsonl') root@62.84.182.179:/tmp/perfis-export.jsonl

Write-Host '3/3 importando na VPS (dedup por linkedin_url)...'
ssh -i $key -o BatchMode=yes root@62.84.182.179 "cd /opt/leadshub/services/linkedin && /opt/leadshub/.venv/bin/python run.py import-profiles /tmp/perfis-export.jsonl --source local_account | tail -6"

Write-Host 'sincronizado.'
