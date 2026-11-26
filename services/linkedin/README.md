# LinkedIn Profile Pipeline (Custo Zero / Free Tier + Worker 24/7)

Sistema modular em **Python + SQLAlchemy 2.0** para coletar, normalizar e armazenar perfis do LinkedIn em um banco de dados relacional + JSON organizado, com **fila persistente 24/7** e **trava rígida de custo zero** para o Free Tier do Apify (além de importador direto de arquivos `CSV`, `JSON` e `JSONL`).

---

## Principais Recursos

* **Banco de Dados Normalizado + JSON completo (`SQLite WAL` ou `PostgreSQL`)**:
  * `profiles`: dados principais, deduplicação por `public_id` e `linkedin_url`, cache de atualização e `raw_json` (`JSONB` no PostgreSQL).
  * `experiences`, `educations`, `skills`, `profile_skills`: tabelas relacionais indexadas para filtrar por empresa, cargo, cidade e habilidades.
  * `scrape_queue`: fila persistente com prioridade, retentativas com *backoff* exponencial e recuperação automática caso o PC reinicie.
  * `scrape_runs` e `daily_quota_usage`: histórico de execuções e controle local de uso.
* **Trava Dupla de Custo Zero (Free Tier Guard)**:
  1. **Limite local diário e mensal** (`MAX_PROFILES_PER_DAY` e `MAX_PROFILES_PER_MONTH`) para distribuir os créditos grátis ao longo do mês em modo conta-gotas.
  2. **Checagem remota antes de cada lote** em `GET /v2/users/me/limits` do Apify: se o uso mensal em USD atingir `FREE_TIER_MAX_MONTHLY_USD` (padrão `US$ 4,50` — abaixo dos `US$ 5,00` grátis), o worker **pausa automaticamente** sem gastar nada e só retoma quando o ciclo renovar.
* **Importador CSV / JSON / JSONL**: importa listas de URLs para a fila **ou** perfis já coletados (inclusive exportações do LinkedIn) direto para o banco.
* **Exportação Filtrada**: gera arquivos `.csv`, `.jsonl` ou `.xlsx` (Excel).

---

## Como Começar (Passo a Passo)

### 1. Inicializar o projeto e o banco

```powershell
cd linkedin_pipeline
python run.py init
```

Isso cria automaticamente o arquivo `.env` (se não existir) e o banco SQLite em `data/linkedin_profiles.db`.

### 2. Configurar sua conta gratuita do Apify (opcional para testes locais)

1. Crie uma conta gratuita em https://console.apify.com (sem precisar cadastrar cartão).
2. Copie seu **Personal API Token** em *Settings -> Integrations*.
3. Abra `.env` e preencha:
   ```ini
   APIFY_API_TOKEN=apify_api_seu_token_aqui
   APIFY_ACTOR_ID=dev_fusion/linkedin-profile-scraper
   FREE_TIER_MAX_MONTHLY_USD=4.50
   MAX_PROFILES_PER_DAY=35
   ```
4. Verifique sua cota antes de rodar:
   ```powershell
   python run.py quota
   ```

> **Dica de segurança:** no painel do Apify (*Settings -> Billing*), confirme que o *Max monthly usage* da sua conta gratuita está limitado ao valor do plano Free.

---

## Comandos Principais

### Adicionar URLs na fila 24/7
```powershell
# URLs diretas
python run.py enqueue https://www.linkedin.com/in/exemplo-1 https://br.linkedin.com/in/exemplo-2 --tags tech,sp

# A partir de um arquivo .txt (1 URL por linha) ou .csv
python run.py enqueue --file minhas_urls.txt --tags campanha-q1
```

### Importar perfis prontos (JSON, JSONL ou CSV) direto para o banco
```powershell
python run.py import-profiles meus_perfis.json --source dataset_publico --tags importados
```

### Rodar o Worker 24/7
```powershell
# Teste local sem gastar creditos (modo mock)
python run.py worker --once --provider mock

# Rodar 1 lote real no Apify
python run.py worker --once

# Deixar rodando 24/7 (ou clique duas vezes em iniciar_worker.bat)
python run.py worker
```

### Consultar, Pesquisar e Exportar
```powershell
# Ver estatisticas do banco, fila e cota
python run.py stats

# Buscar por cargo, empresa, cidade ou skill
python run.py search --skill Python --location Brasil --company Acme

# Exportar resultados filtrados para Excel, CSV ou JSONL
python run.py export exports/devs_python.xlsx --skill Python
python run.py export exports/todos.csv
python run.py export exports/completo.jsonl
```

---

## Migrando para PostgreSQL (Opcional)

Se no futuro quiser migrar do SQLite para PostgreSQL local via Docker:

```powershell
docker compose up -d
```

E troque apenas uma linha no `.env`:

```ini
DATABASE_URL=postgresql+psycopg://linkedin:linkedin@localhost:5432/linkedin_db
```
