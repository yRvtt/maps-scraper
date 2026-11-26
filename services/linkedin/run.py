"""CLI entry point for the Zero-Cost 24/7 LinkedIn Profile Pipeline."""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
from pathlib import Path

from sqlalchemy import update
from tabulate import tabulate

from src.config import PROJECT_ROOT, load_settings
from src.database import Database
from src.discovery import run_campaign_discovery
from src.importer import import_profiles_from_file, import_urls_from_file
from src.models import ScrapeQueue
from src.providers import AccountProfileProvider, ProviderError, interactive_account_login
from src.repository import (
    create_campaign,
    enqueue_urls,
    export_profiles,
    get_daily_profiles_used,
    get_monthly_profiles_used,
    get_stats,
    search_profiles,
)
from src.worker import PipelineWorker, build_provider


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _open_db(settings) -> Database:
    db = Database(settings.resolved_database_url())
    db.create_tables()
    return db


def cmd_init(args: argparse.Namespace) -> int:
    env_file = PROJECT_ROOT / ".env"
    example_file = PROJECT_ROOT / ".env.example"
    if not env_file.exists() and example_file.exists():
        shutil.copyfile(example_file, env_file)
        print(f"[OK] Arquivo .env criado a partir de .env.example em: {env_file}")

    settings = load_settings(args.env)
    db = _open_db(settings)
    db.dispose()
    print(f"[OK] Banco de dados inicializado: {settings.resolved_database_url()}")
    return 0


def cmd_enqueue(args: argparse.Namespace) -> int:
    settings = load_settings(args.env)
    db = _open_db(settings)
    try:
        with db.session() as session:
            if args.file:
                summary = import_urls_from_file(
                    session,
                    args.file,
                    priority=args.priority,
                    tags=args.tags,
                    refresh_days=settings.profile_refresh_days,
                    force=args.force,
                )
            else:
                summary = enqueue_urls(
                    session,
                    args.urls,
                    priority=args.priority,
                    tags=args.tags,
                    refresh_days=settings.profile_refresh_days,
                    force=args.force,
                )
        print(
            tabulate(
                [
                    ["Adicionadas na fila", summary.added],
                    ["Reenfileiradas", summary.requeued],
                    ["Ja estavam na fila", summary.skipped_existing_queue],
                    ["Perfis recentes (cache TTL)", summary.skipped_fresh_profile],
                    ["URLs invalidas", summary.invalid],
                ],
                headers=["Resultado", "Qtd"],
                tablefmt="github",
            )
        )
        return 0
    finally:
        db.dispose()


def cmd_import_profiles(args: argparse.Namespace) -> int:
    settings = load_settings(args.env)
    db = _open_db(settings)
    try:
        with db.session() as session:
            summary = import_profiles_from_file(
                session,
                args.file,
                source=args.source,
                tags=args.tags,
            )
        print(
            tabulate(
                [
                    ["Perfis novos criados", summary.created],
                    ["Perfis existentes atualizados", summary.updated],
                    ["Registros invalidos/ignorados", summary.invalid],
                ],
                headers=["Importacao", "Qtd"],
                tablefmt="github",
            )
        )
        return 0
    finally:
        db.dispose()


def cmd_quota(args: argparse.Namespace) -> int:
    settings = load_settings(args.env)
    db = _open_db(settings)
    provider = build_provider(settings, override_name=args.provider, db=db)
    try:
        with db.session() as session:
            daily_used = get_daily_profiles_used(session, provider.name)
            monthly_used = get_monthly_profiles_used(session, provider.name)

        try:
            remote = provider.check_quota()
        except ProviderError as exc:
            print(f"[ERRO] Falha ao consultar cota remota: {exc}")
            return 1

        rows = [
            ["Provedor", provider.name],
            ["Pode coletar agora?", "SIM" if remote.can_spend else "NAO (PAUSADO)"],
            ["Motivo", remote.reason],
            ["Uso local hoje", f"{daily_used} / {settings.max_profiles_per_day} perfis"],
            ["Uso local no mes", f"{monthly_used} / {settings.max_profiles_per_month} perfis"],
            [
                "Uso mensal remoto (USD)",
                f"US$ {remote.monthly_used_usd:.4f}" if remote.monthly_used_usd is not None else "N/A",
            ],
            [
                "Limite da conta (USD)",
                f"US$ {remote.monthly_limit_usd:.2f}" if remote.monthly_limit_usd is not None else "N/A",
            ],
            [
                "Teto seguro configurado (USD)",
                f"US$ {remote.effective_cap_usd:.2f}" if remote.effective_cap_usd is not None else "N/A",
            ],
        ]
        print(tabulate(rows, headers=["Metrica", "Valor"], tablefmt="github"))
        return 0
    finally:
        if hasattr(provider, "close"):
            provider.close()
        db.dispose()


