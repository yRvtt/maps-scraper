# Leads Hub

Portal de leads que junta **duas coletas** num só banco e entrega para clientes com assinatura:

- **Empresas** — Google Maps (nome, telefone, e-mail, site, nota, redes sociais)
- **Pessoas** — LinkedIn (perfil, cargo, empresa, local)
- **Portal** — login, busca, filtros e exportação CSV; área de admin para criar/renovar/bloquear clientes

## Estrutura

```text
app/                 portal (FastAPI): login, empresas, pessoas, admin
  web/               interface (HTML/CSS/JS sem build)
services/
  maps/              kit do Google Maps v2.5.1 — motor INTOCADO (AGPL-3.0, ver LICENSE)
    engine/  scripts/  docs/  .engine/ (dados e jobs, fora do git)
  linkedin/          pipeline do LinkedIn (FastAPI + SQLAlchemy + providers)
shared/              banco único, modelos, importadores
data/                leads.db, exports e DB antigo do LinkedIn (fora do git)
docs/                ARQUITETURA.md e OPERACAO.md
```

## Rodar

```bash
python -m shared.import_maps          # CSVs do Maps -> data/leads.db
python -m app.main                    # portal em http://127.0.0.1:8090
```

Primeira vez, crie o admin:

```bash
python -m app.main create-admin voce@exemplo.com sua-senha
```

Coleta do Maps (inalterado):

```bash
python services/maps/scripts/engine.py start
python services/maps/scripts/scrape.py "dentistas em Curitiba" --city "Curitiba, PR" --depth 5
```

Depois de cada coleta, clique em **Sincronizar Maps** no portal ou rode `python -m shared.import_maps`.

## Testes

```bash
python -m shared.test_import_maps
python -m app.test_app
python services/maps/engine/test_engine.py     # 3 falhas conhecidas, anteriores a esta versão
```

## Licença

- `app/`, `shared/`, `services/linkedin/`: código seu, sem obrigação de publicar.
- `services/maps/`: **AGPL-3.0** (v2.5.1, acima da 2.3.2 que era MIT). Fica intocado e roda só na sua máquina; você não distribui o motor nem deixa o cliente operá-lo. Se um dia hospedar o motor para clientes usarem, leia `services/maps/COMMERCIAL.md` antes.
- Texto completo em [LICENSE](LICENSE), atribuições em `services/maps/CREDITS.md`.
