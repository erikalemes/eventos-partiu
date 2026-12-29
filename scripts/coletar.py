# -*- coding: utf-8 -*-
"""
Eventos - Partiu?! : robo de coleta de eventos reais.

Fontes (plataformas publicas de venda de ingressos):
  - Sympla     : busca publica por cidade (cartoes de evento no HTML)
  - Eventbrite : paginas publicas de busca por cidade (window.__SERVER_DATA__)

Saida: docs/dados.js  ->  window.EVENTOS_DATA = {...}

Regras de honestidade dos dados:
  - Nada e inventado: todo campo vem da fonte; campo ausente fica vazio.
  - Preco so aparece quando a fonte informa (a listagem quase nunca informa),
    entao o app manda o usuario "ver no site" pelo link oficial.
  - Todo evento carrega nome da fonte + URL original + horario da coleta.

Uso:
  python scripts/coletar.py                     # coleta e grava docs/dados.js
  python scripts/coletar.py --verifica-fontes   # falha se a Sympla veio vazia
"""
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
FUSO_BRASILIA = timezone(timedelta(hours=-3))
PAUSA_ENTRE_REQUISICOES = 1.5  # segundos, para nao sobrecarregar as fontes
PAGINAS_SYMPLA_POR_CIDADE = 6  # 24 eventos por pagina
PAGINAS_SYMPLA_POR_TIPO = 2
FILTROS_SYMPLA = [
    ("show-musica-festa", "&cl=musica-e-balada"),
    ("teatro-espetaculo", "&cl=teatro"),
    ("experiencias", "&cl=passeios-e-tours"),
    ("gratuitos", "&isfree=true"),
]
MINIMO_SYMPLA = 100  # abaixo disso o workflow acusa falha
MAX_DIAS_FUTURO = 240  # ignora eventos a mais de ~8 meses (incham o arquivo)

MESES_PT = {"jan": 1, "fev": 2, "mar": 3, "abr": 4, "mai": 5, "jun": 6,
            "jul": 7, "ago": 8, "set": 9, "out": 10, "nov": 11, "dez": 12}


def log(*args):
    print("[coletar]", *args, flush=True)


def sem_acento(texto):
    return unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode("ascii")


def normaliza_nome(texto):
    """Chave de comparacao: minusculas, sem acento, sem pontuacao, espacos unicos."""
    t = sem_acento(texto).lower()
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


class AcessoRecusado(Exception):
    """A fonte nao permite acesso automatizado."""


def baixa(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "pt-BR,pt;q=0.9"})
    with urllib.request.urlopen(req, timeout=40) as resp:
        return resp.read().decode("utf-8", "ignore")


# ------------------------------------------------- classificador de categoria

CATEGORIAS = [
    ("infantil",     ["infantil", "crianca", "kids", "para criancas", "circo"]),
    ("teatro",       ["teatro", "espetaculo", "peca ", "drama", "musical "]),
    ("stand-up",     ["stand up", "stand-up", "standup", "humor", "comedy", "comedia"]),
    ("shows",        ["show", "tributo", "turne", "tour ", "ao vivo", "banda", "cantor", "sertanejo", "pagode", "samba", "rock", "mpb", "rap ", "forro", "eletronic"]),
    ("festas",       ["festa", "balada", "festival", "bloco", "arraia", "reveillon", "halloween", "after", "sunset"]),
    ("gastronomia",  ["gastronom", "degustacao", "cerveja", "vinho", "torresmo", "churrasco", "food", "culinar", "boteco", "cafe "]),
    ("cursos",       ["curso", "workshop", "oficina", "aula", "treinamento", "capacitacao", "imersao", "bootcamp", "masterclass"]),
    ("congressos",   ["congresso", "palestra", "simposio", "seminario", "summit", "conferencia", "forum", "encontro tecnico"]),
    ("esportes",     ["corrida", "maratona", "pedal", "ciclismo", "campeonato", "torneio", "esport", "luta", "jiu", "crossfit", "trilha"]),
    ("religiosos",   ["gospel", "louvor", "adoracao", "igreja", "catolic", "evangel", "espirit", "retiro"]),
    ("feiras",       ["feira", "bazar", "brecho", "expo ", "exposicao de produtos"]),
    ("exposicoes",   ["exposicao", "mostra", "museu", "galeria", "vernissage"]),
    ("danca",        ["danca", "ballet", "forrozeada", "zouk", "salsa"]),
    ("literatura",   ["literatura", "livro", "sarau", "poesia", "leitura"]),
    ("tecnologia",   ["tecnologia", "tech", "startup", "programacao", "dev ", "inteligencia artificial", "games", "geek"]),
    ("negocios",     ["negocio", "empreended", "marketing", "vendas", "financas", "investiment", "lideranca"]),
    ("universitarios", ["universitar", "calouros", "atletica", "intercurso"]),
    ("lazer",        ["parque aquatico", "zoologico", "zoo ", "aquario", "passeio", "city tour", "tour ", "experiencia", "arena laser", "laser game", "kart", "escape", "boliche", "termas", "hot park", "balneario"]),
]

# Coleções reais da Sympla (uuid exato das seções da página de cidade) e as
# etiquetas de categoria da Eventbrite -> categorias do app. As coleções de
# teatro/shows/infantil sao a fonte mais confiavel de categoria (o titulo de uma
# peca raramente traz a palavra "teatro").
MAPA_COLECAO = {
    "show-musica-festa": ["shows"],
    "teatro-espetaculo": ["teatro"],
    "infantil": ["infantil"],
    "curso-workshop": ["cursos"],
    "experiencias": ["lazer"],
    "gastronomia": ["gastronomia"],
    "congresso-palestra": ["congressos"],
    "esporte": ["esportes"],
    "religioso": ["religiosos"],
    "Music": ["shows"], "Performing & Visual Arts": ["teatro"], "Food & Drink": ["gastronomia"],
    "Business & Professional": ["negocios"], "Sports & Fitness": ["esportes"],
    "Religion & Spirituality": ["religiosos"], "Family & Education": ["infantil"],
    "Science & Technology": ["tecnologia"], "Community & Culture": ["exposicoes"],
}


def classifica(nome, descricao="", dicas=None):
    texto = " " + normaliza_nome(nome + " " + (descricao or "")) + " "
    achadas = []
    for dica in dicas or []:
        for cat in MAPA_COLECAO.get(dica, []):
            if cat not in achadas:
                achadas.append(cat)
    for cat, chaves in CATEGORIAS:
        if cat in achadas:
            continue
        if any(chave in texto for chave in chaves):
            achadas.append(cat)
    return achadas or ["outros"]