def cmd_worker(args: argparse.Namespace) -> int:
    settings = load_settings(args.env)
    _setup_logging(settings.log_level)
    db = _open_db(settings)
    provider = build_provider(settings, override_name=args.provider, db=db)
    worker = PipelineWorker(db, provider, settings)
    try:
        if args.once:
            res = worker.run_once()
            print(
                f"[Ciclo unico] status={res.status} | salvos={res.collected} | "
                f"falhas={res.failed} | custo=US$ {res.estimated_cost_usd:.4f} | {res.message}"
            )
            return 0
        worker.run_forever()
        return 0
    finally:
        if hasattr(provider, "close"):
            provider.close()
        db.dispose()


def cmd_stats(args: argparse.Namespace) -> int:
    settings = load_settings(args.env)
    db = _open_db(settings)
    try:
        provider_name = args.provider or settings.provider
        with db.session() as session:
            st = get_stats(session, provider=provider_name)

        print("\n=== Banco de Dados ===")
        print(
            tabulate(
                [
                    ["Perfis unicos", st["profiles"]],
                    ["Experiencias", st["experiences"]],
                    ["Formacoes academicas", st["educations"]],
                    ["Skills unicas", st["skills"]],
                    ["Lotes executados", st["runs_total"]],
                ],
                headers=["Tabela", "Total"],
                tablefmt="github",
            )
        )

        print("\n=== Fila 24/7 (scrape_queue) ===")
        q = st["queue"]
        print(
            tabulate(
                [
                    ["Pendentes", q["pending"]],
                    ["Em processamento", q["processing"]],
                    ["Concluidos", q["done"]],
                    ["Falhas permanentes", q["failed"]],
                ],
                headers=["Status", "Qtd"],
                tablefmt="github",
            )
        )

        print(f"\n=== Cota Local ({provider_name}) ===")
        u = st["usage"]
        print(
            tabulate(
                [
                    ["Coletados hoje", f"{u['today_profiles']} / {settings.max_profiles_per_day}"],
                    ["Coletados no mes", f"{u['month_profiles']} / {settings.max_profiles_per_month}"],
                ],
                headers=["Periodo", "Uso"],
                tablefmt="github",
            )
        )
        return 0
    finally:
        db.dispose()


def cmd_search(args: argparse.Namespace) -> int:
    settings = load_settings(args.env)
    db = _open_db(settings)
    try:
        with db.session() as session:
            profiles = search_profiles(
                session,
                query=args.q,
                company=args.company,
                role=args.role,
                location=args.location,
                skill=args.skill,
                tag=args.tag,
                limit=args.limit,
            )
            if not profiles:
                print("Nenhum perfil encontrado com esses filtros.")
                return 0
            rows = [
                [
                    p.id,
                    p.full_name or p.public_id,
                    (p.current_role or p.headline or "")[:40],
                    (p.current_company or "")[:28],
                    (p.location or "")[:25],
                    p.linkedin_url,
                ]
                for p in profiles
            ]
        print(
            tabulate(
                rows,
                headers=["ID", "Nome", "Cargo / Headline", "Empresa", "Local", "URL"],
                tablefmt="github",
            )
        )
        print(f"\nTotal exibido: {len(rows)}")
        return 0
    finally:
        db.dispose()


def cmd_export(args: argparse.Namespace) -> int:
    settings = load_settings(args.env)
    db = _open_db(settings)
    try:
        with db.session() as session:
            count = export_profiles(
                session,
                args.output,
                fmt=args.format,
                query=args.q,
                company=args.company,
                role=args.role,
                location=args.location,
                skill=args.skill,
                tag=args.tag,
                limit=args.limit,
            )
        print(f"[OK] {count} perfil(is) exportado(s) para: {Path(args.output).resolve()}")
        return 0
    finally:
        db.dispose()


