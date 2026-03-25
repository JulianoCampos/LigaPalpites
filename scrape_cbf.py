import csv
import json
import os
import re
import time
from datetime import datetime
from typing import Any

import requests
from bs4 import BeautifulSoup
from requests import Response
from requests.exceptions import SSLError


PAGE_URL = "https://www.cbf.com.br/futebol-brasileiro/tabelas/campeonato-brasileiro/serie-a/2026"
API_BASE_URL = "https://gweb.cbf.com.br/api/site/v1"
CSV_FILE = "dados_site.csv"
API_TOKEN = "Bearer Cbf@2022!"
REQUEST_DELAY_SECONDS = 1.5
RETRY_WAIT_SECONDS = (5, 10, 20, 30)
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/123.0.0.0 Safari/537.36"
    )
}


def get_verify_setting() -> bool | str:
    ca_bundle = os.getenv("CBF_CA_BUNDLE", "").strip()
    if ca_bundle:
        return ca_bundle

    disable_verify = os.getenv("CBF_DISABLE_SSL_VERIFY", "").strip().lower()
    if disable_verify in {"1", "true", "yes", "sim"}:
        return False

    return True


def build_session() -> tuple[requests.Session, bool | str]:
    session = requests.Session()
    session.trust_env = False
    return session, get_verify_setting()


def request_text(session: requests.Session, url: str, verify: bool | str) -> str:
    try:
        response = session.get(url, headers=HEADERS, timeout=30, verify=verify)
    except SSLError:
        if verify is False:
            raise

        print(
            "Aviso: falha na verificacao SSL. Tentando novamente com verify=False. "
            "Se preferir, defina CBF_CA_BUNDLE com o caminho do certificado da sua empresa."
        )
        requests.packages.urllib3.disable_warnings()  # type: ignore[attr-defined]
        response = session.get(url, headers=HEADERS, timeout=30, verify=False)

    response.raise_for_status()
    return response.text


def fetch_page_html(session: requests.Session, verify: bool | str) -> str:
    return request_text(session, PAGE_URL, verify)


def extract_competition_info(html: str) -> dict[str, str]:
    match = re.search(
        r'\\"competitionId\\":\\"(?P<competition_id>\d+)\\".*?\\"fase_id\\":\\"(?P<fase_id>\d+)\\".*?\\"rodadas_qtd\\":\\"(?P<rodadas_qtd>\d+)\\"',
        html,
    )
    if not match:
        raise RuntimeError("Nao foi possivel localizar os identificadores da competicao na pagina.")

    return match.groupdict()


