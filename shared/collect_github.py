"""Coleta perfis de devs brasileiros pelo GitHub (fonte pública e gratuita).

Para cada usuário:
  - /users/{login}            -> nome, bio, empresa, local, blog, e-mail, seguidores
  - /users/{login}/social_accounts -> LinkedIn (quando o dev cadastrou)
  - /users/{login}/repos      -> linguagens dos repositórios viram skills

Grava no mesmo banco/estrutura da coleta do LinkedIn (source='github' quando não há
LinkedIn; source='github:linkedin' quando o perfil do LinkedIn foi descoberto).

Uso:
    python -m shared.collect_github --limit 200
    python -m shared.collect_github --limit 200 --token ghp_xxx

Sem token o GitHub limita a 60 requisições/hora (~20 perfis). Com token: 5.000/h.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections import Counter
from pathlib import Path

import httpx

from shared.db import REPO_ROOT

LINKEDIN_DIR = REPO_ROOT / "services" / "linkedin"
API = "https://api.github.com"

# Cada consulta do search devolve no máximo 1.000 resultados; variar a linguagem
# multiplica o alcance sem repetir gente.
LANGUAGES = (
    "python", "javascript", "typescript", "java", "go", "php", "c#", "c++",
    "ruby", "rust", "kotlin", "swift", "scala", "r", "sql", "shell",
)


class RateLimited(RuntimeError):
    pass


class GitHub:
    def __init__(self, token: str = "", pause: float = 0.0) -> None:
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "LeadsHub/1.0"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.client = httpx.Client(headers=headers, timeout=30)
        self.pause = pause

    def get(self, path: str, params: dict | None = None):
        response = self.client.get(API + path, params=params)
        if response.status_code in (403, 429):
            remaining = response.headers.get("x-ratelimit-remaining", "?")
            raise RateLimited(f"limite do GitHub atingido (restantes={remaining})")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        if self.pause:
            time.sleep(self.pause)
        return response.json()

    def close(self) -> None:
        self.client.close()


def _search_users(gh: GitHub, language: str, per_page: int = 100, max_pages: int = 10):
    for page in range(1, max_pages + 1):
        data = gh.get(
            "/search/users",
            {"q": f"location:Brazil language:{language} type:user", "per_page": per_page, "page": page},
        )
        items = (data or {}).get("items") or []
        if not items:
            return
        for item in items:
            yield item.get("login")


def _skills(gh: GitHub, login: str, top: int = 8) -> list[str]:
    repos = gh.get(f"/users/{login}/repos", {"per_page": 100, "sort": "pushed"}) or []
    counter = Counter()
    for repo in repos:
        language = repo.get("language")
        if language:
            counter[language] += 1
    return [name for name, _ in counter.most_common(top)]


def collect(limit: int, token: str = "", location: str = "Brazil") -> dict:
    sys.path.insert(0, str(LINKEDIN_DIR))
    from src.config import load_settings
    from src.database import Database
    from src.normalizer import NormalizedProfile, normalize_linkedin_url
    from src.repository import upsert_profile

    settings = load_settings()
    db = Database(settings.resolved_database_url())
    db.create_tables()

    gh = GitHub(token=token, pause=0.4 if not token else 0.0)
    seen: set[str] = set()
    created = updated = skipped = 0
    with_linkedin = 0
    try:
        for language in LANGUAGES:
            if created + updated >= limit:
                break
            try:
                logins = _search_users(gh, language)
                for login in logins:
                    if created + updated >= limit:
                        break
                    if not login or login.lower() in seen:
                        continue
                    seen.add(login.lower())
                    try:
                        user = gh.get(f"/users/{login}")
                        if not user:
                            skipped += 1
                            continue
                        socials = gh.get(f"/users/{login}/social_accounts") or []
                        linkedin_url = next(
                            (item.get("url", "") for item in socials if str(item.get("provider", "")).lower() == "linkedin"),
                            "",
                        )
                        skills = _skills(gh, login)
                        if not skills:
                            # skill � obrigat�ria no produto: sem linguagem, n�o entra
                            skipped += 1
                            continue
                    except RateLimited:
                        raise
                    except Exception:
                        skipped += 1
                        continue

                    if linkedin_url:
                        public_id, url = normalize_linkedin_url(linkedin_url)
                        source = "github:linkedin"
                        with_linkedin += 1
                    else:
                        public_id, url = login.lower(), f"https://github.com/{login}"
                        source = "github"
                    if not public_id:
                        skipped += 1
                        continue

                    profile = NormalizedProfile(
                        public_id=public_id,
                        linkedin_url=url,
                        full_name=user.get("name") or login,
                        headline=user.get("bio"),
                        about=None,
                        location=user.get("location") or location,
                        country=location,
                        current_company=(user.get("company") or "").strip("@ ").strip() or None,
                        email=user.get("email"),
                        website=user.get("blog") or None,
                        profile_pic_url=user.get("avatar_url"),
                        followers_count=user.get("followers"),
                        connections_count=None,
                        experiences=[],
                        educations=[],
                        skills=skills,
                        source=source,
                        tags=f"github,{language}",
                    )
                    try:
                        with db.session() as session:
                            _, is_new = upsert_profile(session, profile)
                        created += int(is_new)
                        updated += int(not is_new)
                    except Exception:
                        skipped += 1
            except RateLimited as error:
                print(f"[limite] {error} — parando em {created + updated} perfis")
                break
    finally:
        gh.close()

    return {
        "novos": created,
        "atualizados": updated,
        "ignorados": skipped,
        "com_linkedin": with_linkedin,
        "total": created + updated,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Coleta perfis de devs BR pelo GitHub")
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--token", default=os.environ.get("GITHUB_TOKEN", ""))
    parser.add_argument("--location", default="Brazil")
    args = parser.parse_args()
    print(collect(args.limit, args.token, args.location))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
