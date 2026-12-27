#!/usr/bin/env python3
"""Imagem (PNG) com a previsão de 1GV para todos os jogos do dia, do maior limite de perda para o menor.
O previsao_1gv.py prepara os dados e chama gerar_paginas(). Usa o estilo do cartao_alertas.py."""
import html

import cartao_alertas as base
from cartao_1gv import COR_LIMITE, COR_SEM
from cartao_alertas import pc

JOGOS_POR_IMAGEM = 10
CSS = """
.linha{margin-top:13px;border-radius:14px;border:1px solid rgba(34,229,255,.26);border-left:6px solid var(--c);padding:14px 22px 14px 18px;
  display:grid;grid-template-columns:92px 1fr 128px 204px;align-items:center;column-gap:18px;
  background:linear-gradient(180deg,rgba(17,36,55,.88),rgba(9,21,34,.9))}
.linha .h{font-family:'Orbitron';font-weight:700;font-size:25px;color:#22e5ff;text-shadow:0 0 10px rgba(34,229,255,.5)}
.eqs{min-width:0}
.eql{display:grid;grid-template-columns:38px 176px 1fr auto;align-items:center;column-gap:12px;min-height:42px}
.eql+.eql{margin-top:7px}
h1{margin-top:20px}
.eql img.esc{filter:drop-shadow(0 0 1.5px rgba(255,255,255,.75))}
.eql .esc{width:36px;height:36px}.eql .esc.fb{font-size:10px}
.eql .t{font-weight:700;font-size:25px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.eql .m{font-weight:600;font-size:21px;color:#c9d8e4;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.eql .p{font-weight:700;font-size:21px;color:#22e5ff;text-align:right}
.eql small{display:block;font-weight:600;font-size:16.5px;line-height:1.2;color:#8aa0b4;overflow:hidden;text-overflow:ellipsis}
.dob small,.cab2{font-weight:700;font-size:12.5px;letter-spacing:.12em;color:#8aa0b4;text-transform:uppercase}
.dob b{display:block;font-weight:700;font-size:27px;line-height:1.1}
.dob span{font-weight:500;font-size:16px;color:#9db4c8;white-space:nowrap}
.ev{text-align:right}
.ev b{display:block;font-family:'Orbitron';font-weight:700;font-size:29px;line-height:1.1;color:var(--c);white-space:nowrap}
.ev span{font-weight:600;font-size:16px;color:#c9d8e4;white-space:nowrap}
.cab2{display:grid;grid-template-columns:92px 1fr 128px 204px;column-gap:18px;padding:0 23px 0 24px;margin-top:26px}
.cab2 div:last-child{text-align:right}
.linha+.nota{margin-top:20px}
.prov{margin-top:24px;border:2px solid #ffb020;border-radius:14px;background:rgba(255,176,32,.10);padding:16px 24px;
  display:flex;align-items:center;gap:22px;box-shadow:0 0 22px rgba(255,176,32,.12)}
.prov b{font-family:'Orbitron';font-weight:900;font-size:26px;letter-spacing:.08em;color:#ffb020;white-space:nowrap}
.prov span{font-size:22px;font-weight:600;line-height:1.25;color:#ffe2a8}
.aus{margin-top:14px;padding:12px 22px;border:1px solid rgba(138,160,180,.35);border-radius:12px;display:flex;gap:18px;font-size:19px;line-height:1.35;color:#c9d8e4}
.aus i{font-style:normal;font-weight:700;color:#ff7d8a;white-space:nowrap}.aus b{color:#fff}.aus+.nota{margin-top:20px}
.nota{border:1px solid rgba(255,176,32,.55);border-radius:12px;background:rgba(255,176,32,.08);padding:13px 22px;font-size:21px;
  font-weight:600;color:#ffcf7a}
"""


