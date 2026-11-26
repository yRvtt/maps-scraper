# OperaÃ§Ã£o

## Portas

| ServiÃ§o | EndereÃ§o |
|---|---|
| Portal | `http://127.0.0.1:8090` |
| Motor do Maps | `http://localhost:8080` (`SCRAPER_PORT` em `services/maps/.env`) |
| LinkedIn (backend do Hub) | `http://127.0.0.1:8091` — o Hub já mostra tudo; este é o serviço por trás |

## Primeira vez

```bash
python -m app.main create-admin voce@exemplo.com sua-senha
python -m shared.import_maps
python -m app.main
```

## Coletar empresas (Maps)

```bash
python services/maps/scripts/engine.py status      # confirme que estÃ¡ no ar
python services/maps/scripts/scrape.py "advogados em Curitiba" --city "Curitiba, PR" --depth 5
python -m shared.import_maps
```

Ou clique em **Sincronizar Maps** na aba Clientes (roda o mesmo importador).

## Coletar pessoas (LinkedIn)

```bash
cd services/linkedin
python run.py web --port 8091     # painel interno: campanhas, fila e cotas
python run.py worker              # processa a fila (usa o provider do .env)
```

O painel grava no mesmo `data/leads.db`; a aba **Pessoas** do portal passa a mostrar os perfis.

Custo: o provider (Apify) cobra por perfil. Teto mensal em `services/linkedin/.env`
(`FREE_TIER_MAX_MONTHLY_USD`, `MAX_PROFILES_PER_DAY/MONTH`).

## Clientes

Aba **Clientes** (sÃ³ admin):

- **Criar acesso** â€” nome, e-mail, senha e dias.
- **+30 dias** â€” estende a partir da validade atual (ou de hoje, se jÃ¡ expirou).
- **Bloquear** â€” corta na hora, mesmo dentro do perÃ­odo pago.

Expirou: o cliente ainda entra e vÃª os dados, mas o **Exportar CSV** responde 403.

## Backup

```powershell
Copy-Item data\leads.db "data\leads-$(Get-Date -Format yyyyMMdd).db"
```

O banco Ã© SQLite em WAL: copie com o portal fechado, ou use `sqlite3 data/leads.db ".backup copia.db"`.

## Problemas comuns

| Sintoma | Causa provÃ¡vel | O que fazer |
|---|---|---|
| Portal abre e volta pro login | `data/.session-secret` recriado | FaÃ§a login de novo |
| "A base de pessoas ainda nÃ£o foi criada" | LinkedIn nunca rodou no `leads.db` | Rode `python -m shared.merge_linkedin` ou uma coleta |
| Sincronizar Maps importa 0 | CSVs jÃ¡ importados (mesmo tamanho) | Gerou job novo? O importador compara nome+tamanho |
| Motor do Maps nÃ£o sobe | Porta 8080 ocupada | `SCRAPER_PORT` em `services/maps/.env` |

## Produção (VPS)

| Item | Valor |
|---|---|
| URL | `https://leadshub.yrvt.com.br` (e `http://62.84.182.179` enquanto o DNS não aponta) |
| Código | `/opt/leadshub` na VPS `62.84.182.179` |
| Serviços | `leadshub-portal` (8090) e `leadshub-linkedin` (8091), ambos systemd |
| Banco de produção | `/opt/leadshub/data/leads.db` |
| Logs | `journalctl -u leadshub-portal -f` / `journalctl -u leadshub-linkedin -f` |

A coleta continua **aqui** (IP residencial para o Maps). Depois de coletar, publique o banco:

```powershell
.\publicar_vps.ps1
```

Ele faz snapshot consistente do SQLite, para os serviços da VPS, envia e sobe de novo.

O motor do Maps é local: na VPS a aba **Coletar Maps** responde "motor indisponível" — o resto (empresas, pessoas, clientes, LinkedIn) funciona igual.

## Envio automático das empresas do Maps para a VPS

A coleta do Maps roda aqui e o portal roda na VPS, então o dado precisa viajar.
O importador já publica sozinho quando o `.env` da raiz tem as duas chaves:

```text
LEADS_INGEST_URL=https://leadshub.yrvt.com.br
LEADS_INGEST_KEY=<a mesma do /opt/leadshub/app.env na VPS>
```

- `python -m shared.import_maps` ? importa o CSV e, no fim, envia tudo para a VPS (upsert por `dedup_key`).
- `python -m shared.push_companies` ? só o envio (use `--dry-run` para contar).
- `--no-push` no importador desliga o envio pontual.

Endpoint: `POST /api/ingest/companies` (header `X-API-Key`). Idempotente: rodar duas vezes atualiza, não duplica.
Na VPS a chave fica em `/opt/leadshub/app.env` (systemd `EnvironmentFile`), nunca no git.

## Conta do LinkedIn na VPS

O servidor não abre janela, então a conta entra por **cookie**, não por login manual:

1. No seu navegador logado: F12 ? Application ? Cookies ? `https://www.linkedin.com` ? copie o `li_at`.
2. Portal ? **APIs & Conexões** ? **"3. Conta do LinkedIn por cookie"** ? cole e salve.
3. A sessão fica em `/opt/leadshub/services/linkedin/data/linkedin_session.json`.

A coleta com a conta roda em **headless** (`ACCOUNT_HEADLESS=true`); o Playwright + Chromium estão instalados no venv da VPS.
O endpoint de login por navegador responde 503 de propósito em servidor sem tela.
Contas novas (com proxy) entram pelo mesmo caminho; o proxy por conta ainda não está implementado.
