"""Jogadores que, em princípio, não jogam: para a previsão de 1GV das 08:00, antes de haver onzes.

- Premier League: lista de lesionados, castigados e transferidos do Fantasy Premier League (a informação dos clubes).
- Outras ligas: página pública de lesionados e castigados do sportsgambler.com (também amarelos e data prevista de regresso),
  mais quem não esteve em nenhuma das últimas CONVOCATORIAS convocatórias na ESPN.
- Se a página falhar, usa-se só a ESPN: convocatórias e expulsos no último jogo.
Sem dados, ninguém é retirado. O onze oficial (onzes_1gv.py) é que decide."""
import html
import re

import pandas as pd

import marcador as mk

URL_FPL = "https://fantasy.premierleague.com/api/bootstrap-static/"
NOMES_FPL = {"Man Utd": "Manchester United", "Man City": "Manchester City", "Spurs": "Tottenham Hotspur",
             "Nott'm Forest": "Nottingham Forest", "Wolves": "Wolverhampton Wanderers"}
URL_LISTA = "https://www.sportsgambler.com/injuries/football/{}/"
LISTAS = {"por.1": "portugal-primeira-liga", "esp.1": "spain-la-liga", "ita.1": "italy-serie-a", "ger.1": "germany-bundesliga",
          "ger.2": "germany-2-bundesliga", "fra.1": "france-ligue-1", "ned.1": "netherlands-eredivisie", "tur.1": "turkey-super-lig",
          "bel.1": "belgium-first-division-a", "sco.1": "scottish-premiership", "eng.1": "england-premier-league", "eng.2": "england-championship"}
NOMES_LISTA = {"FC Cologne": "FC Koln", "Amed SFK": "Amedspor"}      # nome na ESPN -> nome na lista
CONVOCATORIAS = 2
HIPOTESE_MINIMA = 50        # % de hipótese de jogar (Fantasy): abaixo disto sai da previsão; daqui para cima fica como dúvida
# Regresso após paragem: quem ficou fora da convocatória PARAGEM ou mais jogos seguidos da liga vê a quota reduzida até voltar a ser
# titular 2 vezes. Medido na Premier 2026/27 (médios e avançados): depois de 5+ jogos fora, 11 titularidades com uns 66 minutos em vez
# de 80 e -7% de golos esperados; com 3+ jogos fora não há quebra. São poucos casos: rever o corte com mais dados.
PARAGEM = 5
CORTE_REGRESSO = {0: 0.10, 1: 0.10}      # titularidades desde que voltou -> corte na quota
JOGOS_REGRESSO = 12                      # jogos da liga para trás que se veem
_CACHE = {}


def _palavras(nome):
    return set(re.findall(r"\w+", mk.unicodedata.normalize("NFKD", str(nome).replace("ø", "o").replace("Ø", "O").replace("ł", "l"))
                          .encode("ascii", "ignore").decode().lower()))


def _mesmo(espn, fpl):
    """O jogador da ESPN é o do Fantasy? O nome da ESPN tem de caber no nome completo, ou ter o nome da camisola todo e o 1.º nome."""
    e, completo, curto = _palavras(espn), _palavras(f"{fpl['first_name']} {fpl['second_name']}"), _palavras(fpl["web_name"])
    if not e:
        return False
    return e <= completo or (len(e & completo) >= 2) or e == curto


