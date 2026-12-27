#!/usr/bin/env python3
"""
Cartão de 1GV em imagem (PNG) para o Telegram, já com os onzes oficiais: um jogo, ou os vários jogos que começam à mesma hora. Usa o estilo, as fontes e o
Chrome do cartao_alertas.py. O onzes_1gv.py prepara os dados e chama gerar().

Teste sem Telegram:  python cartao_1gv.py --demo     (gera demo_1gv.png)
"""
import html
import sys
from datetime import datetime

import cartao_alertas as base
from cartao_alertas import pc

COR_LIMITE, COR_SEM = "#d7ff2e", "#9db4c8"      # com e sem limite de perda calculado

CSS = """
.jogo{margin-top:26px;border-radius:16px;border:1px solid rgba(34,229,255,.30);padding:24px 30px;display:flex;align-items:center;
  justify-content:space-between;background:linear-gradient(180deg,rgba(17,36,55,.88),rgba(9,21,34,.9))}
.lado{display:flex;align-items:center;gap:20px;width:42%;min-width:0}
.lado.dir{flex-direction:row-reverse;text-align:right}
.lado .esc{width:92px;height:92px}.lado .esc.fb{font-size:24px}
.lado .t{font-weight:700;font-size:38px;line-height:1.02;min-width:0;overflow-wrap:anywhere}
.lado .t.pq{font-size:31px}
.meio{text-align:center;flex:none}
.meio .h{font-family:'Orbitron';font-weight:700;font-size:34px;color:#22e5ff;text-shadow:0 0 12px rgba(34,229,255,.6)}
.meio .v{font-weight:600;font-size:19px;color:#6f879b}
.duas{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-top:16px}
.esq{border-radius:14px;border:1px solid rgba(34,229,255,.30);padding:20px 24px 22px;min-width:0;
  background:linear-gradient(180deg,rgba(17,36,55,.88),rgba(9,21,34,.9))}
.et{font-weight:700;font-size:14px;letter-spacing:.16em;color:#8aa0b4;text-transform:uppercase}
.nome{font-weight:700;font-size:37px;line-height:1.05;margin-top:6px;overflow-wrap:anywhere}
.pr{display:flex;align-items:baseline;gap:12px;margin-top:10px}
.pr b{font-family:'Orbitron';font-weight:700;font-size:44px;line-height:1;color:#22e5ff;text-shadow:0 0 12px rgba(34,229,255,.6)}
.pr span{font-weight:600;font-size:18px;color:#9db4c8}
.esq .bar{width:100%;height:6px;margin-top:12px}
.alt{display:flex;justify-content:space-between;gap:12px;margin-top:16px;padding-top:13px;border-top:1px solid rgba(255,255,255,.09);
  font-size:21px;font-weight:600;color:#e8f1f8}
.alt small{display:block;font-weight:700;font-size:12.5px;letter-spacing:.16em;color:#8aa0b4;text-transform:uppercase}
.alt b{color:#22e5ff;align-self:flex-end}
.aviso{margin-top:22px;border:1px solid rgba(255,176,32,.55);border-radius:12px;background:rgba(255,176,32,.08);padding:14px 22px;
  font-size:23px;font-weight:600;color:#ffcf7a}
.sep{margin-top:34px;border-top:2px dashed rgba(34,229,255,.28)}
.lg{margin-top:26px;font-family:'Orbitron';font-weight:700;font-size:17px;letter-spacing:.14em;color:#22e5ff;text-transform:uppercase}
.lg+.jogo,.lg+.aviso{margin-top:12px}
.fora{margin-top:13px;font-size:18px;font-weight:600;color:#ff8fa2}
.fora.volta{color:#ffb52e}
.ver{margin-top:16px;border-radius:14px;border:1px solid var(--c);padding:20px 26px;display:flex;align-items:center;gap:26px;
  background:rgba(9,21,34,.9);box-shadow:inset 0 0 26px rgba(34,229,255,.04)}
.ver .r{flex:1;display:flex;align-items:center;gap:20px;font-weight:700;font-size:25px;line-height:1.15;color:#fff}
.ver .r b{font-family:'Orbitron';font-weight:900;font-size:50px;line-height:1;color:var(--c);white-space:nowrap}
.ver .n{flex:none;white-space:nowrap;padding-left:26px;border-left:1px solid rgba(255,255,255,.12)}
.ver .n small{display:block;font-weight:700;font-size:13px;letter-spacing:.12em;color:#8aa0b4;text-transform:uppercase}
.ver .n b{display:block;font-weight:700;font-size:32px;line-height:1.1;margin-top:3px}
"""


