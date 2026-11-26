# Arquitetura

## Decisões (e por que)

| Decisão | Escolha | Motivo |
|---|---|---|
| Bases | Duas tabelas: `companies` e `people` | Empresa e pessoa não são a mesma linha; uma tabela única daria dois significados a `name`, `about` e `status`. |
| Cruzamento | Separadas na v1 | Cruzar empresa→pessoa exige enriquecimento pago; cada base serve a um uso. |
| Maps → banco | Importação automática ao fim do job | O motor continua escrevendo um CSV por job; nada nele muda. |
| Motor do Maps | Intocado, dentro de `services/maps` | Mantém a licença AGPL-3.0 isolada do produto e o comportamento original testável. |
| Acesso | `tenant_id` + assinatura com data | Cobrança manual; expirou, o login continua e a exportação bloqueia. |
| Dados | Dataset compartilhado entre clientes | Você é quem coleta; o cliente só consulta. Separar por cliente é uma coluna, não uma reescrita. |
| Front | FastAPI + HTML/CSS/JS sem build | Já existia no pipeline do LinkedIn; não há requisito que justifique SPA. |
| Hospedagem | Tudo local (127.0.0.1) | Decisão do dono: sem VPS e sem proxy por enquanto. |

## Fluxo

```text
Maps:  engine (Chrome) -> .engine/data/<job>.csv -> shared/import_maps -> companies
LinkedIn: providers (Apify) -> services/linkedin -> profiles/experiences/... (mesmo leads.db)
Portal: app/main.py -> lê companies e profiles -> login/assinatura -> tela e CSV
```

## Banco (`data/leads.db`)

| Tabela | Origem | Papel |
|---|---|---|
| `companies` | Maps | `dedup_key` único (place_id → data_id → cid → nome+endereço) |
| `profiles`, `experiences`, `educations`, `skills`, `profile_skills` | LinkedIn | perfil e currículo |
| `scrape_queue`, `scrape_runs`, `daily_quota_usage`, `search_campaigns` | LinkedIn | fila, custo e campanhas |
| `tenants`, `users`, `subscriptions` | Portal | cliente, login e validade |
| `map_imports` | Portal | arquivos já importados (evita reler) |

## Segurança

- Senha com `scrypt`; sessão em cookie assinado (HMAC), `HttpOnly`, 7 dias.
- Segredo do cookie em `data/.session-secret` (fora do git).
- Único ponto que fala com o cliente é o portal; o motor do Maps nunca é exposto.
- `data/`, `.engine/`, `.env` fora do git — os leads são dado pessoal.

## Fora de escopo (v1)

Gateway de pagamento, proxy residencial, deploy em VPS, API pública, cruzamento
empresa↔pessoa, política de LGPD (decidido pelo dono), segundo worker.

## Interface �nica

O portal serve o mesmo front do painel do LinkedIn (pp/web/), com abas pr�prias para
Empresas, Coletar Maps e Clientes. Tudo que o front do LinkedIn pede em /api/* �
proxied pelo portal para 127.0.0.1:8091 com sess�o de admin � o cliente nunca fala
com o servi�o interno direto.
