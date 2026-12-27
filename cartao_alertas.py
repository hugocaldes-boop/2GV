#!/usr/bin/env python3
"""
Cartão de alertas 2GV em imagem (PNG) para o Telegram.

O alertas_futebol.py prepara os dados de cada jogo e chama gerar_paginas(); isto desenha a imagem com HTML + o Chrome
(já instalado nos servidores do GitHub Actions) e devolve os PNG. As fontes (Orbitron e Rajdhani, licença livre) vão
embutidas em cartao_fontes.py, por isso a imagem sai igual em qualquer máquina. Os emblemas das equipas vêm da ESPN; se
não houver emblema, desenha-se um círculo com a sigla.

Teste sem Telegram:  python cartao_alertas.py --demo     (gera demo_alertas.png)
"""
import base64
import html
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from functools import lru_cache

from competicoes import SLUGS_TACAS

LARGURA = 1121                  # px (a imagem sai com o dobro, por causa do device-scale-factor)
JOGOS_POR_PAGINA = 10
ESCALA = 2
LIGAS_ESPN = {"E0": "eng.1", "SP1": "esp.1", "D1": "ger.1", "D2": "ger.2", "I1": "ita.1", "F1": "fra.1",
              "N1": "ned.1", "P1": "por.1", "B1": "bel.1", "SC0": "sco.1", "T1": "tur.1", "G1": "gre.1", **SLUGS_TACAS}
ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer/{liga}/scoreboard?dates={dia}"
CABECALHOS = {"User-Agent": "Mozilla/5.0 (alertas-futebol; uso pessoal)"}
DIAS_SEMANA = ["SEGUNDA", "TERÇA", "QUARTA", "QUINTA", "SEXTA", "SÁBADO", "DOMINGO"]
# nomes do football-data.co.uk (normalizados) -> nome na ESPN (normalizado); só os que a comparação automática falha
ALIAS = {
    "man city": "manchester city", "man united": "manchester united", "nott m forest": "nottingham forest",
    "wolves": "wolverhampton wanderers", "ath madrid": "atletico madrid", "ath bilbao": "athletic club",
    "sociedad": "real sociedad", "vallecano": "rayo vallecano", "betis": "real betis", "celta": "celta vigo",
    "espanol": "espanyol", "santander": "racing santander", "ein frankfurt": "eintracht frankfurt",
    "m gladbach": "borussia monchengladbach", "dortmund": "borussia dortmund", "leverkusen": "bayer leverkusen",
    "fc koln": "koln", "paris sg": "paris saint germain", "st etienne": "saint etienne", "inter": "internazionale",
    "verona": "hellas verona", "rennes": "stade rennais", "la coruna": "deportivo", "sp lisbon": "sporting", "sp braga": "braga", "guimaraes": "vitoria guimaraes",
    "for sittard": "fortuna sittard", "nijmegen": "nec", "psv eindhoven": "psv", "az alkmaar": "az",
    "st gilloise": "union saint gilloise", "buyuksehyr": "istanbul basaksehir", "bayern munich": "bayern munich",
    "hannover": "hannover 96", "kaiserslautern": "kaiserslautern", "braunschweig": "eintracht braunschweig",
}
RUIDO = {"fc", "cf", "afc", "sc", "ac", "as", "ssc", "rc", "cd", "ud", "sv", "fk", "sk", "vfb", "vfl", "tsg", "fsv",
         "rcd", "sd", "ca", "club", "de", "us", "ogc", "aj", "1", "cp", "sad", "bc", "if", "bk", "calcio"}


# ------------------------------ números ------------------------------
def pc(x, d=1):
    return f"{100 * x:.{d}f}%".replace(".", ",")


def nr(x, d=2):
    return f"{x:.{d}f}".replace(".", ",")


@lru_cache(maxsize=None)
def _mais2(lc, lf, nmax=16):
    """(P(casa chega a +2), P(fora chega a +2)) com golos a ritmo constante (Poisson) e ordem aleatória."""
    tot = lc + lf
    if tot <= 0:
        return 0.0, 0.0
    q = lc / tot
    dist = {(0, 0, 0): 1.0}                       # (diferença, casa já esteve a +2, fora já esteve a +2)
    pn, a, b = math.exp(-tot), 0.0, 0.0
    for n in range(nmax + 1):
        if n > 0:
            pn *= tot / n
        a += pn * sum(p for (d, c_, f_), p in dist.items() if c_)
        b += pn * sum(p for (d, c_, f_), p in dist.items() if f_)
        nd = {}
        for (d, c_, f_), p in dist.items():
            for dd, pp in ((1, q), (-1, 1 - q)):
                d2 = d + dd
                key = (d2, int(c_ or d2 >= 2), int(f_ or d2 <= -2))
                nd[key] = nd.get(key, 0.0) + p * pp
        dist = nd
    return a, b


