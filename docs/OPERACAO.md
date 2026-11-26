# Operação

## Portas

| Serviço | Endereço |
|---|---|
| Portal | `http://127.0.0.1:8090` |
| Motor do Maps | `http://localhost:8080` (`SCRAPER_PORT` em `services/maps/.env`) |
| LinkedIn (backend do Hub) | `http://127.0.0.1:8091` � o Hub j� mostra tudo; este � o servi�o por tr�s |

## Primeira vez

```bash
python -m app.main create-admin voce@exemplo.com sua-senha
python -m shared.import_maps
python -m app.main
```

## Coletar empresas (Maps)

```bash
python services/maps/scripts/engine.py status      # confirme que está no ar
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

Aba **Clientes** (só admin):

- **Criar acesso** — nome, e-mail, senha e dias.
- **+30 dias** — estende a partir da validade atual (ou de hoje, se já expirou).
- **Bloquear** — corta na hora, mesmo dentro do período pago.

Expirou: o cliente ainda entra e vê os dados, mas o **Exportar CSV** responde 403.

## Backup

```powershell
Copy-Item data\leads.db "data\leads-$(Get-Date -Format yyyyMMdd).db"
```

O banco é SQLite em WAL: copie com o portal fechado, ou use `sqlite3 data/leads.db ".backup copia.db"`.

## Problemas comuns

| Sintoma | Causa provável | O que fazer |
|---|---|---|
| Portal abre e volta pro login | `data/.session-secret` recriado | Faça login de novo |
| "A base de pessoas ainda não foi criada" | LinkedIn nunca rodou no `leads.db` | Rode `python -m shared.merge_linkedin` ou uma coleta |
| Sincronizar Maps importa 0 | CSVs já importados (mesmo tamanho) | Gerou job novo? O importador compara nome+tamanho |
| Motor do Maps não sobe | Porta 8080 ocupada | `SCRAPER_PORT` em `services/maps/.env` |