def _equipa(e):
    fora = f'<div class="fora">Não é titular: {html.escape(", ".join(e["nao_titular"]))}</div>' if e["nao_titular"] else ""
    if not e["titulares"]:
        return (f'<div class="esq"><div class="et">{html.escape(e["nome"])}</div><div class="nome">Sem dados</div>'
                f'<div class="alt">Não há números suficientes dos titulares.</div>{fora}</div>')
    p = e["titulares"][0]
    volta = "".join(f'<div class="fora volta">⚠ {html.escape(x["nome"])} {html.escape(x["regresso"])}</div>' for x in e["titulares"] if x.get("regresso"))
    prob = lambda x: pc(x["prob"]) if x["prob"] else "—"
    barra = max(4, min(100, 100 * (p["prob"] or 0) / 0.30))
    alt = ""
    if len(e["titulares"]) > 1:
        a = e["titulares"][1]
        alt = f'<div class="alt"><div><small>Alternativa</small>{html.escape(a["nome"])}</div><b>{prob(a)}</b></div>'
    return (f'<div class="esq"><div class="et">Marcador · {html.escape(e["nome"])}</div><div class="nome">{html.escape(p["nome"])}</div>'
            f'<div class="pr"><b>{prob(p)}</b><span>de fazer o 1.º golo do jogo</span></div>'
            f'<div class="bar"><i style="width:{barra:.0f}%"></i></div>{alt}{volta}{fora}</div>')


def _lado(j, k, nome):
    cls = "lado dir" if k == "f" else "lado"
    return f'<div class="{cls}">{base._emblema(j, k, nome)}<div class="t{" pq" if len(nome) > 13 else ""}">{html.escape(nome)}</div></div>'


def _bloco(j, com_liga=False):
    """Um jogo: equipas e hora, aviso (se não há onze oficial), os dois marcadores e a perda inicial abaixo da qual vale a pena apostar."""
    ce, fe = j["equipas"]
    lim = j["limite"]
    num = lambda rot, val: f'<div class="n"><small>{rot}</small><b>{val}</b></div>'
    regra = f"<span>APOSTA SE A PERDA INICIAL<br>FOR INFERIOR A</span><b>{pc(lim)}</b>" if lim is not None else "<span>SEM CÁLCULO DO LIMITE DE PERDA</span>"
    perc = lambda x: "—" if x is None else pc(x)
    liga = f'<div class="lg">{html.escape(j["liga"])}{" · onze por confirmar" if j.get("aviso") else " · onze oficial"}</div>' if com_liga else ""
    return f"""{liga}{"" if not j.get("aviso") else f'<div class="aviso">{html.escape(j["aviso"])}</div>'}
<div class="jogo">{_lado(j, "c", ce["nome"])}<div class="meio"><div class="h">{html.escape(j["hora"])}</div><div class="v">vs</div></div>
{_lado(j, "f", fe["nome"])}</div>
<div class="duas">{_equipa(ce)}{_equipa(fe)}</div>
<div class="ver" style="--c:{COR_SEM if lim is None else COR_LIMITE}"><div class="r">{regra}</div>{num("Paga a dobrar", perc(j["p"]))}{num("Perda na lista", perc(j["perda"]))}</div>"""