def _motivo_fpl(x):
    n = x.get("news") or ""
    if x["status"] == "s" or "uspended" in n:
        return "castigado"
    if x["status"] in ("u", "n"):
        return "não disponível"
    m = re.search(r"Expected back (\d+) (\w+)", n)
    meses = dict(zip("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), range(1, 13)))
    return "lesão" + (f", volta a {int(m[1]):02d}/{meses[m[2][:3]]:02d}" if m and m[2][:3] in meses else "")


def _fpl(equipa, jogadores):
    if "fpl" not in _CACHE:
        _CACHE["fpl"] = mk.get_json(URL_FPL, tentativas=2)
    js = _CACHE["fpl"]
    if not js:
        return None
    nota, eq = max((mk.parecenca(NOMES_FPL.get(t["name"], t["name"]), equipa), t["id"]) for t in js["teams"])
    if nota < 0.85:
        return None
    lista = [x for x in js["elements"] if x["team"] == eq]
    out = {}
    for j in jogadores:
        c = [x for x in lista if _mesmo(j["nome"], x)]
        if len(c) != 1 or c[0]["status"] == "a":          # sem ligação segura ou disponível
            continue
        h = c[0].get("chance_of_playing_next_round")
        if c[0]["status"] == "d" and h is not None and h >= HIPOTESE_MINIMA:
            out[j["id"]] = ("duvida", f"{h}% de hipótese de jogar")
        else:
            out[j["id"]] = ("fora", _motivo_fpl(c[0]))
    return out


def _ler_lista(liga):
    """[(equipa, jogador, ícone, motivo, data de regresso)] da página de lesionados da liga, ou None se não der para ler."""
    if liga not in _CACHE:
        _CACHE[liga] = None
        r = mk.requests.get(URL_LISTA.format(LISTAS[liga]), headers=mk.CABECALHOS, timeout=20)
        if r.status_code == 200:
            txt = lambda c, b: html.unescape(re.sub(r"<[^>]+>", "", (re.search(rf'<span class="{c}[^"]*">(.*?)</span>', b, re.S) or ["", ""])[1])).strip()
            L = []
            for bloco in r.text.split('<div class="injury-block">')[1:]:
                eq = re.search(r'<h3 class="injuries-title"[^>]*>(.*?)</h3>', bloco, re.S)
                for linha in bloco.split('<div class="inj-row">')[1:]:
                    icone = re.search(r'class="inj-type ([\w-]*)', linha)
                    if eq and txt("inj-player", linha):
                        L.append((html.unescape(re.sub(r"<[^>]+>", "", eq[1])).strip(), txt("inj-player", linha), icone[1] if icone else "",
                                  txt("inj-info", linha), txt("inj-return h-sm", linha)))
            _CACHE[liga] = L or None
    return _CACHE[liga]


def _mesmo_nome(a, b):
    a, b = _palavras(a), _palavras(b)
    return bool(a and b) and (a <= b or b <= a or len(a & b) >= 2)


def _lista(liga, equipa, jogadores, antes, conv):
    """conv: o resultado das convocatórias. Quem está marcado com "?" mas foi à última convocatória fica só como dúvida."""
    L = _ler_lista(liga) if liga in LISTAS else None
    if not L:
        return None
    nota, eq = max((mk.parecenca(e, NOMES_LISTA.get(equipa, equipa)), e) for e in {x[0] for x in L})
    if nota < 0.85:                         # equipa sem ninguém na lista (ou com outro nome: fica no registo do workflow)
        print(f"AVISO: {equipa} não está na lista de lesionados de {liga}.")
        return {}
    out, dia = {}, f"{antes:%Y-%m-%d}"
    for e, nome, icone, info, volta in L:
        c = [j for j in jogadores if _mesmo_nome(nome, j["nome"])] if e == eq else []
        if len(c) != 1 or (re.fullmatch(r"\d{4}-\d\d-\d\d", volta) and volta < dia):
            continue
        castigo = re.search(r"yellow|red|suspen", info, re.I)
        data = f", volta a {volta[8:]}/{volta[5:7]}" if re.fullmatch(r"\d{4}-\d\d-\d\d", volta) else ""
        duvida = not castigo and (volta == dia or (icone == "injury-questionmark" and conv is not None and c[0]["id"] not in conv))
        out[c[0]["id"]] = ("duvida" if duvida else "fora", ("castigado" if castigo else "indisponível" if info in ("Other", "") else "lesão") + data)
    return out


def _ultimos_jogos(liga, equipa_id, antes, n=CONVOCATORIAS):
    js = mk.get_json(f"{mk.ESPN.format(liga=liga)}/teams/{equipa_id}/schedule", tentativas=2) or {}
    L = []
    for ev in js.get("events", []):
        try:
            if ev["competitions"][0]["status"]["type"]["completed"] and pd.Timestamp(ev["date"]) < antes:
                L.append((pd.Timestamp(ev["date"]), str(ev["id"])))
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    return sorted(L, reverse=True)[:n]


def _convocatorias(liga, equipa_id, jogadores, antes, com_expulsos=True):
    from marcadores_hoje import onze
    jogos = _ultimos_jogos(liga, equipa_id, antes)
    if not jogos:
        return None
    out = {}
    dia, id_ = jogos[0]
    for ev in mk.jogos_espn(liga, dia) if com_expulsos else []:
        if ev["id"] == id_:
            for d in ev["golos"]:
                if d.get("redCard"):
                    out.update({str(a.get("id")): ("fora", "expulso no último jogo") for a in d.get("athletesInvolved") or []})
    listas = [onze(liga, i).get(str(equipa_id), {}) for _, i in jogos]
    if len(listas) == CONVOCATORIAS and all(len(l) >= 14 for l in listas):        # só com as convocatórias completas
        for j in jogadores:
            if not any(j["id"] in l for l in listas):
                out.setdefault(j["id"], ("fora", f"fora das últimas {CONVOCATORIAS} convocatórias"))
            elif j["id"] not in listas[0]:
                out.setdefault(j["id"], ("duvida", "fora da última convocatória"))
    return out


def regresso(id_, listas):
    """listas: convocatórias {id: titular} do jogo mais recente para o mais antigo. (jogos seguidos fora em texto, titularidades desde
    que voltou) se o jogador vier de uma paragem; None se não vier ou se já tiver voltado a ser titular 2 vezes."""
    for i in range(len(listas) - PARAGEM + 1):
        if all(id_ not in l for l in listas[i:i + PARAGEM]):
            titular = sum(bool(l.get(id_)) for l in listas[:i])
            fora = next((str(k) for k, l in enumerate(listas[i:]) if id_ in l), f"{len(listas) - i} ou mais")
            return (fora, titular) if titular in CORTE_REGRESSO else None
    return None


def com_regressos(liga, equipa_id, jogadores, antes, quantos=4):
    """Os jogadores (já por ordem de quota), com a quota reduzida para quem volta de paragem, e de novo por ordem.
    Só vê os `quantos` primeiros. Nunca falha: sem dados devolve a lista como estava."""
    from concurrent.futures import ThreadPoolExecutor
    from marcadores_hoje import onze
    try:
        jogos = _ultimos_jogos(liga, equipa_id, antes, JOGOS_REGRESSO)
        with ThreadPoolExecutor(4) as ex:
            listas = [l for l in ex.map(lambda x: onze(liga, x[1]).get(str(equipa_id), {}), jogos) if len(l) >= 14]
        out = []
        for k, p in enumerate(jogadores):
            r = regresso(p["id"], listas) if k < quantos else None
            if r:
                fora, corte = r[0], CORTE_REGRESSO[r[1]]
                p = dict(p, quota=p["quota"] * (1 - corte), regresso=f"volta de paragem ({fora} jogos seguidos fora): -{corte:.0%}")
            out.append(p)
        return sorted(out, key=lambda x: -x["quota"])
    except Exception as ex:
        print(f"AVISO: não consegui ver os regressos de paragem ({type(ex).__name__}: {ex}).")
        return jogadores


def ausentes(liga, equipa_id, equipa, jogadores, antes):
    """{id do jogador: ("fora" | "duvida", motivo)}. Nunca falha: sem dados devolve {}."""
    try:
        r = _fpl(equipa, jogadores) if liga == "eng.1" else None
        if r is not None:
            return r
        conv = _convocatorias(liga, equipa_id, jogadores, antes, com_expulsos=False)
        try:
            r = _lista(liga, equipa, jogadores, antes, conv)
        except Exception as ex:
            print(f"AVISO: não consegui ler a lista de lesionados de {liga} ({type(ex).__name__}); uso só as convocatórias.")
        if r is None:                       # sem lista: ao menos os expulsos no último jogo
            conv = _convocatorias(liga, equipa_id, jogadores, antes)
        return {**(conv or {}), **(r or {})}
    except Exception as ex:
        print(f"AVISO: não consegui ver as ausências de {equipa} ({type(ex).__name__}: {ex}).")
        return {}