def eh_gratuito(nome, descricao=""):
    texto = normaliza_nome(nome + " " + (descricao or ""))
    return any(p in texto for p in ["gratuito", "gratis", "entrada franca", "entrada livre", "free "])


# ---------------------------------------------------------------- Sympla

def extrai_sympla(html):
    """Le os cartoes de evento da busca da Sympla (nome, link, data, cidade)."""
    eventos = []
    for cartao in re.findall(r'<article[^>]*data-testid="event-card".*?</article>', html, re.S):
        m = re.search(r'<a href="(https://[^"]+)"[^>]*>(.*?)</a>', cartao, re.S)
        if not m:
            continue
        linhas = [_limpa_texto_html(p) for p in re.findall(r"<p[^>]*>(.*?)</p>", cartao, re.S)]
        lugar = next((x for x in (re.match(r"^(.+?) · ([A-Z]{2})$", p) for p in linhas) if x), None)
        img = re.search(r'<img src="(https://[^"]+)"', cartao)
        eventos.append({
            "url": m.group(1), "nome": _limpa_texto_html(m.group(2)),
            "quando": linhas[0] if linhas else "",
            "cidade": lugar.group(1) if lugar else "", "uf": lugar.group(2) if lugar else "",
            "imagem": img.group(1) if img else "",
        })
    return eventos


def total_sympla(html):
    m = re.search(r"(\d[\d.]*)\s*eventos? encontrados?", re.sub(r"<[^>]+>", "", html))
    return int(m.group(1).replace(".", "")) if m else 0


def parse_quando_sympla(texto, hoje):
    """Devolve (inicio, hora, fim). A Sympla so omite o ano quando e o ano corrente.
    'Sáb, 10 jan 2027 · 20h30' | '26 a 27 fev 2027' | '31 dez 2026 a 1 jan 2027'"""
    t = sem_acento(texto.replace("·", " ")).lower()
    m_hora = re.search(r"\b(\d{1,2})h(\d{2})?\b", t)
    hora = f"{int(m_hora.group(1)):02d}:{m_hora.group(2) or '00'}" if m_hora else ""
    if re.search(r"\bhoje\b", t):
        return hoje, hora, ""
    if re.search(r"\bamanha\b", t):
        amanha = datetime.strptime(hoje, "%Y-%m-%d") + timedelta(days=1)
        return amanha.strftime("%Y-%m-%d"), hora, ""

    def iso(dia, mes, ano):
        try:
            return datetime(int(ano), MESES_PT[mes[:3]], int(dia)).strftime("%Y-%m-%d")
        except (KeyError, ValueError):
            return ""

    m = re.search(r"(\d{1,2})(?: ([a-z]{3})[a-z]*)?(?: (\d{4}))? a (\d{1,2}) ([a-z]{3})[a-z]*(?: (\d{4}))?", t)
    if m:
        d1, m1, a1, d2, m2, a2 = m.groups()
        a2 = a2 or hoje[:4]
        return iso(d1, m1 or m2, a1 or a2), hora, iso(d2, m2, a2)
    m = re.search(r"(\d{1,2}) ([a-z]{3})[a-z]*(?: (\d{4}))?", t)
    if m:
        return iso(m.group(1), m.group(2), m.group(3) or hoje[:4]), hora, ""
    return "", "", ""


def normaliza_sympla(bruto, cidade_alvo, hoje=None, colecao=""):
    hoje = hoje or datetime.now(FUSO_BRASILIA).strftime("%Y-%m-%d")
    data_ini, hora, data_fim = parse_quando_sympla(bruto["quando"], hoje)
    nome, url = bruto["nome"], bruto["url"]
    # Para cidade sem eventos a Sympla mostra sugestoes do pais todo: fora do
    # estado pesquisado nao entra.
    if not nome or not data_ini or not bruto["cidade"] or bruto["uf"] != cidade_alvo["uf"]:
        return None
    return {
        "nome": nome,
        "descricao": "",
        "categorias": classifica(nome, dicas=[colecao]),
        "dataInicio": data_ini,
        "horaInicio": hora,
        "dataFim": data_fim,
        "horaFim": "",
        "local": "",
        "endereco": "",
        "bairro": "",
        "cidade": bruto["cidade"],
        "uf": bruto["uf"],
        "lat": None,
        "lon": None,
        "gratuito": colecao == "gratuitos" or eh_gratuito(nome),
        "online": False,
        "urlIngresso": url,
        "urlInfo": url,
        "imagem": bruto["imagem"],
        "fonte": "Sympla",
        "fonteUrl": url,
        "tipoFonte": "plataforma",
        "organizador": "",
    }


def coleta_sympla(cidade, baixador=baixa):
    """Percorre a busca geral da cidade e as buscas por tipo, que dao a categoria."""
    slug = cidade["slugSympla"]
    geral = f"https://www.sympla.com.br/eventos?city={slug}"
    buscas = [("", geral, PAGINAS_SYMPLA_POR_CIDADE)] + [
        (colecao, geral + filtro, PAGINAS_SYMPLA_POR_TIPO) for colecao, filtro in FILTROS_SYMPLA
    ] + [("curso-workshop", f"https://www.sympla.com.br/eventos/{slug}/curso-workshop", 1)]
    eventos = []
    for colecao, base, max_paginas in buscas:
        achados = 0
        for pagina in range(1, max_paginas + 1):
            url = base + (f"&page={pagina}" if pagina > 1 else "")
            try:
                html = baixador(url)
            except Exception as erro:  # fonte fora do ar nao derruba a coleta
                log(f"  AVISO sympla {slug} {colecao or 'geral'} p{pagina}: {erro}")
                break
            brutos = extrai_sympla(html)
            novos = [n for n in (normaliza_sympla(b, cidade, colecao=colecao) for b in brutos) if n]
            eventos.extend(novos)
            achados += len(brutos)
            time.sleep(PAUSA_ENTRE_REQUISICOES)
            if not novos or achados >= total_sympla(html):
                break
        if not colecao and not eventos:
            break  # cidade sem eventos: as buscas por tipo tambem viriam vazias
    log(f"  sympla {slug}: {len({e['urlInfo'] for e in eventos})} eventos")
    return eventos


# ---------------------------------------------------------------- Eventbrite