def cmd_retry_failed(args: argparse.Namespace) -> int:
    settings = load_settings(args.env)
    db = _open_db(settings)
    try:
        with db.session() as session:
            res = session.execute(
                update(ScrapeQueue)
                .where(ScrapeQueue.status == "failed")
                .values(status="pending", attempts=0, next_retry_at=None, last_error=None)
            )
            count = res.rowcount or 0
        print(f"[OK] {count} item(ns) com falha devolvido(s) para a fila 'pending'.")
        return 0
    finally:
        db.dispose()


def cmd_account_login(args: argparse.Namespace) -> int:
    settings = load_settings(args.env)
    _setup_logging(settings.log_level)
    print("Abrindo navegador visivel para voce fazer login manualmente no LinkedIn...")
    path = interactive_account_login(settings, timeout_seconds=args.timeout)
    print(f"[OK] Sessao conectada e salva em: {path}")
    return 0


def cmd_account_logout(args: argparse.Namespace) -> int:
    settings = load_settings(args.env)
    prov = AccountProfileProvider(settings)
    if prov.clear_session():
        print("[OK] Sessao local da conta LinkedIn removida.")
    else:
        print("Nenhuma sessao salva encontrada.")
    return 0


def cmd_discover(args: argparse.Namespace) -> int:
    settings = load_settings(args.env)
    _setup_logging(settings.log_level)
    db = _open_db(settings)
    try:
        with db.session() as session:
            camp = create_campaign(
                session,
                keywords=args.keywords,
                location=args.location,
                extra_terms=args.extra,
                tags=args.tags,
                max_pages=args.pages,
            )
            camp_id = camp.id
        res = run_campaign_discovery(
            db,
            settings,
            provider_name=args.provider or settings.provider,
            campaign_id=camp_id,
            pages=args.pages,
        )
        if res:
            print(f"[OK] {res.message}")
        return 0
    finally:
        db.dispose()