def mais2(lam_c, lam_f):
    return _mais2(round(float(lam_c), 3), round(float(lam_f), 3))


# ------------------------------ nomes e ESPN ------------------------------
def _norm(nome):
    n = unicodedata.normalize("NFKD", str(nome)).encode("ascii", "ignore").decode().lower()
    n = " ".join("".join(ch if ch.isalnum() else " " for ch in n).split())
    n = ALIAS.get(n, n)
    return " ".join(t for t in n.split() if t not in RUIDO) or n


def _sim(a, b):
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ta, tb = set(a.split()), set(b.split())
    t = len(ta & tb) / min(len(ta), len(tb))
    if a in b or b in a:
        t = max(t, 0.9)
    return max(t, SequenceMatcher(None, a, b).ratio())


def _palavras(nome):
    n = unicodedata.normalize("NFKD", str(nome)).encode("ascii", "ignore").decode().lower()
    return [t for t in "".join(ch if ch.isalnum() else " " for ch in n).split() if t not in RUIDO] or ["???"]


def _abr_simples(nome):
    p = _palavras(nome)
    if len(p) >= 3:
        return "".join(w[0] for w in p[:3]).upper()
    w = p[0] if len(p[0]) >= 3 else (p[0] + (p[1] if len(p) > 1 else ""))
    return w[:3].upper()


def _abr(nome, outro=""):
    """Sigla de 3 letras quando a ESPN não dá uma; se as duas equipas ficarem iguais, usa outra construção."""
    s = _abr_simples(nome)
    if outro and s == _abr_simples(outro):
        p = _palavras(nome)
        s = (p[0][:1] + p[-1][:2]).upper() if len(p) > 1 else p[0][:3].upper()
    return s


def _get(url, tentativas=2, timeout=12, binario=False):
    import requests
    for i in range(tentativas):
        try:
            r = requests.get(url, headers=CABECALHOS, timeout=timeout)
            if r.status_code == 200:
                return r if binario else r.json()
        except Exception:
            pass
    return None


def _equipas_espn(slug, dia):
    """Equipas da ESPN com jogos num dia (e no seguinte): lista de dicionários com nome, logótipo e sigla."""
    d0 = datetime.strptime(dia, "%Y-%m-%d")
    out, vistos = [], set()
    for d in (d0, d0 + timedelta(days=1)):
        js = _get(ESPN.format(liga=slug, dia=f"{d:%Y%m%d}"))
        for ev in (js or {}).get("events", []):
            try:
                for c in ev["competitions"][0]["competitors"]:
                    t = c["team"]
                    if t["id"] in vistos:
                        continue
                    vistos.add(t["id"])
                    out.append({"id": t["id"], "nomes": [t.get("displayName", ""), t.get("shortDisplayName", ""), t.get("name", "")],
                                "logo": t.get("logo", ""), "abr": t.get("abbreviation", ""), "cor": t.get("color", "")})
            except (KeyError, IndexError, TypeError):
                continue
    return out


def _logo_data_uri(url):
    r = _get(url, binario=True, timeout=10) if url else None
    if r is None or not r.content or len(r.content) > 400_000:
        return None
    mime = r.headers.get("content-type", "image/png").split(";")[0]
    if not mime.startswith("image/"):
        mime = "image/png"
    return f"data:{mime};base64," + base64.b64encode(r.content).decode()