def pagina_html(js):
    """js: um jogo (dicionário) ou vários jogos da mesma hora (lista) numa só imagem."""
    js = js if isinstance(js, list) else [js]
    j0, varios = js[0], len(js) > 1
    ok = not any(j.get("aviso") for j in js)          # com aviso: ainda não há onze oficial
    ligas = list(dict.fromkeys(j["liga"] for j in js))
    sub = (" · ".join(ligas) if len(ligas) <= 2 else "Vários campeonatos") + (f" · {len(js)} jogos às {js[0]['hora']}" if varios else "")
    sub += "" if varios else (" · marcadores titulares" if ok else " · marcadores previstos")
    sep = '<div class="sep"></div>'
    corpo = sep.join(_bloco(j, com_liga=varios and len(ligas) > 1) for j in js)
    if varios and len(ligas) == 1:
        corpo = sep.join(_bloco(j) for j in js)
    badge = ("ONZE OFICIAL" if not varios else "ONZES OFICIAIS") if ok else ("ONZE POR CONFIRMAR" if not varios else "ONZES (VER AVISOS)")
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{base._css()}{CSS}</style></head>
<body><div class="topo"></div><div class="wrap">
<div class="cab"><div><div class="dia">{html.escape(base.dia_texto(j0["dia"]))}</div><h1>ALERTA 1GV</h1>
<div class="sub">{html.escape(sub)}</div></div>
<div class="badge"{"" if ok else ' style="border-color:#ffb020"'}><span style="color:{"#d7ff2e" if ok else "#ffb020"}">{badge}</span></div></div>
{corpo}
<div class="rodape"><div>Paga a dobrar = o marcador faz o 1.º golo e a equipa dele não ganha · perda na lista = com as odds que enviaste</div>
<b>+18 · Aposta com responsabilidade</b></div></div>
<script>window.addEventListener('load',function(){{document.documentElement.setAttribute('data-h',Math.ceil(document.body.getBoundingClientRect().height));}});</script>
</body></html>"""


def juntar_emblemas(j, comp, ids):
    """Emblemas da ESPN pelo id das equipas. Sem ESPN, ficam os círculos com a sigla."""
    try:
        eq = {str(e["id"]): e for e in base._equipas_espn(comp, f"{j['dia']:%Y-%m-%d}")}
        for k, i in zip("cf", ids):
            if str(i) in eq:
                j[f"logo_{k}"], j[f"abr_{k}"] = base._logo_data_uri(eq[str(i)]["logo"]), eq[str(i)]["abr"]
    except Exception as ex:
        print(f"AVISO: sem emblemas ({type(ex).__name__}: {ex})")


JOGOS_POR_IMAGEM = 3        # o Telegram recusa fotos muito altas; mais jogos à mesma hora vão em várias imagens da mesma mensagem


def gerar(j):
    """Um jogo (dicionário) ou vários da mesma hora (lista, até JOGOS_POR_IMAGEM) numa imagem."""
    return base.html_para_png(pagina_html(j))


def gerar_varios(js):
    """Lista de PNG para os jogos da mesma hora, até JOGOS_POR_IMAGEM por imagem."""
    n = -(-len(js) // JOGOS_POR_IMAGEM)                     # repartidos por igual: 4 jogos -> 2 + 2
    cortes = [round(i * len(js) / n) for i in range(n + 1)]
    return [gerar(js[a:b]) for a, b in zip(cortes, cortes[1:])]


if __name__ == "__main__":
    if "--demo" not in sys.argv:
        raise SystemExit(__doc__)
    t = lambda n, p: {"nome": n, "prob": p}
    demo = {"dia": datetime(2026, 12, 26), "hora": "17:30", "liga": "Premier League", "p": .105, "perda": .0736, "limite": .095,
            "equipas": [
                {"nome": "Nott'm Forest", "titulares": [t("Igor Jesus", .141), t("Morgan Gibbs-White", .095)],
                 "nao_titular": ["Chris Wood (fora da convocatória)"]},
                {"nome": "Liverpool", "titulares": [t("Alexander Isak", .213), t("Dominik Szoboszlai", .118)], "nao_titular": []}]}
    open("demo_1gv.png", "wb").write(gerar(demo))
    print("demo_1gv.png")
    outro = dict(demo, hora="17:30", p=.081, perda=.0765, limite=.074, equipas=[
        {"nome": "Hull", "titulares": [t("Oli McBurnie", .071)], "nao_titular": []},
        {"nome": "Arsenal", "titulares": [t("Viktor Gyökeres", .22), t("Bukayo Saka", .12)], "nao_titular": []}])
    for n, png in enumerate(gerar_varios([demo, outro, dict(outro, aviso="O onze ainda não apareceu na ESPN. Confirma o onze à mão antes de apostar.")]), 1):
        open(f"demo_1gv_varios_{n}.png", "wb").write(png)
        print(f"demo_1gv_varios_{n}.png")