def cmd_web(args: argparse.Namespace) -> int:
    import uvicorn
    from src.web_app import create_app

    app = create_app(env_file=args.env)
    print(f"[OK] Painel Web CRM disponivel em: http://{args.host}:{args.port}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run.py",
        description="LinkedIn Profile Pipeline (Custo Zero / Free Tier + Banco Organizado + Worker 24/7)",
    )
    parser.add_argument("--env", default=None, help="Caminho opcional para arquivo .env")
    sub = parser.add_subparsers(dest="command", required=False)

    p_init = sub.add_parser("init", help="Cria .env (se nao existir) e inicializa o banco de dados")
    p_init.set_defaults(func=cmd_init)

    p_enq = sub.add_parser("enqueue", help="Adiciona URLs do LinkedIn na fila persistente")
    p_enq.add_argument("urls", nargs="*", help="URLs ou slugs (/in/...) do LinkedIn")
    p_enq.add_argument("-f", "--file", help="Arquivo .txt ou .csv contendo URLs")
    p_enq.add_argument("--priority", type=int, default=100, help="Menor numero = maior prioridade (padrao: 100)")
    p_enq.add_argument("--tags", default=None, help="Tags separadas por virgula (ex: tech,sp)")
    p_enq.add_argument("--force", action="store_true", help="Ignora cache TTL e reenfileira mesmo perfis recentes")
    p_enq.set_defaults(func=cmd_enqueue)

    p_imp = sub.add_parser("import-profiles", help="Importa perfis prontos de .json, .jsonl ou .csv para o banco")
    p_imp.add_argument("file", help="Caminho do arquivo .json, .jsonl ou .csv")
    p_imp.add_argument("--source", default="file_import", help="Identificador da origem dos dados")
    p_imp.add_argument("--tags", default=None, help="Tags opcionais separadas por virgula")
    p_imp.set_defaults(func=cmd_import_profiles)

    p_quota = sub.add_parser("quota", help="Consulta a cota local e o saldo gratuito das APIs")
    p_quota.add_argument(
        "--provider",
        choices=["auto", "apify", "brightdata", "pdl", "scrapecreators", "enrichlayer", "account", "mock"],
        default=None,
    )
    p_quota.set_defaults(func=cmd_quota)

    p_work = sub.add_parser("worker", help="Inicia o worker 24/7 (ou executa 1 lote com --once)")
    p_work.add_argument("--once", action="store_true", help="Processa apenas 1 lote e encerra")
    p_work.add_argument(
        "--provider",
        choices=["auto", "apify", "brightdata", "pdl", "scrapecreators", "enrichlayer", "account", "mock"],
        default=None,
    )
    p_work.set_defaults(func=cmd_worker)

    p_stats = sub.add_parser("stats", help="Mostra metricas do banco, fila e cota")
    p_stats.add_argument(
        "--provider",
        choices=["auto", "apify", "brightdata", "pdl", "scrapecreators", "enrichlayer", "account", "mock"],
        default=None,
    )
    p_stats.set_defaults(func=cmd_stats)

    p_alogin = sub.add_parser("account-login", help="Abre navegador visivel para login manual da conta LinkedIn")
    p_alogin.add_argument("--timeout", type=int, default=300, help="Tempo maximo em segundos para concluir login")
    p_alogin.set_defaults(func=cmd_account_login)

    p_alogout = sub.add_parser("account-logout", help="Remove a sessao local salva da conta LinkedIn")
    p_alogout.set_defaults(func=cmd_account_logout)

    p_search = sub.add_parser("search", help="Pesquisa perfis no banco com filtros relacionais")
    p_search.add_argument("--q", default=None, help="Texto livre (nome, headline, cargo, empresa, sobre)")
    p_search.add_argument("--company", default=None, help="Filtro por empresa (atual ou anterior)")
    p_search.add_argument("--role", default=None, help="Filtro por cargo (atual ou anterior)")
    p_search.add_argument("--location", default=None, help="Filtro por cidade/pais")
    p_search.add_argument("--skill", default=None, help="Filtro por habilidade (ex: Python)")
    p_search.add_argument("--tag", default=None, help="Filtro por tag")
    p_search.add_argument("--limit", type=int, default=30, help="Maximo de resultados")
    p_search.set_defaults(func=cmd_search)

    p_exp = sub.add_parser("export", help="Exporta perfis filtrados para CSV, JSONL ou XLSX")
    p_exp.add_argument("output", help="Arquivo de saida (ex: exports/leads.xlsx)")
    p_exp.add_argument("--format", choices=["csv", "jsonl", "xlsx"], default=None)
    p_exp.add_argument("--q", default=None)
    p_exp.add_argument("--company", default=None)
    p_exp.add_argument("--role", default=None)
    p_exp.add_argument("--location", default=None)
    p_exp.add_argument("--skill", default=None)
    p_exp.add_argument("--tag", default=None)
    p_exp.add_argument("--limit", type=int, default=100000)
    p_exp.set_defaults(func=cmd_export)

    p_retry = sub.add_parser("retry-failed", help="Devolve itens com falha permanente para a fila")
    p_retry.set_defaults(func=cmd_retry_failed)

    p_disc = sub.add_parser("discover", help="Cria alvo de busca automatica e descobre URLs de perfis")
    p_disc.add_argument("keywords", help="Area, cargo ou palavra-chave (ex: 'Desenvolvedor Python')")
    p_disc.add_argument("--location", default=None, help="Cidade ou pais (ex: 'Sao Paulo')")
    p_disc.add_argument("--extra", default=None, help="Termos extras ou empresa")
    p_disc.add_argument("--tags", default=None, help="Tags para os perfis descobertos")
    p_disc.add_argument("--pages", type=int, default=2, help="Paginas de busca (padrao: 2)")
    p_disc.add_argument("--provider", choices=["apify", "account", "mock"], default=None)
    p_disc.set_defaults(func=cmd_discover)

    p_web = sub.add_parser("web", help="Abre o painel web CRM (FastAPI + UI Light Mode)")
    p_web.add_argument("--host", default="127.0.0.1", help="Host de bind (padrao: 127.0.0.1)")
    p_web.add_argument("--port", type=int, default=8090, help="Porta HTTP (padrao: 8090)")
    p_web.set_defaults(func=cmd_web)

    return parser


