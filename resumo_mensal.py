#!/usr/bin/env python3
"""
Resumo mensal dos resultados (imagem), para mostrar a quem recebe os alertas: 2GV e 1GV, com os jogos bons e os maus.

Conta só o que o robô sugeriu antes dos jogos, com 100 € por jogo e sem reapostas:
  - 2GV: jogos que entraram no filtro do alerta nesse dia (entrou_filtro = S no historico_jogos.csv). Perda inicial assumida: --perda (7%).
  - 1GV: jogos da lista (jogos_1gv.csv) em que a perda com as odds da lista era inferior ao limite do cartão. Perda: a dessas odds.
Os jogos sem resultado, sem a ordem dos golos ou sem o primeiro marcador aparecem como "por confirmar" e não entram nas contas.

Uso:
  python resumo_mensal.py                          # mês passado, guarda a imagem resumo_AAAA-MM.png
  python resumo_mensal.py --mes 2026-12 --sem-espn # outro mês, sem ir à ESPN buscar a ordem dos golos
  python resumo_mensal.py --telegram               # envia para o Telegram
"""
import argparse
import html
from datetime import datetime
from math import floor
from zoneinfo import ZoneInfo

import pandas as pd

import analise_semanal as an
import cartao_alertas as base
from cartao_alertas import nr, pc

MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]
CHAVE = ["data_jogo", "casa", "fora"]
MIN_DOBROS = 25         # com menos jogos pagos a dobrar do que isto, o resumo avisa que ainda não dá para concluir
MAX_LISTA = 8


def jogos_2gv(h, g, perda):
    """Jogos sugeridos nos alertas de 2GV: dobro (True/False, ou vazio se por confirmar), p previsto e perda."""
    D, _ = an.dataset_calibracao(h, g)
    T = h[h.entrou_filtro == "S"][CHAVE + ["resultado"]].merge(D[CHAVE + ["p2", "y2"]], on=CHAVE, how="left")
    return pd.DataFrame({**{c: T[c] for c in CHAVE}, "resultado": T.resultado, "p": T.p2, "dobro": T.y2, "perda": perda, "quem": ""})


def jogos_1gv(h, perda):
    """Todos os jogos da lista de 1GV; sugerido = a perda da lista era inferior ao limite p / (1 + p), arredondado como no cartão."""
    m = an._ler_tabela(an.FICH_MARCADOR)
    for c in ("p_primeiro", "lam_equipa", "lam_adversario"):
        m[c] = pd.to_numeric(m[c], errors="coerce")
    m = m.sort_values("p_primeiro", ascending=False).drop_duplicates(CHAVE + ["equipa"])
    m["p"] = [r.p_primeiro * an.p_nao_ganha_se_abrir(r.lam_equipa, r.lam_adversario) if pd.notna(r.p_primeiro + r.lam_equipa + r.lam_adversario)
              else float("nan") for r in m.itertuples()]
    p = m.groupby(CHAVE).p.sum(min_count=2).reset_index()        # só com marcador nas duas equipas, também nos jogos por confirmar
    T = an.ler_jogos_1gv()[CHAVE + ["perda"]].merge(an.dataset_1gv(h).drop(columns="p"), on=CHAVE, how="left").merge(p, on=CHAVE, how="left")
    T["perda"] = T.perda.fillna(perda)
    T["dobro"] = T.dobro.map(lambda x: float(x) if pd.notna(x) else float("nan"))
    T["sugerido"] = [pd.notna(r.p) and r.perda < floor(1000 * r.p / (1 + r.p)) / 1000 for r in T.itertuples()]
    return T[CHAVE + ["resultado", "p", "dobro", "perda", "quem", "sugerido"]]


def contas(T):
    F = T[T.dobro.notna()]
    return {"n": len(F), "dobros": int(F.dobro.sum()), "esperados": float(F.p.sum()),
            "euros": float(100 * (F.dobro * (1 - F.perda) - F.perda).sum()),
            "lista": F[F.dobro == 1].sort_values("data_jogo")}