def juntar_espn(jogos):
    """Acrescenta a cada jogo o emblema e a sigla da ESPN (se encontrar). Nunca levanta erro: sem ESPN, ficam sem emblema."""
    try:
        chaves = {(j["liga_cod"], j["data"]) for j in jogos if j.get("liga_cod") in LIGAS_ESPN and j.get("data")}
        with ThreadPoolExecutor(6) as ex:
            equipas = dict(zip(chaves, ex.map(lambda k: _equipas_espn(LIGAS_ESPN[k[0]], k[1]), chaves)))
        achados = {}
        for j in jogos:
            lista = equipas.get((j.get("liga_cod"), j.get("data")), [])
            for lado in ("casa", "fora"):
                melhor, nota = None, 0.0
                for e in lista:
                    s = max(_sim(j[lado], n) for n in e["nomes"] if n)
                    if s > nota:
                        melhor, nota = e, s
                if melhor and nota >= 0.6:
                    achados[(id(j), lado)] = melhor
        urls = {e["logo"] for e in achados.values() if e["logo"]}
        with ThreadPoolExecutor(8) as ex:
            logos = dict(zip(urls, ex.map(_logo_data_uri, urls)))
        for j in jogos:
            for lado, k in (("casa", "c"), ("fora", "f")):
                e = achados.get((id(j), lado))
                if e:
                    j.setdefault(f"logo_{k}", logos.get(e["logo"]))
                    j.setdefault(f"abr_{k}", e["abr"] or None)
    except Exception as ex_:
        print(f"AVISO: não consegui os emblemas da ESPN ({type(ex_).__name__}: {ex_}); uso círculos com a sigla.")
    return jogos