def interactive_menu(env_path: str | None = None) -> int:
    """Menu interativo exibido quando run.py e executado sem argumentos (ex: botao Run da IDE)."""
    env_args = ["--env", env_path] if env_path else []
    parser = build_parser()

    while True:
        print("\n" + "=" * 60)
        print("  LinkedIn Profile Pipeline - Menu Interativo (Custo Zero)")
        print("=" * 60)
        print("  [1] Abrir Painel Web CRM (http://127.0.0.1:8090)")
        print("  [2] Ver estatisticas do banco e fila (stats)")
        print("  [3] Adicionar URLs do LinkedIn na fila (enqueue)")
        print("  [4] Importar lista de URLs de arquivo .txt/.csv")
        print("  [5] Importar perfis prontos (.json / .jsonl / .csv)")
        print("  [6] Verificar cota gratuita do Apify (quota)")
        print("  [7] Testar 1 lote offline sem gastar creditos (mock)")
        print("  [8] Iniciar Worker 24/7 no terminal (Apify Free Tier)")
        print("  [9] Pesquisar perfis no banco (search)")
        print("  [10] Exportar perfis (Excel .xlsx / .csv / .jsonl)")
        print("  [0] Sair")
        print("=" * 60)

        try:
            choice = input("Escolha uma opcao: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nSaindo...")
            return 0

        if choice == "0":
            print("Ate mais!")
            return 0

        try:
            if choice == "1":
                args = parser.parse_args(env_args + ["web"])
                args.func(args)
            elif choice == "2":
                args = parser.parse_args(env_args + ["stats"])
                args.func(args)
            elif choice == "3":
                raw = input("Cole uma ou mais URLs (separadas por espaco): ").strip()
                if not raw:
                    print("Nenhuma URL informada.")
                    continue
                tags = input("Tags opcionais (Enter para pular): ").strip()
                cmd = env_args + ["enqueue"] + raw.split()
                if tags:
                    cmd += ["--tags", tags]
                args = parser.parse_args(cmd)
                args.func(args)
            elif choice == "4":
                fpath = input("Caminho do arquivo .txt ou .csv: ").strip().strip('"')
                if not fpath:
                    continue
                tags = input("Tags opcionais (Enter para pular): ").strip()
                cmd = env_args + ["enqueue", "--file", fpath]
                if tags:
                    cmd += ["--tags", tags]
                args = parser.parse_args(cmd)
                args.func(args)
            elif choice == "5":
                fpath = input("Caminho do arquivo .json, .jsonl ou .csv: ").strip().strip('"')
                if not fpath:
                    continue
                tags = input("Tags opcionais (Enter para pular): ").strip()
                cmd = env_args + ["import-profiles", fpath]
                if tags:
                    cmd += ["--tags", tags]
                args = parser.parse_args(cmd)
                args.func(args)
            elif choice == "6":
                args = parser.parse_args(env_args + ["quota"])
                args.func(args)
            elif choice == "7":
                args = parser.parse_args(env_args + ["worker", "--once", "--provider", "mock"])
                args.func(args)
            elif choice == "8":
                print("Iniciando Worker 24/7... Pressione Ctrl+C para voltar ao menu.")
                args = parser.parse_args(env_args + ["worker"])
                args.func(args)
            elif choice == "9":
                q = input("Texto livre (Enter para pular): ").strip()
                company = input("Empresa (Enter para pular): ").strip()
                skill = input("Skill (Enter para pular): ").strip()
                location = input("Local (Enter para pular): ").strip()
                cmd = env_args + ["search"]
                if q:
                    cmd += ["--q", q]
                if company:
                    cmd += ["--company", company]
                if skill:
                    cmd += ["--skill", skill]
                if location:
                    cmd += ["--location", location]
                args = parser.parse_args(cmd)
                args.func(args)
            elif choice == "10":
                out = input("Arquivo de saida (padrao: exports/perfis.xlsx): ").strip().strip('"') or "exports/perfis.xlsx"
                args = parser.parse_args(env_args + ["export", out])
                args.func(args)
            else:
                print("Opcao invalida. Digite um numero de 0 a 10.")
        except Exception as exc:
            print(f"[ERRO] {exc}")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        return interactive_menu(args.env)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
