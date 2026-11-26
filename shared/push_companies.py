"""Envia as empresas do banco local para o banco da VPS.

A coleta do Maps roda aqui (precisa do IP residencial); o portal que o cliente vê
roda na VPS. Este módulo é a ponte: lê `companies` e faz POST idempotente em
`/api/ingest/companies`.

Uso:
    python -m shared.push_companies            # envia tudo (upsert por dedup_key)
    python -m shared.push_companies --dry-run  # só conta

Configuração no `.env` da raiz:
    LEADS_INGEST_URL=https://leadshub.yrvt.com.br
    LEADS_INGEST_KEY=<a mesma chave do app.env da VPS>
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.request

from sqlalchemy import select

from shared.db import SessionLocal, init_db, load_env
from shared.models import Company

FIELDS = (
    "place_id", "name", "category", "categories", "address", "phone", "emails",
    "website", "rating", "review_count", "lat", "lon", "socials", "maps_url",
    "job_id", "search_query", "source",
)
BATCH = 200


def company_payload(row: Company) -> dict:
    data = {"dedup_key": row.dedup_key}
    for field in FIELDS:
        data[field] = getattr(row, field)
    return data


def push(base_url: str, key: str, batch: int = BATCH, dry_run: bool = False) -> dict:
    base_url = base_url.rstrip("/")
    totals = {"sent": 0, "created": 0, "updated": 0, "skipped": 0}
    init_db()
    with SessionLocal() as session:
        rows = session.execute(select(Company).order_by(Company.id)).scalars().all()
    if dry_run:
        totals["sent"] = len(rows)
        return totals

    for start in range(0, len(rows), batch):
        chunk = [company_payload(row) for row in rows[start : start + batch]]
        request = urllib.request.Request(
            f"{base_url}/api/ingest/companies",
            data=json.dumps(chunk).encode(),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-API-Key": key,
                # Cloudflare bloqueia o User-Agent padrão do urllib (erro 1010).
                "User-Agent": "LeadsHub-Push/1.0",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                result = json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            raise SystemExit(f"falhou ({error.code}): {error.read()[:200]}")
        except urllib.error.URLError as error:
            raise SystemExit(f"sem conexão com {base_url}: {error.reason}")
        totals["sent"] += len(chunk)
        totals["created"] += result.get("created", 0)
        totals["updated"] += result.get("updated", 0)
        totals["skipped"] += result.get("skipped", 0)
    return totals


def main() -> int:
    load_env()
    parser = argparse.ArgumentParser(description="Envia empresas do banco local para a VPS")
    parser.add_argument("--url", default=os.environ.get("LEADS_INGEST_URL", ""))
    parser.add_argument("--key", default=os.environ.get("LEADS_INGEST_KEY", ""))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not args.url or not args.key:
        raise SystemExit("Configure LEADS_INGEST_URL e LEADS_INGEST_KEY no .env da raiz.")
    totals = push(args.url, args.key, dry_run=args.dry_run)
    print(
        f"enviadas={totals['sent']} novos={totals['created']} "
        f"atualizados={totals['updated']} ignorados={totals['skipped']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