# ------------------------------ HTML ------------------------------
def _css():
    from cartao_fontes import FONTES
    faces = []
    for nome, b64 in FONTES.items():
        fam, peso = nome.split("-")
        faces.append(f"@font-face{{font-family:'{fam}';font-weight:{peso};src:url(data:font/woff2;base64,{b64}) format('woff2');}}")
    return "\n".join(faces) + """
*{box-sizing:border-box;margin:0;padding:0}
html,body{background:#050b14}
body{width:__LARGURA__px;padding:0 45px 36px;font-family:'Rajdhani','DejaVu Sans',sans-serif;color:#fff;position:relative;
  background:radial-gradient(900px 420px at 18% -4%,rgba(34,229,255,.13),transparent 70%),
  radial-gradient(700px 500px at 100% 28%,rgba(34,229,255,.06),transparent 70%),#050b14}
body:before{content:"";position:absolute;inset:0;pointer-events:none;
  background-image:linear-gradient(rgba(34,229,255,.05) 1px,transparent 1px),linear-gradient(90deg,rgba(34,229,255,.05) 1px,transparent 1px);
  background-size:40px 40px}
.topo{position:absolute;left:0;right:0;top:0;height:5px;background:#22e5ff;box-shadow:0 0 18px #22e5ff}
.wrap{position:relative}
.cab{display:flex;justify-content:space-between;align-items:flex-start;padding-top:36px}
.dia{font-family:'Orbitron';font-weight:500;font-size:19px;letter-spacing:.3em;color:#22e5ff;text-shadow:0 0 12px rgba(34,229,255,.6)}
h1{font-family:'Orbitron';font-weight:900;font-size:68px;line-height:1.02;letter-spacing:.015em;margin-top:6px;
  text-shadow:0 0 22px rgba(34,229,255,.55),0 0 2px rgba(255,255,255,.8)}
.sub{font-weight:500;font-size:21px;color:#9db4c8;margin-top:8px}
.badge{margin-top:52px;border:1px solid rgba(34,229,255,.5);border-radius:10px;padding:10px 22px;background:rgba(34,229,255,.06);
  display:flex;align-items:baseline;gap:14px;box-shadow:0 0 16px rgba(34,229,255,.15)}
.badge b{font-family:'Orbitron';font-weight:900;font-size:40px}
.badge span{font-family:'Orbitron';font-weight:500;font-size:15px;letter-spacing:.24em;color:#9db4c8}
.estrelas{display:flex;align-items:center;gap:16px;margin-top:26px}
.estrelas .rot{font-family:'Orbitron';font-weight:700;font-size:20px;color:#d7ff2e;display:flex;align-items:center;gap:8px;white-space:nowrap}
.estrelas .it{flex:1;min-width:0;height:68px;border:1px solid rgba(215,255,46,.5);border-radius:10px;background:rgba(215,255,46,.055);
  padding:10px 14px;display:flex;justify-content:space-between;align-items:center;gap:8px}
.it .n{font-weight:700;font-size:20.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.it .l{font-weight:500;font-size:15px;color:#9db4c8;margin-top:0}
.it .p{font-family:'Orbitron';font-weight:700;font-size:23px;color:#d7ff2e;text-shadow:0 0 10px rgba(215,255,46,.45)}
.grelha{display:grid;grid-template-columns:1fr 1fr;gap:13px 16px;margin-top:20px}
.card{height:206px;border-radius:14px;border:1px solid rgba(34,229,255,.30);padding:12px 18px 0;overflow:hidden;
  background:linear-gradient(180deg,rgba(17,36,55,.88),rgba(9,21,34,.9));box-shadow:inset 0 0 22px rgba(34,229,255,.05)}
.card.st{border-color:rgba(215,255,46,.5);box-shadow:inset 0 0 22px rgba(215,255,46,.06),0 0 14px rgba(215,255,46,.07)}
.l1{display:flex;justify-content:space-between;align-items:center;height:26px}
.liga{font-family:'Orbitron';font-weight:500;font-size:14px;letter-spacing:.24em;color:#9db4c8;text-transform:uppercase;white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis;max-width:330px}
.liga i{font-style:normal;color:#d7ff2e;margin-right:8px;font-size:15px}
.liga em{font-style:normal;color:#ffb020;margin-left:8px;letter-spacing:0}
.hora{font-family:'Orbitron';font-weight:700;font-size:24px;color:#22e5ff;text-shadow:0 0 10px rgba(34,229,255,.55)}
.l2{display:flex;align-items:center;justify-content:space-between;margin-top:4px;height:46px}
.eq{display:flex;align-items:center;gap:10px;min-width:0}
.eq.dir{flex-direction:row-reverse;text-align:right}
.eq .nm{font-weight:700;font-size:26px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:178px}
.eq .nm.pq{font-size:22px}
.esc{width:44px;height:44px;flex:none;object-fit:contain}
.esc.fb{border-radius:50%;border:2px solid rgba(34,229,255,.55);display:flex;align-items:center;justify-content:center;
  font-family:'Orbitron';font-weight:700;font-size:12px;color:#22e5ff;background:rgba(34,229,255,.08)}
.vs{font-weight:600;font-size:18px;color:#6f879b;flex:none}
.l3{display:flex;align-items:flex-end;margin-top:4px;height:54px}
.gv{width:178px;flex:none}
.gv .t{display:flex;align-items:baseline;gap:8px}
.gv .t small{font-family:'Orbitron';font-weight:500;font-size:13px;color:#9db4c8;letter-spacing:.08em}
.gv .t b{font-family:'Orbitron';font-weight:700;font-size:36px;line-height:1;color:#22e5ff;text-shadow:0 0 12px rgba(34,229,255,.6)}
.card.st .gv .t b{color:#d7ff2e;text-shadow:0 0 12px rgba(215,255,46,.55)}
.bar{height:5px;border-radius:3px;background:rgba(255,255,255,.1);margin-top:6px;width:150px;overflow:hidden}
.bar i{display:block;height:100%;border-radius:3px;background:linear-gradient(90deg,#22e5ff,#7ff3ff);box-shadow:0 0 8px #22e5ff}
.card.st .bar i{background:linear-gradient(90deg,#d7ff2e,#f0ff9a);box-shadow:0 0 8px #d7ff2e}
.col{padding-bottom:1px}
.col.a{width:108px}.col.b{width:108px}.col.c{margin-left:auto;text-align:left;white-space:nowrap}
.col small{display:block;font-weight:600;font-size:12.5px;letter-spacing:.16em;color:#8aa0b4;text-transform:uppercase}
.col b{display:block;font-weight:700;font-size:23px;line-height:1.05;margin-top:2px}
.l4,.l5{display:flex;gap:12px;align-items:baseline;white-space:nowrap;overflow:hidden}
.l4{margin-top:6px;font-size:17px;font-weight:600}
.l5{margin-top:3px;font-size:15px;font-weight:500;color:#9db4c8}
.rot2{font-weight:700;font-size:12.5px;letter-spacing:.16em;color:#8aa0b4;text-transform:uppercase;width:62px;flex:none}
.l4 .v{color:#22e5ff;font-weight:700;margin-left:3px}
.l4 .nmq{color:#e8f1f8}
.seta{font-family:'DejaVu Sans',sans-serif;font-size:11px}
.rodape{margin-top:24px;padding-top:16px;border-top:1px solid rgba(255,255,255,.09);display:flex;justify-content:space-between;
  align-items:center;gap:20px;font-size:14.5px;color:#9db4c8;font-weight:500}
.rodape>div{flex:1;min-width:0}
.rodape b{color:#fff;font-weight:700;white-space:nowrap}
.vazio{height:204px}
.liga u{text-decoration:none;color:#c58bff;margin-left:8px;letter-spacing:0}
.antigo{margin-top:18px;border:1px solid rgba(197,139,255,.45);border-radius:12px;background:rgba(197,139,255,.06);padding:13px 20px 15px}
.antigo .r{font-weight:700;font-size:13.5px;letter-spacing:.13em;color:#c58bff;text-transform:uppercase}
.antigo .js{display:grid;grid-template-columns:1fr 1fr;gap:5px 34px;margin-top:9px;font-size:18.5px;font-weight:600}
.antigo .js div{display:flex;justify-content:space-between;gap:12px;white-space:nowrap;overflow:hidden}
.antigo .js span{overflow:hidden;text-overflow:ellipsis}.antigo .js b{color:#9db4c8}
""".replace("__LARGURA__", str(LARGURA))