def dados(mes, hoje, perda=an.PERDA_INICIAL, usar_espn=True):
    h = an.ler_historico()
    g = an.atualizar_gv(h, usar_espn=usar_espn)[0] if usar_espn else an.ler_gv()
    ate = f"{hoje:%Y-%m-%d}"
    A, B = jogos_2gv(h, g, perda), jogos_1gv(h, perda)
    A, B = A[A.data_jogo < ate], B[B.data_jogo < ate]          # os de hoje ainda podem estar por jogar
    no_mes = lambda T: T[T.data_jogo.str.startswith(mes)]
    a, b = no_mes(A), no_mes(B)
    bs = B[B.sugerido.astype(bool)]
    inicio = min([x for x in (A.data_jogo.min(), B.data_jogo.min()) if isinstance(x, str)], default=mes + "-01")
    return {"mes": mes, "hoje": hoje, "perda": perda, "inicio": inicio,
            "2gv": dict(contas(a), pend=int(a.dobro.isna().sum())),
            "1gv": dict(contas(no_mes(bs)), pend=int(no_mes(bs).dobro.isna().sum()), todos=dict(contas(b), pend=int(b.dobro.isna().sum()))),
            "sempre": {"2gv": contas(A[A.data_jogo.str[:7] <= mes]), "1gv": contas(bs[bs.data_jogo.str[:7] <= mes])}}


def euros(x):
    x = round(x)
    return ("+" if x > 0 else "−" if x < 0 else "") + f"{abs(x)} €"


def _cor(x):
    return "#9db4c8" if round(x) == 0 else "#d7ff2e" if x > 0 else "#ff7d8a"


def nome_mes(mes):
    return f"{MESES[int(mes[5:]) - 1]} de {mes[:4]}"


def provisorio(d):
    return d["mes"] == f"{d['hoje']:%Y-%m}"


CSS = """
.met{margin-top:22px;border-radius:16px;border:1px solid rgba(34,229,255,.30);padding:22px 28px;background:linear-gradient(180deg,rgba(17,36,55,.88),rgba(9,21,34,.9))}
.met .c{display:flex;align-items:center;justify-content:space-between;gap:20px}
.met h2{margin:0;font-family:'Orbitron';font-weight:900;font-size:38px;color:#fff}.met h2 small{display:block;font-family:'Rajdhani','Rubik',sans-serif;
  font-weight:600;font-size:19px;color:#9db4c8;margin-top:5px}
.met .eur{text-align:right;font-family:'Orbitron';font-weight:900;font-size:50px;line-height:1;white-space:nowrap}
.met .eur small{display:block;font-weight:700;font-size:13px;letter-spacing:.12em;color:#8aa0b4;margin-top:9px}
.nums{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-top:20px}
.nums div{border-top:1px solid rgba(255,255,255,.12);padding-top:11px}
.nums small{display:block;font-weight:700;font-size:13px;letter-spacing:.1em;color:#8aa0b4;text-transform:uppercase}
.nums b{font-weight:700;font-size:32px;line-height:1.15;color:#e8f1f8}
.dob{margin-top:16px;font-size:20px;font-weight:600;line-height:1.45;color:#c9d8e4}.dob b{color:#d7ff2e}
.not{margin-top:22px;border:1px solid rgba(255,176,32,.55);border-radius:12px;background:rgba(255,176,32,.08);padding:14px 22px;font-size:20px;font-weight:600;line-height:1.35;color:#ffcf7a}
.semp{margin-top:22px;font-size:21px;font-weight:600;color:#c9d8e4}.semp b{color:#fff}
"""


def _lista(T, n):
    if not len(T):
        return "Nenhum jogo pagou a dobrar." if n else "Ainda sem jogos terminados."
    j = [f"{r.data_jogo[8:]}/{r.data_jogo[5:7]} {html.escape(r.casa)}–{html.escape(r.fora)} {r.resultado}"
         + (f" ({html.escape(r.quem)})" if r.quem else "") for r in T.head(MAX_LISTA).itertuples()]
    return "<b>Pagaram a dobrar:</b> " + " · ".join(j) + (f" · e mais {len(T) - MAX_LISTA}" if len(T) > MAX_LISTA else "")


def _bloco(nome, sub, c, extra=""):
    num = lambda rot, v: f"<div><small>{rot}</small><b>{v}</b></div>"
    return f"""<div class="met"><div class="c"><h2>{nome}<small>{sub}</small></h2>
<div class="eur" style="color:{_cor(c['euros'])}">{euros(c['euros'])}<small>A 100 € POR JOGO</small></div></div>
<div class="nums">{num("Jogos terminados", c["n"])}{num("Pagaram a dobrar", f"{c['dobros']}" + (f" ({pc(c['dobros'] / c['n'])})" if c["n"] else ""))}
{num("Eram esperados", nr(c["esperados"], 1))}{num("Por confirmar", c["pend"])}</div>
<div class="dob">{_lista(c["lista"], c["n"])}{extra}</div></div>"""