def extract_rounds(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    select = soup.find("select", attrs={"name": "rounds"})
    if not select:
        raise RuntimeError("Nao foi possivel localizar a lista de rodadas na pagina.")

    rounds = [option.get("value", "").strip() for option in select.find_all("option")]
    return [round_id for round_id in rounds if round_id]


def build_all_rounds(total_rounds: str) -> list[str]:
    return [str(round_number) for round_number in range(1, int(total_rounds) + 1)]


def normalize_team_name(name: Any) -> str:
    if not isinstance(name, str):
        return ""

    cleaned_name = re.sub(r"\bSAF\b", "", name, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned_name).strip()


def fetch_round_games(
    session: requests.Session,
    verify: bool | str,
    competition_id: str,
    fase_id: str,
    round_id: str,
) -> dict[str, Any] | None:
    url = f"{API_BASE_URL}/jogos/campeonato/{competition_id}/rodada/{round_id}/fase/{fase_id}"
    headers = {**HEADERS, "Authorization": API_TOKEN}
    response: Response | None = None

    for attempt, wait_seconds in enumerate(RETRY_WAIT_SECONDS):
        try:
            response = session.get(url, headers=headers, timeout=30, verify=verify)
        except SSLError:
            if verify is False:
                raise
            requests.packages.urllib3.disable_warnings()  # type: ignore[attr-defined]
            response = session.get(url, headers=headers, timeout=30, verify=False)

        if response.status_code != 429:
            break

        print(f"Rodada {round_id}: API respondeu 429. Aguardando {wait_seconds}s para tentar novamente.")
        time.sleep(wait_seconds)

    if response is None:
        raise RuntimeError(f"Falha ao consultar a rodada {round_id}.")

    if response.status_code == 429:
        print(f"Rodada {round_id}: limite de requisicoes persistente. Rodada ignorada.")
        return None

    response.raise_for_status()
    return json.loads(response.content)


def flatten_game(game: dict[str, Any]) -> dict[str, Any]:
    mandante = game.get("mandante", {})
    visitante = game.get("visitante", {})
    local = game.get("local", "")
    campeonato = game.get("campeonato", "")
    mandante_nome = normalize_team_name(mandante.get("nome", ""))
    visitante_nome = normalize_team_name(visitante.get("nome", ""))

    estadio = ""
    cidade = ""
    uf = ""
    if isinstance(local, str):
        parts = [part.strip() for part in local.split(" - ") if part.strip()]
        if parts:
            estadio = parts[0]
        if len(parts) >= 2:
            cidade = parts[1]
        if len(parts) >= 3:
            uf = parts[2]

    return {
        "id_jogo": game.get("id_jogo", ""),
        "num_jogo": game.get("num_jogo", ""),
        "rodada": game.get("rodada", ""),
        "grupo": game.get("grupo", ""),
        "data": game.get("data", ""),
        "hora": game.get("hora", ""),
        "campeonato": campeonato if isinstance(campeonato, str) else "",
        "local": local,
        "estadio": estadio,
        "cidade": cidade,
        "uf": uf,
        "mandante_id": mandante.get("id", ""),
        "mandante_nome": mandante_nome,
        "mandante_gols": mandante.get("gols", ""),
        "mandante_penaltis": mandante.get("panaltis", ""),
        "mandante_escudo": mandante.get("url_escudo", ""),
        "visitante_id": visitante.get("id", ""),
        "visitante_nome": visitante_nome,
        "visitante_gols": visitante.get("gols", ""),
        "visitante_penaltis": visitante.get("panaltis", ""),
        "visitante_escudo": visitante.get("url_escudo", ""),
        "penalidades": json.dumps(game.get("penalidades", {}), ensure_ascii=False),
        "arbitros": json.dumps(game.get("arbitros", []), ensure_ascii=False),
        "documentos": json.dumps(game.get("documentos", []), ensure_ascii=False),
        "raw_json": json.dumps(game, ensure_ascii=False),
    }


def collect_all_games(
    session: requests.Session,
    verify: bool | str,
    competition_id: str,
    fase_id: str,
    rounds: list[str],
) -> tuple[list[dict[str, Any]], list[str], list[str], list[str]]:
    rows: list[dict[str, Any]] = []
    rounds_with_games: list[str] = []
    empty_rounds: list[str] = []
    skipped_rounds: list[str] = []

    for round_id in rounds:
        payload = fetch_round_games(session, verify, competition_id, fase_id, round_id)
        time.sleep(REQUEST_DELAY_SECONDS)
        if payload is None:
            skipped_rounds.append(round_id)
            continue

        round_total = 0
        for group in payload.get("jogos", []):
            for game in group.get("jogo", []):
                rows.append(flatten_game(game))
                round_total += 1

        if round_total:
            rounds_with_games.append(round_id)
        else:
            empty_rounds.append(round_id)

    return rows, rounds_with_games, empty_rounds, skipped_rounds


def save_to_csv(rows: list[dict[str, Any]], output_file: str) -> str:
    if not rows:
        raise RuntimeError("Nenhum jogo foi encontrado para salvar no CSV.")

    try:
        with open(output_file, "w", newline="", encoding="utf-8-sig") as csvfile:
            writer = csv.DictWriter(csvfile, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        return output_file
    except PermissionError:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        fallback_file = f"dados_site_{timestamp}.csv"
        with open(fallback_file, "w", newline="", encoding="utf-8-sig") as csvfile:
            writer = csv.DictWriter(csvfile, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        print(
            f"Aviso: {output_file} esta em uso. Os dados foram salvos em {fallback_file}."
        )
        return fallback_file


def main() -> None:
    session, verify = build_session()
    html = fetch_page_html(session, verify)
    competition_info = extract_competition_info(html)
    available_rounds = extract_rounds(html)
    all_rounds = build_all_rounds(competition_info["rodadas_qtd"])
    rows, rounds_with_games, empty_rounds, skipped_rounds = collect_all_games(
        session,
        verify,
        competition_info["competition_id"],
        competition_info["fase_id"],
        all_rounds,
    )
    saved_file = save_to_csv(rows, CSV_FILE)
    print(f"{len(rows)} jogos salvos em {saved_file}")
    print(f"Rodadas encontradas no seletor da pagina: {', '.join(available_rounds)}")
    print(f"Rodadas com jogos retornados pela API: {', '.join(rounds_with_games)}")
    if empty_rounds:
        print(f"Rodadas sem jogos retornados pela API: {', '.join(empty_rounds)}")
    if skipped_rounds:
        print(f"Rodadas ignoradas por limite da API: {', '.join(skipped_rounds)}")


if __name__ == "__main__":
    main()
