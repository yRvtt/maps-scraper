"""Preenche e-mail/telefone dos perfis usando o linkedin_scraper (Playwright async).

O pacote `linkedin_scraper` (Downloads/linkedin_project) abre o overlay de contato
do perfil, que só existe para sessão logada — é o único jeito de trazer e-mail.

Uso (roda na sua máquina, com sessão válida):
    python -m shared.enrich_contacts --limit 50
    python -m shared.enrich_contacts --limit 50 --session services/linkedin/data/linkedin_session.json

Sem sessão ele para com mensagem clara. Cada perfil custa uma navegação; o delay
padrão (45s) é o mesmo do worker para não chamar atenção.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from shared.db import REPO_ROOT, SessionLocal, init_db


def _pending(limit: int):
    """Perfis sem e-mail (o alvo do enriquecimento)."""
    from sqlalchemy import text

    with SessionLocal() as session:
        rows = session.execute(
            text(
                "select id, linkedin_url from profiles "
                "where (email is null or email = '') and linkedin_url like '%linkedin.com/in/%' "
                "order by id limit :limit"
            ),
            {"limit": limit},
        ).all()
    return [(row[0], row[1]) for row in rows]


def _save(profile_id: int, email: str | None, website: str | None, phones: list[str], about: str | None) -> None:
    from sqlalchemy import text

    raw = json.dumps({"phones": phones}, ensure_ascii=False) if phones else None
    sets = []
    params: dict = {"pid": profile_id}
    if email:
        sets.append("email = :email")
        params["email"] = email
    if website:
        sets.append("website = :website")
        params["website"] = website
    if about:
        sets.append("about = coalesce(about, :about)")
        params["about"] = about
    if raw:
        sets.append("raw_json = :raw_json")
        params["raw_json"] = raw
    if not sets:
        return
    with SessionLocal() as session:
        session.execute(text(f"update profiles set {', '.join(sets)} where id = :pid"), params)
        session.commit()


async def _run(limit: int, session_path: Path, delay: int) -> dict:
    try:
        from linkedin_scraper import BrowserManager, PersonScraper
    except Exception as error:  # noqa: BLE001
        raise SystemExit(f"linkedin_scraper não instalado: {error}")

    if not session_path.exists():
        raise SystemExit(
            f"Sessão não encontrada em {session_path}.\n"
            "Rode o login manual (painel → Conectar Conta) para gerar o session.json."
        )

    targets = _pending(limit)
    if not targets:
        return {"alvos": 0, "com_email": 0, "falhas": 0}

    found = failures = 0
    async with BrowserManager(headless=False) as browser:
        await browser.load_session(str(session_path))
        scraper = PersonScraper(browser.page)
        for index, (profile_id, url) in enumerate(targets, start=1):
            try:
                person = await scraper.scrape(url)
            except Exception as error:  # noqa: BLE001
                failures += 1
                print(f"[{index}/{len(targets)}] falhou: {str(error)[:80]}")
                continue
            emails = [c.value for c in person.contacts if "email" in (c.type or "").lower()]
            phones = [c.value for c in person.contacts if "phone" in (c.type or "").lower()]
            websites = [c.value for c in person.contacts if "websit" in (c.type or "").lower()]
            _save(profile_id, emails[0] if emails else None, websites[0] if websites else None, phones, person.about)
            found += bool(emails)
            print(f"[{index}/{len(targets)}] contatos={len(person.contacts)} email={'sim' if emails else 'não'}")
            if index < len(targets) and delay:
                await asyncio.sleep(delay)
    return {"alvos": len(targets), "com_email": found, "falhas": failures}


def main() -> int:
    parser = argparse.ArgumentParser(description="Preenche e-mail/telefone via linkedin_scraper")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--session", default=str(REPO_ROOT / "services" / "linkedin" / "data" / "linkedin_session.json"))
    parser.add_argument("--delay", type=int, default=45)
    args = parser.parse_args()
    init_db()
    result = asyncio.run(_run(args.limit, Path(args.session), args.delay))
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