def _equipa(j, k, e):
    m = e["titulares"][0] if e["titulares"] else None
    a = e["titulares"][1] if len(e["titulares"]) > 1 else None
    alt = f'<small>Alt. {html.escape(a["nome"])}{" ?" if a.get("em_duvida") else ""}</small>' if a else ""
    alt_p = f'<small>{pc(a["prob"])}</small>' if a and a["prob"] else ""
    return (f'<div class="eql">{base._emblema(j, k, e["nome"])}<div class="t">{html.escape(e["nome"])}</div>'
            f'<div class="m">{html.escape(m["nome"]) if m else "sem dados"}{alt}</div><div class="p">{pc(m["prob"]) if m and m["prob"] else "—"}{alt_p}</div></div>')


def _ausencias_html(js):
    """Jogadores que o robô tirou da previsão e os escolhidos que estão em dúvida."""
    fora = [f'<b>{html.escape(e["nome"])}</b>: {html.escape(", ".join(e["retirados"]))}' for j in js for e in j["equipas"] if e.get("retirados")]
    duv = [f'<b>{html.escape(e["titulares"][0]["nome"])}</b>: {html.escape(e["duvida"])}' for j in js for e in j["equipas"] if e.get("duvida")]
    return "".join(f'<div class="aus"><i>{t}</i><span>{" · ".join(x)}</span></div>' for t, x in (("Retirados", fora), ("Em dúvida", duv)) if x)


def _linha(j):
    lim = j["limite"]
    perc = lambda x: "—" if x is None else pc(x)
    return (f'<div class="linha" style="--c:{COR_SEM if lim is None else COR_LIMITE}"><div class="h">{html.escape(j["hora"])}</div>'
            f'<div class="eqs">{_equipa(j, "c", j["equipas"][0])}{_equipa(j, "f", j["equipas"][1])}</div>'
            f'<div class="dob"><b>{perc(j["p"])}</b><span>perda lista {perc(j["perda"])}</span></div>'
            f'<div class="ev"><span>{"sem cálculo" if lim is None else "se a perda inicial for inferior a"}</span><b>{perc(lim)}</b></div></div>')


def pagina_html(js, total, pag, n_pag):
    n = "" if n_pag == 1 else f" {pag}/{n_pag}"
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{base._css()}{CSS}</style></head>
<body><div class="topo"></div><div class="wrap">
<div class="cab"><div><div class="dia">{html.escape(base.dia_texto(js[0]["dia"]))}</div><h1>PREVISÃO 1GV</h1>
<div class="sub">Marcadores provisórios · aposta só se a perda inicial for inferior ao limite de cada jogo</div></div>
<div class="badge"><b>{total}</b><span>{"JOGO" if total == 1 else "JOGOS"}{n}</span></div></div>
<div class="prov"><b>⚠ PROVISÓRIO</b><span>Ainda sem os onzes. Quando saírem os 11 iniciais, recebes os marcadores definitivos num novo alerta (cerca de 1 hora antes de cada jogo).</span></div>
<div class="cab2"><div>Hora</div><div>Marcador previsto · prob. do 1.º golo</div><div>Paga a dobrar</div><div>Aposta</div></div>
{"".join(_linha(j) for j in js)}
{_ausencias_html(js)}
<div class="nota">Não apostes só com esta previsão: espera pelo alerta com os marcadores definitivos.</div>
<div class="rodape"><div>Paga a dobrar = o marcador faz o 1.º golo e a equipa dele não ganha · perda lista = com as odds que enviaste · Alt. = alternativa (? = em dúvida)</div>
<b>+18 · Aposta com responsabilidade</b></div></div>
<script>window.addEventListener('load',function(){{document.documentElement.setAttribute('data-h',Math.ceil(document.body.getBoundingClientRect().height));}});</script>
</body></html>"""


def gerar_paginas(js):
    lotes = [js[i:i + JOGOS_POR_IMAGEM] for i in range(0, len(js), JOGOS_POR_IMAGEM)]
    return [base.html_para_png(pagina_html(l, len(js), n, len(lotes))) for n, l in enumerate(lotes, 1)]