def extrai_eventbrite(html):
    i = html.find("window.__SERVER_DATA__")
    if i < 0:
        return []
    i = html.find("{", i)
    try:
        dados, _ = json.JSONDecoder().raw_decode(html[i:])
        return (dados.get("search_data", {}).get("events", {}) or {}).get("results", []) or []
    except (json.JSONDecodeError, AttributeError):
        return []


def normaliza_eventbrite(bruto, cidade_alvo):
    if bruto.get("is_cancelled"):
        return None
    nome = (bruto.get("name") or "").strip()
    data_ini = bruto.get("start_date") or ""
    url = bruto.get("url") or ""
    if not nome or not data_ini or not url:
        return None
    venue = bruto.get("primary_venue") or {}
    end = venue.get("address") or {}
    etiquetas = [t.get("display_name", "") for t in (bruto.get("tags") or [])]
    resumo = (bruto.get("summary") or "").strip()
    # A busca da Eventbrite devolve eventos de toda a regiao (Santos, Sao Paulo,
    # Sao Jose dos Campos... aparecem na busca de Sao Sebastiao). O endereco do
    # local e a fonte da verdade: so aceitamos o evento se a cidade do local for
    # de fato a cidade pesquisada. Sem isso, carimbariamos falsamente o local.
    cidade_fonte = (end.get("city") or "").strip()
    if not cidade_fonte or normaliza_nome(cidade_fonte) != normaliza_nome(cidade_alvo["nome"]):
        return None
    return {
        "nome": nome,
        "descricao": resumo[:280],
        "categorias": classifica(nome, resumo, dicas=etiquetas),
        "dataInicio": data_ini,
        "horaInicio": (bruto.get("start_time") or "")[:5],
        "dataFim": bruto.get("end_date") or "",
        "horaFim": (bruto.get("end_time") or "")[:5],
        "local": (venue.get("name") or "").strip(),
        "endereco": (end.get("address_1") or "").strip(),
        "bairro": "",
        "cidade": cidade_alvo["nome"],
        "uf": cidade_alvo["uf"],
        "lat": float(end["latitude"]) if end.get("latitude") else None,
        "lon": float(end["longitude"]) if end.get("longitude") else None,
        "gratuito": eh_gratuito(nome, resumo),
        "online": bool(bruto.get("is_online_event")),
        "urlIngresso": bruto.get("tickets_url") or url,
        "urlInfo": url,
        "imagem": ((bruto.get("image") or {}).get("url") or ""),
        "fonte": "Eventbrite",
        "fonteUrl": url,
        "tipoFonte": "plataforma",
        "organizador": "",
    }


def coleta_eventbrite(cidade, baixador=baixa):
    url = f"https://www.eventbrite.com.br/d/brazil--{cidade['slugEventbrite']}/all-events/"
    try:
        html = baixador(url)
    except urllib.error.HTTPError as erro:
        if erro.code in (401, 403, 405, 429):
            raise AcessoRecusado(erro) from erro
        log(f"  AVISO eventbrite {cidade['slugEventbrite']}: {erro}")
        return []
    except Exception as erro:
        log(f"  AVISO eventbrite {cidade['slugEventbrite']}: {erro}")
        return []
    brutos = extrai_eventbrite(html)
    novos = [n for n in (normaliza_eventbrite(b, cidade) for b in brutos) if n]
    log(f"  eventbrite {cidade['slugEventbrite']}: {len(novos)} eventos")
    time.sleep(PAUSA_ENTRE_REQUISICOES)
    return novos


# ---------------------------------------------------------------- Goiânia Pulsa
# Agenda oficial de turismo de Goiânia. Cobre eventos institucionais e de grande
# porte que nao passam por bilheteria (Centro de Convencoes, Teatro Goiania,
# Centro Cultural Oscar Niemeyer, Bosque dos Buritis, feiras, congressos). Traz
# titulo + data + local + link para a pagina do evento (a fonte que a usuaria
# segue manualmente). Sem hora na listagem -> confiabilidade "incompleta".

GOIANIAPULSA_URL = "https://goianiapulsa.tur.br/eventos/"

# venue -> cidade da regiao metropolitana (padrao Goiania)
_CIDADES_REGIAO = [
    ("aparecida", ("Aparecida de Goiânia", "GO")),
    ("trindade", ("Trindade", "GO")),
    ("anapolis", ("Anápolis", "GO")),
    ("caldas novas", ("Caldas Novas", "GO")),
    ("senador canedo", ("Senador Canedo", "GO")),
]


def _limpa_texto_html(t):
    import html as _html
    return _html.unescape(re.sub(r"<[^>]+>", "", t)).strip()


def extrai_goianiapulsa(html):
    eventos = []
    for m in re.finditer(r'<a href="(https://goianiapulsa\.tur\.br/evento/[^"]+)" class="evento-item.*?</a>', html, re.S):
        bloco, url = m.group(0), m.group(1)
        partes = [_limpa_texto_html(t) for t in re.findall(r">([^<]{2,})<", bloco)]
        partes = [p for p in partes if p]
        data = next((p for p in partes if re.match(r"\d{1,2}/\d{1,2}/\d{4}", p)), "")
        resto = [p for p in partes if p != data]
        titulo = resto[0] if resto else ""
        local = resto[1] if len(resto) > 1 else ""
        if titulo and data:
            eventos.append({"url": url, "data": data, "titulo": titulo, "local": local})
    return eventos


def normaliza_goianiapulsa(bruto):
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", bruto["data"])
    if not m:
        return None
    dia, mes, ano = m.groups()
    data_ini = f"{ano}-{int(mes):02d}-{int(dia):02d}"
    nome = bruto["titulo"].strip()
    url = bruto["url"]
    local = re.split(r"\s+[–-]\s+", bruto.get("local", ""))[0].strip()  # tira sufixo apos "– Estande X"
    cidade, uf = "Goiânia", "GO"
    alvo = normaliza_nome(bruto.get("local", ""))
    if "goiania" not in alvo:  # se Goiania aparece no local, ela prevalece
        for chave_reg, (c, u) in _CIDADES_REGIAO:
            if chave_reg in alvo:
                cidade, uf = c, u
                break
    if not nome or not url:
        return None
    return {
        "nome": nome,
        "descricao": "",
        "categorias": classifica(nome),
        "dataInicio": data_ini,
        "horaInicio": "",
        "dataFim": "",
        "horaFim": "",
        "local": local,
        "endereco": "",
        "bairro": "",
        "cidade": cidade,
        "uf": uf,
        "lat": None,
        "lon": None,
        "gratuito": eh_gratuito(nome),
        "online": False,
        "urlIngresso": url,
        "urlInfo": url,
        "imagem": "",
        "fonte": "Goiânia Pulsa",
        "fonteUrl": url,
        "tipoFonte": "institucional",
        "organizador": "",
    }