def _estrela_svg(cor="#d7ff2e", t=17):
    return (f'<svg width="{t}" height="{t}" viewBox="0 0 24 24" style="vertical-align:-2px"><path fill="{cor}" '
            'd="M12 2l3.1 6.9 7.4.7-5.6 5 1.7 7.4L12 18.1 5.4 22l1.7-7.4-5.6-5 7.4-.7z"/></svg>')


def _emblema(j, k, nome):
    uri = j.get(f"logo_{k}")
    if uri:
        return f'<img class="esc" src="{uri}">'
    return f'<div class="esc fb">{html.escape(j.get(f"abr_{k}") or _abr(nome))}</div>'


def _nome(nome):
    return f'<span class="nm{" pq" if len(nome) > 13 else ""}">{html.escape(nome)}</span>'


def _h2h_txt(j):
    if j.get("h2h_txt") is not None:
        return j["h2h_txt"]
    h = j.get("h2h") or []
    if not h:
        return f"sem jogos entre as duas nas últimas {j.get('h2h_epocas', 8)} épocas"
    ac = j.get("abr_c") or _abr(j["casa"], j["fora"])
    af = j.get("abr_f") or _abr(j["fora"], j["casa"])

    def sigla(n):
        return ac if n == j["casa"] else af if n == j["fora"] else _abr(n)
    return " · ".join(f"{sigla(c)} {gc}-{gf} {sigla(f)} ({d:%m/%y})" for d, c, gc, gf, f in h)


def _cartao(j):
    st = bool(j.get("estrela"))
    estrela = f"<i>{_estrela_svg()}</i>" if st else ""
    aviso = ('<em>⚠</em>' if j.get("aviso") else "") + ("<u>◆</u>" if j.get("antigo") else "")
    pbar = max(4, min(100, 100 * j["prob"] / 0.10))
    mc, mf = (j.get("mais2_c"), j.get("mais2_f"))
    if mc is None:
        mc, mf = mais2(j["lam_c"], j["lam_f"])
    return f"""<div class="card{' st' if st else ''}">
  <div class="l1"><div class="liga">{estrela}{html.escape(j['liga'])}{aviso}</div><div class="hora">{html.escape(str(j.get('hora', '')))}</div></div>
  <div class="l2"><div class="eq">{_emblema(j, 'c', j['casa'])}{_nome(j['casa'])}</div><div class="vs">vs</div>
    <div class="eq dir">{_emblema(j, 'f', j['fora'])}{_nome(j['fora'])}</div></div>
  <div class="l3">
    <div class="gv"><div class="t"><small>2GV</small><b>{pc(j['prob'])}</b></div><div class="bar"><i style="width:{pbar:.0f}%"></i></div></div>
    <div class="col a"><small>Odd justa</small><b>{nr(1 / j['prob'])}</b></div>
    <div class="col b"><small>BTTS</small><b>{pc(j['btts'])}</b></div>
    <div class="col c"><small>Golos esp.</small><b>{nr(j['lam_c'])} – {nr(j['lam_f'])}</b></div>
  </div>
  <div class="l4"><span class="rot2">Faz 0<span class="seta">→</span>+2</span>
    <span><span class="nmq">{html.escape(j['casa'])}</span><span class="v">{pc(mc)}</span></span>
    <span><span class="nmq">{html.escape(j['fora'])}</span><span class="v">{pc(mf)}</span></span></div>
  <div class="l5"><span class="rot2">H2H</span><span>{html.escape(_h2h_txt(j))}</span></div>
</div>"""