def pagina_html(d):
    a, b, s = d["2gv"], d["1gv"], d["sempre"]
    todos = f"<br>Em todos os {b['todos']['n']} jogos terminados da lista, sugeridos ou não: {b['todos']['dobros']} a dobrar, {euros(b['todos']['euros'])}." if b["todos"]["n"] else ""
    poucos = min(s["2gv"]["dobros"], s["1gv"]["dobros"]) < MIN_DOBROS
    ini = d["inicio"]
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{base._css()}{CSS}</style></head>
<body><div class="topo"></div><div class="wrap">
<div class="cab"><div><div class="dia">{html.escape(nome_mes(d["mes"]).upper())}</div><h1>RESUMO DO MÊS</h1>
<div class="sub">Só jogos sugeridos antes de começarem · bons e maus</div></div>
{f'<div class="badge" style="border-color:#ffb020"><span style="color:#ffb020">PROVISÓRIO ATÉ {d["ultimo"]}</span></div>' if provisorio(d) else ''}</div>
{_bloco("2GV", f"jogos sugeridos no alerta · perda inicial de {pc(d['perda'])}", a)}
{_bloco("1GV", "jogos sugeridos: perda com as odds da lista abaixo do limite", b, todos)}
<div class="semp"><b>Desde o início ({ini[8:]}/{ini[5:7]}/{ini[:4]}):</b> 2GV {s["2gv"]["n"]} jogos, {s["2gv"]["dobros"]} a dobrar, {euros(s["2gv"]["euros"])}
 · 1GV {s["1gv"]["n"]} jogos, {s["1gv"]["dobros"]} a dobrar, {euros(s["1gv"]["euros"])}</div>
{'<div class="not">⚠ Ainda são poucos jogos: um ou dois resultados mudam tudo. Não dá para dizer se o método dá lucro.</div>' if poucos else ''}
<div class="rodape"><div>Sem reapostas · eram esperados = segundo as probabilidades dadas antes dos jogos · resultados passados não garantem resultados futuros</div>
<b>+18 · Aposta com responsabilidade</b></div></div>
<script>window.addEventListener('load',function(){{document.documentElement.setAttribute('data-h',Math.ceil(document.body.getBoundingClientRect().height));}});</script>
</body></html>"""


def texto(d):
    t = [f"📊 Resumo de {nome_mes(d['mes'])}" + (f" · provisório até {d['ultimo']}" if provisorio(d) else "")]
    for k, n in (("2gv", "2GV"), ("1gv", "1GV")):
        c = d[k]
        t.append(f"{n}: {c['n']} jogos sugeridos e terminados, {c['dobros']} a dobrar (esperados {nr(c['esperados'], 1)}), {euros(c['euros'])}"
                 + (f" · {c['pend']} por confirmar" if c["pend"] else ""))
    return "\n".join(t + ["Contas a 100 € por jogo, sem reapostas."])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mes", default="", help="AAAA-MM; sem isto, o mês passado")
    ap.add_argument("--perda", type=float, default=an.PERDA_INICIAL)
    ap.add_argument("--sem-espn", action="store_true")
    ap.add_argument("--telegram", action="store_true")
    a = ap.parse_args()
    hoje = pd.Timestamp(datetime.now(ZoneInfo("Europe/Lisbon")).date())
    mes = a.mes or f"{hoje.replace(day=1) - pd.Timedelta(days=1):%Y-%m}"
    datetime.strptime(mes, "%Y-%m")
    d = dados(mes, hoje, a.perda, not a.sem_espn)
    d["ultimo"] = f"{hoje - pd.Timedelta(days=1):%d/%m}"
    t = texto(d)
    print(t)
    try:
        png = base.html_para_png(pagina_html(d))
    except Exception as ex:
        print(f"AVISO: não consegui gerar a imagem ({type(ex).__name__}: {ex}).")
        png = None
    if a.telegram:
        from alertas_futebol import enviar_foto, enviar_telegram
        if png:
            enviar_foto(png, t)
        else:
            enviar_telegram(t)
    elif png:
        open(f"resumo_{mes}.png", "wb").write(png)
        print(f"resumo_{mes}.png")


if __name__ == "__main__":
    main()