def coleta_goianiapulsa(baixador=baixa):
    try:
        html = baixador(GOIANIAPULSA_URL)
    except Exception as erro:
        log(f"  AVISO goiania pulsa: {erro}")
        return []
    novos = [n for n in (normaliza_goianiapulsa(b) for b in extrai_goianiapulsa(html)) if n]
    log(f"  goiania pulsa: {len(novos)} eventos")
    time.sleep(PAUSA_ENTRE_REQUISICOES)
    return novos


# --------------------------------------------------------------- CCGO
# Centro de Convencoes de Goiania (fonte oficial, prioridade da usuaria).
# A pagina de eventos lista so os que ainda vao acontecer; data, hora e espaco
# ficam na pagina de cada um. Avisos sem data (ex.: recesso) sao descartados.

CCGO_URL = "https://www.ccgo.com.br/eventos/"


def extrai_links_ccgo(html):
    links = re.findall(r'href="(https://www\.ccgo\.com\.br/eventos/(?!feed|page)[^"/]+/)"', html)
    return list(dict.fromkeys(links))


def extrai_ccgo(html, url):
    """Le a pagina de um evento. Devolve None se nao houver data do evento."""
    m_t = re.search(r"<title>(.*?)</title>", html, re.S)
    titulo = re.sub(r"\s+-\s+CCGO$", "", _limpa_texto_html(m_t.group(1))) if m_t else ""
    corpo = re.sub(r"<(style|script|svg)[^>]*>.*?</\1>", " ", html, flags=re.S)
    nos = [re.sub(r"\s+", " ", _limpa_texto_html(n)) for n in re.split(r"<[^>]+>", corpo)]
    nos = [n for n in nos if n]
    data_ini = data_fim = ""
    # selo da data: tres textos seguidos, "20" / "dezembro" / "2026"
    for dia, mes, ano in zip(nos, nos[1:], nos[2:]):
        if re.fullmatch(r"\d{1,2}", dia) and re.fullmatch(r"20\d{2}", ano) and sem_acento(mes).lower() in MESES_EXTENSO:
            data_ini = _data_extenso(dia, mes, ano, ano)
            break
    if not titulo or not data_ini:
        return None

    def depois_de(rotulo):
        i = next((i for i, n in enumerate(nos[:-1]) if n == rotulo), -1)
        return nos[i + 1] if i >= 0 and not nos[i + 1].endswith(":") else ""

    ini, fim = extrai_datas_texto_pt(depois_de("Data:"), data_ini)
    if ini == data_ini and fim > ini:
        data_fim = fim
    m_hora = re.match(r"(\d{1,2})(?:h|:)(\d{2})?", depois_de("Hora:"))
    hora = f"{int(m_hora.group(1)):02d}:{m_hora.group(2) or '00'}" if m_hora else ""
    espaco = depois_de("Local:")
    return {
        "nome": titulo,
        "descricao": "",
        "categorias": classifica(titulo),
        "dataInicio": data_ini,
        "horaInicio": hora,
        "dataFim": data_fim,
        "horaFim": "",
        "local": "Centro de Convenções de Goiânia" + (" - " + espaco if espaco else ""),
        "endereco": "Rua 4, 1400, Setor Central",
        "bairro": "Setor Central",
        "cidade": "Goiânia",
        "uf": "GO",
        "lat": None, "lon": None,
        "gratuito": eh_gratuito(titulo),
        "online": False,
        "urlIngresso": url,
        "urlInfo": url,
        "imagem": "",
        "fonte": "Centro de Convenções GO",
        "fonteUrl": url,
        "tipoFonte": "oficial",
        "organizador": "",
    }


def coleta_ccgo(baixador=baixa):
    try:
        links = extrai_links_ccgo(baixador(CCGO_URL))
    except Exception as erro:
        log(f"  AVISO ccgo: {erro}")
        return []
    eventos = []
    for url in links[:20]:  # limite de cortesia
        time.sleep(PAUSA_ENTRE_REQUISICOES)
        try:
            ev = extrai_ccgo(baixador(url), url)
        except Exception as erro:
            log(f"  AVISO ccgo {url}: {erro}")
            continue
        if ev:
            eventos.append(ev)
    log(f"  centro de convencoes goiania: {len(eventos)} eventos ({len(links)} paginas)")
    return eventos


# --------------------------------------------------------------- Ulysses (Brasilia)
# Centro de Convencoes Ulysses Guimaraes: agenda oficial com JSON-LD schema.org/Event.

ULYSSES_URL = "https://ulysses.tur.br/agenda/"


def extrai_ulysses(html):
    eventos = []
    for m in re.finditer(r'<script type=.application/ld\+json.>(.*?)</script>', html, re.S):
        try:
            dados = json.loads(m.group(1))
        except json.JSONDecodeError:
            continue
        for item in (dados if isinstance(dados, list) else [dados]):
            if isinstance(item, dict) and "Event" in str(item.get("@type", "")):
                eventos.append(item)
    return eventos


def normaliza_ulysses(bruto):
    import html as _html
    nome = _html.unescape((bruto.get("name") or "")).strip()
    ini = (bruto.get("startDate") or "")[:16]
    url = bruto.get("url") or ""
    if not nome or len(ini) < 10 or not url:
        return None
    auditorio = ((bruto.get("location") or {}).get("name") or "").strip()
    return {
        "nome": nome,
        "descricao": _html.unescape((bruto.get("description") or "")).strip()[:280],
        "categorias": classifica(nome),
        "dataInicio": ini[:10],
        "horaInicio": ini[11:16],
        "dataFim": (bruto.get("endDate") or "")[:10],
        "horaFim": (bruto.get("endDate") or "")[11:16],
        "local": ("Centro de Convenções Ulysses Guimarães" + (" - " + auditorio if auditorio else "")),
        "endereco": "SDC Eixo Monumental",
        "bairro": "",
        "cidade": "Brasília",
        "uf": "DF",
        "lat": None, "lon": None,
        "gratuito": eh_gratuito(nome),
        "online": False,
        "urlIngresso": url,
        "urlInfo": url,
        "imagem": bruto.get("image") or "",
        "fonte": "Ulysses Centro de Convenções",
        "fonteUrl": url,
        "tipoFonte": "oficial",
        "organizador": "",
    }