def _antigo_html(jogos):
    """Jogos fora do filtro que o modelo antigo escolhia, com a probabilidade pelas odds."""
    if not jogos:
        return ""
    itens = "".join(f'<div><span>{html.escape(str(j["hora"]))} · {html.escape(j["casa"])} – {html.escape(j["fora"])}</span><b>{pc(j["prob"])}</b></div>'
                    for j in jogos)
    return f'<div class="antigo"><div class="r">◆ Só no modelo antigo · fora do filtro, para comparar</div><div class="js">{itens}</div></div>'


def _pagina_html(jogos, dia_txt, total, pag, n_pag, subtitulo, lim_estrela, rodape, so_antigo=()):
    estrelas = sorted([j for j in jogos if j.get("estrela")], key=lambda j: -j["prob"])[:3] if pag == 1 else []
    faixa = ""
    if estrelas:
        itens = "".join(f'<div class="it"><div style="min-width:0"><div class="n">{html.escape(j["casa"])} – {html.escape(j["fora"])}</div>'
                        f'<div class="l">{html.escape(j["liga"])} · {html.escape(str(j.get("hora", "")))}</div></div>'
                        f'<div class="p">{pc(j["prob"])}</div></div>' for j in estrelas)
        faixa = f'<div class="estrelas"><div class="rot">{_estrela_svg(t=19)}{f'{lim_estrela * 100:g}%'.replace('.', ',')}+</div>{itens}</div>'
    cartoes = "".join(_cartao(j) for j in jogos)
    marca = f"{total}" if n_pag == 1 else f"{total}"
    pag_txt = "" if n_pag == 1 else f' <span style="margin-left:4px">{pag}/{n_pag}</span>'
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{_css()}</style></head>
<body><div class="topo"></div><div class="wrap">
<div class="cab"><div><div class="dia">{html.escape(dia_txt)}</div><h1>ALERTAS 2GV</h1><div class="sub">{html.escape(subtitulo)}</div></div>
<div class="badge"><b>{marca}</b><span>{'JOGO' if total == 1 else 'JOGOS'}{pag_txt}</span></div></div>
{faixa}
<div class="grelha">{cartoes}</div>
{_antigo_html(so_antigo)}
<div class="rodape"><div>{html.escape(rodape)}</div><b>+18 · Aposta com responsabilidade</b></div>
</div>
<script>window.addEventListener('load',function(){{document.documentElement.setAttribute('data-h',Math.ceil(document.body.getBoundingClientRect().height));}});</script>
</body></html>"""


# ------------------------------ Chrome ------------------------------
def _chrome():
    for n in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
        p = shutil.which(n)
        if p:
            return p
    raise RuntimeError("Chrome não encontrado (instala-o ou usa FORMATO_ALERTA = 'texto')")


def _correr_chrome(args, timeout=90):
    base = [_chrome(), "--headless=new", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage", "--hide-scrollbars",
            "--no-first-run", "--disable-extensions", "--user-data-dir=" + tempfile.mkdtemp(prefix="chrome_")]
    return subprocess.run(base + args, capture_output=True, text=True, timeout=timeout)


def html_para_png(html_txt):
    """Renderiza o HTML e devolve os bytes do PNG (duas passagens: mede a altura e tira a captura)."""
    with tempfile.TemporaryDirectory() as d:
        f = os.path.join(d, "cartao.html")
        open(f, "w", encoding="utf-8").write(html_txt)
        url = "file://" + f
        r = _correr_chrome(["--window-size=%d,2000" % LARGURA, "--virtual-time-budget=3000", "--dump-dom", url])
        m = re.search(r'data-h="(\d+)"', r.stdout or "")
        altura = int(m.group(1)) if m else 1500
        png = os.path.join(d, "cartao.png")
        _correr_chrome([f"--window-size={LARGURA},{altura}", f"--force-device-scale-factor={ESCALA}",
                        "--virtual-time-budget=3000", f"--screenshot={png}", url])
        if not os.path.exists(png):
            raise RuntimeError("o Chrome não gerou a imagem")
        return open(png, "rb").read()


# ------------------------------ interface ------------------------------
def dia_texto(d):
    return f"{DIAS_SEMANA[d.weekday()]} · {d:%d.%m.%Y}"


def gerar_paginas(jogos, dia, subtitulo, lim_estrela, rodape=None, com_espn=True, so_antigo=()):
    """jogos: lista de dicionários (ver _cartao). Devolve a lista de PNG (bytes), 10 jogos por imagem."""
    if com_espn:
        juntar_espn(jogos)
    rodape = rodape or "2GV = equipa a +2 que acaba por empatar ou perder · 0→+2 = prob. de chegar a +2 · H2H = últimos 2 jogos"
    if any(j.get("aviso") for j in jogos):
        rodape += " · ⚠ = amostra pequena"
    if any(j.get("antigo") for j in jogos):
        rodape += " · ◆ = o modelo antigo também escolhia"
    if any(j.get("espn") for j in jogos):
        rodape += " · ESPN = odds de uma só casa, vindas da ESPN"
    paginas = [jogos[i:i + JOGOS_POR_PAGINA] for i in range(0, len(jogos), JOGOS_POR_PAGINA)] or [[]]
    out = []
    for n, lote in enumerate(paginas, 1):
        out.append(html_para_png(_pagina_html(lote, dia_texto(dia), len(jogos), n, len(paginas), subtitulo, lim_estrela, rodape,
                                               so_antigo if n == len(paginas) else ())))
    return out


# ------------------------------ demonstração ------------------------------
def _demo_jogos():
    from analise_semanal import p_eventos
    f = lambda *a: a
    base = [
        ("Eredivisie", "11:15", "Nijmegen", "Den Haag", .061, .629, 2.39, 1.16, .591, .419, None),
        ("2. Bundesliga", "12:30", "Heidenheim", "Braunschweig", .063, .601, 1.98, 1.32, .389, .719, "EBS 2-0 FCH (02/23) · FCH 3-0 EBS (07/22)"),
        ("2. Bundesliga", "12:30", "Hannover", "Kaiserslautern", .060, .603, 1.70, 1.42, .301, .217, "FCK 3-1 H96 (01/26) · H96 1-0 FCK (08/25)"),
        ("Eredivisie", "13:30", "Cambuur", "Groningen", .077, .683, 1.71, 1.75, .218, .290, "GRO 0-1 CAM (01/23) · CAM 0-1 GRO (09/22)"),
        ("Eredivisie", "13:30", "Feyenoord", "Twente", .077, .681, 1.89, 1.60, .335, .239, "TWE 2-0 FEY (03/26) · FEY 1-1 TWE (12/25)"),
        ("Bundesliga", "14:30", "Freiburg", "Stuttgart", .060, .620, 1.87, 1.33, .366, .181, "VFB 1-0 SCF (02/26) · SCF 3-1 VFB (09/25)"),
        ("Eredivisie", "15:45", "Go Ahead Eagles", "Ajax", .0698, .656, 1.91, 2.28, .153, .461, "AJA 2-2 GAE (01/26) · GAE 2-2 AJA (08/25)"),
        ("Bundesliga", "16:30", "Union Berlin", "Hoffenheim", .065, .626, 1.34, 2.02, .114, .398, "TSG 3-1 FCU (01/26) · FCU 2-4 TSG (09/25)"),
        ("Liga Belga", "17:30", "St. Gilloise", "Club Brugge", .063, .590, 1.72, 1.47, .308, .224, "CLB 5-0 USG (05/26) · USG 2-1 CLB (04/26)"),
        ("Serie A", "19:45", "Atalanta", "Napoli", .071, .573, 1.67, 1.66, .218, .712, "ATA 2-1 NAP (02/26) · NAP 3-1 ATA (11/25)"),
    ]
    out = []
    for liga, hora, c, f_, _, b, lc, lf, m2c, m2f, h2h in base:
        q = p_eventos(lc, lf)[1]
        out.append({"liga": liga, "hora": hora, "casa": c, "fora": f_, "prob": q, "btts": b, "lam_c": lc, "lam_f": lf,
                    "mais2_c": m2c, "mais2_f": m2f, "h2h_txt": h2h if h2h else "sem jogos entre as duas nas últimas 8 épocas",
                    "estrela": q >= .055})
    return out


if __name__ == "__main__":
    if "--demo" in sys.argv:
        png = gerar_paginas(_demo_jogos(), datetime(2026, 12, 20), "Probabilidade de uma equipa a +2 não ganhar · filtro 5% ou mais", 0.055,
                            com_espn="--espn" in sys.argv)[0]
        open("demo_alertas.png", "wb").write(png)
        print("demo_alertas.png", len(png) // 1024, "KB")
    else:
        print(__doc__)