def coleta_ulysses(baixador=baixa):
    try:
        html = baixador(ULYSSES_URL)
    except Exception as erro:
        log(f"  AVISO ulysses: {erro}")
        return []
    novos = [n for n in (normaliza_ulysses(b) for b in extrai_ulysses(html)) if n]
    log(f"  ulysses (brasilia): {len(novos)} eventos")
    time.sleep(PAUSA_ENTRE_REQUISICOES)
    return novos


# --------------------------------------------------------------- Shopping Cerrado
# Pagina "Acontece": lista de posts; a data fica no texto do post ("16 de Julho",
# "ate 19 de Julho"). Boa fonte de eventos infantis e gratuitos em Goiania.

CERRADO_URL = "https://shoppingcerrado.com.br/acontece/"
MESES_EXTENSO = {"janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4, "maio": 5, "junho": 6,
                 "julho": 7, "agosto": 8, "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12}


def _data_extenso(dia, mes_txt, ano, hoje):
    mes = MESES_EXTENSO.get(sem_acento(mes_txt).lower())
    if not mes:
        return ""
    # Sem ano explicito, assume o ano corrente. NUNCA chuta ano futuro: um post
    # antigo com data passada deve ser filtrado como encerrado, nao virar um
    # "evento" inventado no ano seguinte.
    ano = int(ano) if ano else int(hoje[:4])
    try:
        datetime(int(ano), mes, int(dia))
    except ValueError:
        return ""
    return f"{ano}-{mes:02d}-{int(dia):02d}"


def extrai_datas_texto_pt(texto, hoje):
    """Acha intervalo de datas em texto corrido pt-BR. Devolve (ini, fim) ou ('','')."""
    t = " " + re.sub(r"\s+", " ", texto) + " "
    # "03 de Julho à 02 de Agosto( de 2026)?" - intervalo cruzando meses
    m = re.search(r"(\d{1,2})\s+de\s+([a-zçA-ZÇ]+)\s+(?:a|à|ate|até)\s+(\d{1,2})\s+de\s+([a-zçA-ZÇ]+)(?:\s+de\s+(\d{4}))?", t)
    if m:
        d1, mes1, d2, mes2, ano = m.groups()
        ini = _data_extenso(d1, mes1, ano, hoje)
        fim = _data_extenso(d2, mes2, ano, hoje)
        if ini and fim:
            return ini, fim
    # "de 16 a 19 de julho( de 2026)?" / "16 a 19 de julho"
    m = re.search(r"(\d{1,2})\s*(?:a|à|ate|até)\s*(\d{1,2})\s+de\s+([a-zçA-ZÇ]+)(?:\s+de\s+(\d{4}))?", t)
    if m:
        d1, d2, mes, ano = m.groups()
        ini = _data_extenso(d1, mes, ano, hoje)
        fim = _data_extenso(d2, mes, ano, hoje)
        if ini and fim:
            return ini, fim
    # "ate 19 de julho" -> em cartaz ate la
    m = re.search(r"(?:ate|até)\s+(\d{1,2})\s+de\s+([a-zçA-ZÇ]+)(?:\s+de\s+(\d{4}))?", t, re.I)
    if m:
        fim = _data_extenso(m.group(1), m.group(2), m.group(3), hoje)
        if fim:
            return hoje, fim
    # "dia 19 de julho( de 2026)?" ou primeira data por extenso
    m = re.search(r"(\d{1,2})\s+de\s+([a-zçA-ZÇ]+)(?:\s+de\s+(\d{4}))?", t)
    if m:
        ini = _data_extenso(m.group(1), m.group(2), m.group(3), hoje)
        if ini:
            return ini, ""
    return "", ""


def coleta_cerrado(baixador=baixa, hoje=None):
    hoje = hoje or datetime.now(FUSO_BRASILIA).strftime("%Y-%m-%d")
    try:
        listagem = baixador(CERRADO_URL)
    except Exception as erro:
        log(f"  AVISO shopping cerrado: {erro}")
        return []
    urls = []
    for u in re.findall(r'href="(https://shoppingcerrado\.com\.br/acontece/[^"]{5,})"', listagem):
        if u.rstrip("/") != CERRADO_URL.rstrip("/") and u not in urls:
            urls.append(u)
    eventos = []
    for u in urls[:15]:  # limite de cortesia
        try:
            pagina = baixador(u)
        except Exception:
            continue
        m_t = re.search(r"<h1[^>]*>(.*?)</h1>", pagina, re.S) or re.search(r"<title>(.*?)</title>", pagina, re.S)
        titulo = _limpa_texto_html(m_t.group(1)) if m_t else ""
        titulo = re.split(r"\s+[–|-]\s+", titulo)[0]  # tira sufixo "– Cerrado – O shopping..."
        titulo = re.sub(r"[\U0001F000-\U0001FAFF☀-➿]+", "", titulo).strip()  # tira emojis
        sem_estilos = re.sub(r"<(style|script)[^>]*>.*?</\1>", " ", pagina, flags=re.S)
        corpo = re.sub(r"<[^>]+>", " ", sem_estilos)
        ini, fim = extrai_datas_texto_pt(corpo, hoje)
        if not titulo or not ini:
            continue  # sem data confiavel, nao inventa
        eventos.append({
            "nome": titulo,
            "descricao": "",
            "categorias": classifica(titulo),
            "dataInicio": ini,
            "horaInicio": "",
            "dataFim": fim,
            "horaFim": "",
            "local": "Shopping Cerrado",
            "endereco": "Av. Anhanguera, 10790",
            "bairro": "Setor Aeroviário",
            "cidade": "Goiânia",
            "uf": "GO",
            "lat": None, "lon": None,
            "gratuito": eh_gratuito(titulo, corpo[:8000]),
            "online": False,
            "urlIngresso": u,
            "urlInfo": u,
            "imagem": "",
            "fonte": "Shopping Cerrado",
            "fonteUrl": u,
            "tipoFonte": "oficial",
            "organizador": "",
        })
        time.sleep(PAUSA_ENTRE_REQUISICOES)
    log(f"  shopping cerrado: {len(eventos)} eventos")
    return eventos


# --------------------------------------------------- Theatro Municipal de SP
# Fonte oficial. A listagem (Elementor/JetEngine) pareia link do evento com as
# datas dd/mm/aaaa dentro de cada item de grade; os titulos limpos vem da API
# REST do WordPress. Ano fora da faixa plausivel e artefato de CSS e cai fora.

THEATRO_SP_LISTA = "https://theatromunicipal.org.br/pt-br/programacao/"
THEATRO_SP_API = "https://theatromunicipal.org.br/wp-json/wp/v2/eventos?per_page=100&_fields=title,link"


def extrai_theatromunicipal(html_lista, json_api, hoje):
    try:
        posts = json.loads(json_api)
        titulos = {p["link"].rstrip("/"): _limpa_texto_html(p["title"]["rendered"]) for p in posts}
    except (json.JSONDecodeError, KeyError, TypeError):
        titulos = {}
    ano_min, ano_max = int(hoje[:4]) - 1, int(hoje[:4]) + 2
    eventos = []
    for item in re.split(r"jet-listing-grid__item", html_lista)[1:]:
        m_link = re.search(r'href="(https://theatromunicipal\.org\.br/eventos/[a-z0-9-]+/)"', item)
        if not m_link:
            continue
        url = m_link.group(1)
        datas = []
        for d, mes, ano in re.findall(r"(\d{2})/(\d{2})/(\d{4})", item):
            if ano_min <= int(ano) <= ano_max and 1 <= int(mes) <= 12 and 1 <= int(d) <= 31:
                datas.append(f"{ano}-{mes}-{d}")
        if not datas:
            continue
        titulo = titulos.get(url.rstrip("/"), "")
        if not titulo:
            # fallback: o titulo e o texto mais longo do cartao antes da primeira
            # data (os demais nos sao rotulos curtos: "Evento Pago", "Opera"...)
            nos = [_limpa_texto_html(t) for t in re.findall(r">([^<>]{3,90})<", item)]
            antes_da_data = []
            for no in nos:
                if re.search(r"\d{2}/\d{2}/\d{4}", no):
                    break
                antes_da_data.append(no)
            candidatos = [n for n in antes_da_data if n.lower() not in ("evento pago", "evento gratuito")]
            titulo = max(candidatos, key=len) if candidatos else ""
        if not titulo:
            continue  # sem titulo confiavel, nao chuta
        texto_item = re.sub(r"<[^>]+>", " ", item)
        eventos.append({
            "nome": titulo,
            "descricao": "",
            "categorias": uniao_categorias(classifica(titulo), ["teatro"]),
            "dataInicio": min(datas),
            "horaInicio": "",
            "dataFim": max(datas) if max(datas) != min(datas) else "",
            "horaFim": "",
            "local": "Theatro Municipal de São Paulo",
            "endereco": "Praça Ramos de Azevedo, s/n, República",
            "bairro": "República",
            "cidade": "São Paulo",
            "uf": "SP",
            "lat": None, "lon": None,
            "gratuito": "evento gratuito" in texto_item.lower(),
            "online": False,
            "urlIngresso": url,
            "urlInfo": url,
            "imagem": "",
            "fonte": "Theatro Municipal SP",
            "fonteUrl": url,
            "tipoFonte": "oficial",
            "organizador": "",
        })
    # o mesmo evento pode aparecer em mais de uma vitrine da pagina
    return remove_duplicados(eventos)


def coleta_theatromunicipal(baixador=baixa, hoje=None):
    hoje = hoje or datetime.now(FUSO_BRASILIA).strftime("%Y-%m-%d")
    try:
        html_lista = baixador(THEATRO_SP_LISTA)
        json_api = baixador(THEATRO_SP_API)
    except Exception as erro:
        log(f"  AVISO theatro municipal sp: {erro}")
        return []
    novos = extrai_theatromunicipal(html_lista, json_api, hoje)
    log(f"  theatro municipal sp: {len(novos)} eventos")
    time.sleep(PAUSA_ENTRE_REQUISICOES)
    return novos


# --------------------------------------------------------- Pirenópolis Tur
# Agenda oficial de turismo de Pirenopolis: cada evento e um link no formato
# /eventos/AAAA-MM-DD/Titulo+Do+Evento (data e titulo dentro do endereco).

PIRENOPOLIS_TUR_URL = "https://pirenopolis.tur.br/eventos"


def extrai_pirenopolistur(html):
    from urllib.parse import unquote
    eventos, vistos = [], set()
    for href in re.findall(r'href="(/eventos/\d{4}-\d{2}-\d{2}/[^"]+)"', html):
        if href in vistos:
            continue
        vistos.add(href)
        m = re.match(r"/eventos/(\d{4}-\d{2}-\d{2})/(.+)", href)
        nome = unquote(m.group(2).replace("+", " ")).strip().rstrip(".")
        if not nome:
            continue
        eventos.append({
            "nome": nome,
            "descricao": "",
            "categorias": classifica(nome),
            "dataInicio": m.group(1),
            "horaInicio": "",
            "dataFim": "",
            "horaFim": "",
            "local": "",
            "endereco": "",
            "bairro": "",
            "cidade": "Pirenópolis",
            "uf": "GO",
            "lat": None, "lon": None,
            "gratuito": eh_gratuito(nome),
            "online": False,
            "urlIngresso": "https://pirenopolis.tur.br" + href,
            "urlInfo": "https://pirenopolis.tur.br" + href,
            "imagem": "",
            "fonte": "Pirenópolis Tur",
            "fonteUrl": "https://pirenopolis.tur.br" + href,
            "tipoFonte": "institucional",
            "organizador": "",
        })
    return eventos


def coleta_pirenopolistur(baixador=baixa):
    try:
        html = baixador(PIRENOPOLIS_TUR_URL)
    except Exception as erro:
        log(f"  AVISO pirenopolis tur: {erro}")
        return []
    novos = extrai_pirenopolistur(html)
    log(f"  pirenopolis tur: {len(novos)} eventos")
    time.sleep(PAUSA_ENTRE_REQUISICOES)
    return novos


# --------------------------------------------------------------- links avulsos
# Bilheterias sem listagem publica por cidade (ex.: BaladAPP) nao permitem
# varredura, mas as paginas individuais de evento sao legiveis. A usuaria
# registra o link em dados/eventos_avulsos.json e o robo extrai e acompanha.

NOMES_DOMINIO = {
    "baladapp.com.br": "BaladAPP",
    "ingresse.com": "Ingresse",
    "guicheweb.com.br": "Guichê Web",
    "bilheteriadigital.com": "Bilheteria Digital",
}


def _nome_da_fonte_pela_url(url):
    m = re.search(r"https?://(?:www\.)?([^/]+)", url)
    dominio = m.group(1).lower() if m else ""
    for chave_dom, nome in NOMES_DOMINIO.items():
        if dominio.endswith(chave_dom):
            return nome
    return dominio or "Link avulso"


def extrai_avulso(html, url, hoje):
    """Extrai um evento generico de uma pagina com og:title + datas em pt-BR."""
    m_t = re.search(r'property="og:title" content="([^"]+)"', html) or re.search(r"<title>(.*?)</title>", html, re.S)
    titulo = _limpa_texto_html(m_t.group(1)) if m_t else ""
    titulo = re.sub(r"^\s*BaladAPP\s*\|\s*", "", titulo).strip()
    sem = re.sub(r"<(style|script)[^>]*>.*?</\1>", " ", html, flags=re.S)
    corpo = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", sem))
    # bloco "Data: ..." tem prioridade sobre o resto do texto
    m_data = re.search(r"Data:\s*(.{5,80}?)(?:Local:|Hor[aá]rio:|$)", corpo)
    ini, fim = extrai_datas_texto_pt(m_data.group(1) if m_data else corpo[:6000], hoje)
    m_local = (re.search(r"Local:\s*(.{3,80}?)\s*/\s*[A-Z]{2}\b", corpo)
               or re.search(r"Local:\s*(.{3,60}?)(?:\s{2,}|\s+(?:Data|Hor[aá]rio|Classifica|Sobre|Ingressos)\b)", corpo))
    local_txt = m_local.group(1).strip() if m_local else ""
    # cidade/UF: "... - Goiânia / GO" no local ou no titulo da pagina
    cidade, uf = "", ""
    m_cid = re.search(r"([A-Za-zÀ-ú' ]{3,40})\s*/\s*([A-Z]{2})\b", local_txt + " " + corpo[:1200])
    if m_cid:
        cidade, uf = m_cid.group(1).strip(" -"), m_cid.group(2)
    local = local_txt.split(" - ")[0].strip() if local_txt else ""
    m_img = re.search(r'property="og:image" content="([^"]+)"', html)
    if not titulo or not ini or not cidade:
        return None  # sem dados minimos confiaveis, nao entra
    return {
        "nome": titulo,
        "descricao": "",
        "categorias": classifica(titulo),
        "dataInicio": ini,
        "horaInicio": "",
        "dataFim": fim,
        "horaFim": "",
        "local": local,
        "endereco": "",
        "bairro": "",
        "cidade": cidade,
        "uf": uf,
        "lat": None, "lon": None,
        "gratuito": eh_gratuito(titulo, corpo[:4000]),
        "online": False,
        "urlIngresso": url,
        "urlInfo": url,
        "imagem": (m_img.group(1) if m_img else ""),
        "fonte": _nome_da_fonte_pela_url(url),
        "fonteUrl": url,
        "tipoFonte": "plataforma",
        "organizador": "",
    }


def coleta_avulsos(baixador=baixa, hoje=None):
    hoje = hoje or datetime.now(FUSO_BRASILIA).strftime("%Y-%m-%d")
    arquivo = RAIZ / "dados" / "eventos_avulsos.json"
    if not arquivo.exists():
        return []
    try:
        urls = json.loads(arquivo.read_text(encoding="utf-8"))
    except json.JSONDecodeError as erro:
        log(f"  AVISO eventos_avulsos.json invalido: {erro}")
        return []
    eventos = []
    for item in urls:
        url = item["url"] if isinstance(item, dict) else item
        if not url.startswith("https://"):
            continue
        try:
            html = baixador(url)
        except Exception as erro:
            log(f"  AVISO link avulso {url[:60]}: {erro}")
            continue
        ev = extrai_avulso(html, url, hoje)
        if ev:
            eventos.append(ev)
        else:
            log(f"  AVISO link avulso sem dados minimos (titulo/data/cidade): {url[:70]}")
        time.sleep(PAUSA_ENTRE_REQUISICOES)
    log(f"  links avulsos: {len(eventos)} eventos")
    return eventos


# --------------------------------------------------- pos-processamento comum

def confianca_de(ev):
    if not ev["local"]:
        return "incompleta"
    if ev["tipoFonte"] == "oficial":
        # confirmado no site oficial do local/organizador (hora pode faltar,
        # mas a existencia do evento esta confirmada na origem)
        return "oficial"
    if not ev["horaInicio"]:
        return "incompleta"
    return "plataforma"


def remove_duplicados(eventos):
    """Mesmo nome normalizado + mesma data + mesma cidade = mesmo evento.
    Mantem o registro mais completo e anexa a outra fonte como link adicional."""
    por_chave = {}
    for ev in eventos:
        chave = (normaliza_nome(ev["nome"]), ev["dataInicio"], normaliza_nome(ev["cidade"]))
        chave_url = ev["urlInfo"].split("?")[0]
        existente = por_chave.get(chave)
        if existente is None:
            ja = next((e for e in por_chave.values() if e["urlInfo"].split("?")[0] == chave_url), None)
            if ja is None:
                por_chave[chave] = ev
                continue
            existente = ja
        campos = ["horaInicio", "local", "endereco", "descricao"]
        completo = sum(1 for c in campos if ev[c])
        completo_ex = sum(1 for c in campos if existente[c])
        principal, extra = (ev, existente) if completo > completo_ex else (existente, ev)
        # Une categorias das copias: o mesmo evento aparece em varias colecoes da
        # Sympla (teatro-espetaculo, em-alta, hoje...); sem unir, a categoria boa
        # se perde quando a copia vencedora veio de uma colecao generica.
        principal["categorias"] = uniao_categorias(principal["categorias"], extra["categorias"])
        # Une o periodo: uma fonte pode informar so a estreia e outra o intervalo
        # completo (ex.: Happy Land, Pulsa "03/07" x BaladAPP "03/07 a 02/08").
        # Sem isso, o evento em temporada era descartado como encerrado.
        fim_extra = extra["dataFim"] or ""
        if fim_extra and fim_extra > (principal["dataFim"] or principal["dataInicio"]):
            principal["dataFim"] = fim_extra
            principal["horaFim"] = extra["horaFim"] or principal["horaFim"]
        if extra["dataInicio"] < principal["dataInicio"]:
            principal["dataInicio"] = extra["dataInicio"]
            principal["horaInicio"] = extra["horaInicio"] or principal["horaInicio"]
        if extra["fonte"] != principal["fonte"]:
            fontes_extras = principal.setdefault("fontesAdicionais", [])
            if not any(f["url"] == extra["fonteUrl"] for f in fontes_extras):
                fontes_extras.append({"nome": extra["fonte"], "url": extra["fonteUrl"]})
        if principal is not existente:
            por_chave[chave] = principal
    return list(por_chave.values())


def uniao_categorias(a, b):
    """Junta duas listas de categorias; descarta 'outros' se houver categoria real."""
    juntas = []
    for c in list(a) + list(b):
        if c not in juntas:
            juntas.append(c)
    reais = [c for c in juntas if c != "outros"]
    return reais or ["outros"]


def remove_passados_e_distantes(eventos, hoje=None):
    hoje = hoje or datetime.now(FUSO_BRASILIA).strftime("%Y-%m-%d")
    limite = (datetime.strptime(hoje, "%Y-%m-%d") + timedelta(days=MAX_DIAS_FUTURO)).strftime("%Y-%m-%d")
    validos = []
    for ev in eventos:
        fim = ev["dataFim"] or ev["dataInicio"]
        if fim < hoje:  # ja terminou
            continue
        if ev["dataInicio"] > limite:  # longe demais
            continue
        validos.append(ev)
    return validos


def executa(cidades, baixador=baixa, agora=None):
    agora = agora or datetime.now(FUSO_BRASILIA)
    todos = []
    eventbrite_recusou = False
    for cidade in cidades:
        log(f"cidade: {cidade['nome']}/{cidade['uf']}")
        todos.extend(coleta_sympla(cidade, baixador))
        if eventbrite_recusou:
            continue
        try:
            todos.extend(coleta_eventbrite(cidade, baixador))
        except AcessoRecusado as erro:
            eventbrite_recusou = True
            log(f"  AVISO eventbrite recusou o acesso ({erro}); nao insiste nas demais cidades")
    # Fontes oficiais/institucionais por regiao (eventos que nao passam por bilheteria)
    monitora = {normaliza_nome(c["nome"]) for c in cidades}
    monitora_goiania = "goiania" in monitora
    monitora_brasilia = "brasilia" in monitora
    monitora_sp = "sao paulo" in monitora
    monitora_piri = "pirenopolis" in monitora
    if monitora_goiania:
        log("fontes locais de Goiânia: Goiânia Pulsa, CCGO, Shopping Cerrado")
        todos.extend(coleta_goianiapulsa(baixador))
        todos.extend(coleta_ccgo(baixador))
        todos.extend(coleta_cerrado(baixador))
    if monitora_brasilia:
        log("fontes locais de Brasília: Ulysses")
        todos.extend(coleta_ulysses(baixador))
    if monitora_sp:
        log("fontes locais de São Paulo: Theatro Municipal")
        todos.extend(coleta_theatromunicipal(baixador))
    if monitora_piri:
        log("fontes locais de Pirenópolis: Pirenópolis Tur")
        todos.extend(coleta_pirenopolistur(baixador))
    # Links de eventos registrados manualmente (dados/eventos_avulsos.json)
    avulsos = coleta_avulsos(baixador)
    todos.extend(avulsos)
    fontes_avulsas = sorted({e["fonte"] for e in avulsos})
    antes = len(todos)
    todos = remove_duplicados(todos)
    duplicados = antes - len(todos)
    todos = remove_passados_e_distantes(todos, agora.strftime("%Y-%m-%d"))
    for i, ev in enumerate(todos):
        ev["id"] = f"ev{i:05d}"
        ev["confianca"] = confianca_de(ev)
        ev["coletadoEm"] = agora.strftime("%Y-%m-%dT%H:%M:%S-03:00")
    todos.sort(key=lambda e: (e["dataInicio"], e["horaInicio"] or "99"))
    log(f"total: {len(todos)} eventos ({duplicados} duplicados removidos)")
    return {
        "geradoEm": agora.strftime("%Y-%m-%dT%H:%M:%S-03:00"),
        "cidades": [{"nome": c["nome"], "uf": c["uf"]} for c in cidades],
        "fontes": [
            {"nome": "Sympla", "url": "https://www.sympla.com.br"},
            {"nome": "Eventbrite", "url": "https://www.eventbrite.com.br"},
        ] + ([
            {"nome": "Goiânia Pulsa", "url": "https://goianiapulsa.tur.br"},
            {"nome": "Centro de Convenções GO", "url": "https://www.ccgo.com.br/eventos/"},
            {"nome": "Shopping Cerrado", "url": "https://shoppingcerrado.com.br/acontece/"},
        ] if monitora_goiania else []) + ([
            {"nome": "Ulysses Centro de Convenções", "url": "https://ulysses.tur.br/agenda/"},
        ] if monitora_brasilia else []) + ([
            {"nome": "Theatro Municipal SP", "url": "https://theatromunicipal.org.br/pt-br/programacao/"},
        ] if monitora_sp else []) + ([
            {"nome": "Pirenópolis Tur", "url": "https://pirenopolis.tur.br/eventos"},
        ] if monitora_piri else []) + [
            {"nome": nome, "url": ""} for nome in fontes_avulsas
        ],
        "duplicadosRemovidos": duplicados,
        "eventos": todos,
    }


def grava_dados_js(dados, caminho):
    conteudo = "window.EVENTOS_DATA = " + json.dumps(dados, ensure_ascii=False, separators=(",", ":")) + ";\n"
    Path(caminho).write_text(conteudo, encoding="utf-8")
    log(f"gravado {caminho} ({len(conteudo) // 1024} KB)")


def verifica_fontes():
    """Falha (e o GitHub avisa por e-mail) se a fonte principal parou de render."""
    texto = (RAIZ / "docs" / "dados.js").read_text(encoding="utf-8")
    eventos = json.loads(texto[texto.find("{"):texto.rfind(";")])["eventos"]
    da_sympla = sum(1 for e in eventos if e["fonte"] == "Sympla")
    if da_sympla < MINIMO_SYMPLA:
        log(f"ALERTA: so {da_sympla} eventos da Sympla; a pagina deve ter mudado de formato.")
        sys.exit(1)
    log(f"fontes ok: {da_sympla} eventos da Sympla, {len(eventos)} no total")


def principal():
    cidades = json.loads((RAIZ / "dados" / "cidades_monitoradas.json").read_text(encoding="utf-8"))
    dados = executa(cidades)
    if len(dados["eventos"]) < 10:
        log("ERRO: menos de 10 eventos coletados; mantendo dados.js anterior para nao publicar arquivo vazio.")
        sys.exit(1)
    grava_dados_js(dados, RAIZ / "docs" / "dados.js")


if __name__ == "__main__":
    if "--verifica-fontes" in sys.argv:
        verifica_fontes()
    else:
        principal()
