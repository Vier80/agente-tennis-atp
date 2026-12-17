#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Agente Tennis ATP · risultati del singolare maschile -> Notion        versione 0.4 (17/12/2026, scheda 82)

CHE COSA FA
  1. Scarica i file CSV di TennisMyLife (stats.tennismylife.org): per ogni stagione uno con i
     tabelloni principali e la Coppa Davis, uno con le qualificazioni.
  2. Tiene solo: Grande Slam, Masters 1000, ATP 500, ATP 250, ATP Finals, United Cup,
     Davis Cup Qualifiers (1° e 2° turno) e Davis Cup Finals.
  3. Controlla i dati (tabelloni completi, turni coerenti, tornei mancanti rispetto al calendario ATP).
  4. Scrive in Notion UNA RIGA PER INCONTRO, con il vincitore sempre come Player 1.
     Scrive solo righe nuove: non modifica e non cancella mai niente.

PERCHÉ NON LEGGE atptour.com
  Il robots.txt di atptour.com vieta ai programmi le pagine dei risultati (/scores/archive/).
  Dal calendario ATP, che è permesso, vengono solo le date in calendario_atp.csv.

COME SI USA (variabili d'ambiente, di norma compilate dal workflow)
  DRY_RUN=true (predefinito)  solo prova: salva rapporto e CSV, NON scrive. Funziona anche senza Notion.
  DRY_RUN=false               lancio vero.
  SOLO_GARA=rome              facoltativo: solo i tornei il cui nome contiene questo testo.
  STAGIONI=2025,2026          facoltativo: predefinito dal 2025 all'anno in corso.

NOVITÀ 0.2: livello, superficie e condizioni sono uguali per tutto il torneo (la fonte sbagliava le
qualificazioni di Winston-Salem 2026, segnate Masters 1000, e di Santiago 2025, segnate cemento).

NOVITÀ 0.4: Notion risponde a caso da una di due copie del database, e a ognuna può mancare qualche riga.
L'agente legge 4 volte e unisce le letture; un incontro «nuovo» di un torneo già scritto è segnalato come
sospetto e NON viene scritto, così non nascono doppioni.

Fonte dei dati: TennisMyLife, uso personale e non commerciale; vietato ridistribuire i CSV originali.
"""
import csv
import io
import os
import re
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import requests

# ------------------------------------------------------------------ impostazioni
CARTELLA = Path(__file__).resolve().parent
AVVIO = time.monotonic()
OGGI = date.today()

SITO = "https://stats.tennismylife.org/data/"
PRIMA_STAGIONE = 2025
PAUSA = 1.0                 # secondi tra un file e l'altro
PAUSA_NOTION = 0.35         # secondi tra una scrittura e l'altra (limite di Notion: circa 3 al secondo)
LETTURE = 4                 # quante volte si legge il database prima di scrivere (vedi NOVITÀ)
PAUSA_LETTURE = 15          # secondi tra una lettura e l'altra
TEMPO_MAX_MINUTI = 330      # oltre questo tempo ci si ferma; il lancio successivo riprende da dove era
LIMITE_NOTION = 10000       # una ricerca dell'API Notion dà al massimo 10.000 righe (regola 11 del README)

DRY_RUN = os.getenv("DRY_RUN", "true").strip().lower() != "false"
NOTION_TOKEN = os.getenv("NOTION_TOKEN", "").strip()
# accetta sia l'ID da solo sia l'indirizzo intero del database
_grezzo = os.getenv("NOTION_DATABASE_ID", "").strip()
_trovato = re.search(r"[0-9a-f]{32}", _grezzo.replace("-", ""))
DATABASE_ID = _trovato.group(0) if _trovato else ""
# se nel campo è scritto per sbaglio "solo_gara = rome", si tiene solo "rome" (errore già capitato)
SOLO_GARA = re.sub(r"^\s*solo_gara\s*[=:]\s*", "", os.getenv("SOLO_GARA", ""), flags=re.I)
SOLO_GARA = SOLO_GARA.strip().strip("'\"").strip().lower()
STAGIONI = [int(a) for a in re.findall(r"20\d\d", os.getenv("STAGIONI", ""))] \
    or list(range(PRIMA_STAGIONE, OGGI.year + 1))

# ------------------------------------------------------------------ tabelle di traduzione
LIVELLI = {"G": "Grande Slam", "M": "Masters 1000", "500": "ATP 500", "250": "ATP 250", "F": "ATP Finals"}
# categoria scritta in calendario_atp.csv -> Livello (il calendario ATP vince sulla fonte)
LIVELLI_CALENDARIO = {"GS": "Grande Slam", "1000": "Masters 1000", "500": "ATP 500", "250": "ATP 250",
                      "FIN": "ATP Finals", "UC": "United Cup"}
ID_UNITED_CUP = "9900"
ID_ESCLUSI = {"9210": "Laver Cup", "7696": "Next Gen ATP Finals"}      # fuori dal perimetro richiesto

TURNI = {"F": "Finale", "SF": "Semifinale", "QF": "Quarti di finale", "R16": "Tabellone da 16",
         "R32": "Tabellone da 32", "R64": "Tabellone da 64", "R128": "Tabellone da 128", "RR": "Girone",
         "Q1": "Qualificazione turno 1", "Q2": "Qualificazione turno 2", "Q3": "Qualificazione turno 3"}
# ordine dei turni a eliminazione: serve al controllo del tabellone
ORDINE = ["R128", "R64", "R32", "R16", "QF", "SF", "F"]
ORDINE_Q = ["Q1", "Q2", "Q3"]

# Coppa Davis: la fonte scrive il turno nel nome, es. "Davis Cup QLS R1: ITA vs ESP"
# testo nel nome -> (sigla per l'ID, id del calendario ATP, Livello, Turno)
DAVIS = {
    "QLS R1": ("DCQ1", "8096", "Davis Cup Qualifiers 1st Round", "Turno unico"),
    "QLS R2": ("DCQ2", "8097", "Davis Cup Qualifiers 2nd Round", "Turno unico"),
    "Finals QF": ("DCF", "8099", "Davis Cup Finals", "Quarti di finale"),
    "Finals SF": ("DCF", "8099", "Davis Cup Finals", "Semifinale"),
    "Finals F": ("DCF", "8099", "Davis Cup Finals", "Finale"),
}
SIGLA_TURNO_DAVIS = {"Quarti di finale": "QF", "Semifinale": "SF", "Finale": "F", "Turno unico": "TU"}

SUPERFICI = {"Hard": "Cemento", "Clay": "Terra battuta", "Grass": "Erba", "Carpet": "Sintetico"}
ESITI = {"RET": "Ritiro", "W/O": "Walkover", "DEF": "Squalifica", "ABN": "Interrotto", "ABD": "Interrotto"}

# la stessa nazione a volte arriva con il codice ISO invece di quello olimpico
NOC_CORRETTI = {"PRT": "POR", "PRY": "PAR", "SVN": "SLO", "PRI": "PUR", "BRB": "BAR"}
# lo stesso giocatore con due codici nella fonte: codice da sostituire -> codice da tenere
ID_CORRETTI = {"I0A0": "I0B0"}      # Andre ILAGAN

COLONNE_FONTE = {"tourney_id", "tourney_name", "surface", "tourney_level", "indoor", "tourney_date", "match_num",
                 "winner_id", "winner_name", "winner_ioc", "winner_rank", "loser_id", "loser_name", "loser_ioc",
                 "loser_rank", "score", "best_of", "round"}

# ------------------------------------------------------------------ colonne di Notion (nome ESATTO, tipo)
COLONNE = {
    "Incontro": "title", "Player 1": "rich_text", "NOC 1": "rich_text", "ID ATP 1": "rich_text",
    "Rank 1": "number", "Player 2": "rich_text", "NOC 2": "rich_text", "ID ATP 2": "rich_text",
    "Rank 2": "number", "Gender": "select", "Disciplina": "select", "Score": "rich_text", "Set": "rich_text",
    "Esito": "select", "Al meglio di": "number", "Fase": "select", "Turno": "select", "Torneo": "select",
    "Livello": "select", "Superficie": "select", "Condizioni": "select", "Data": "date", "Fonte": "url",
    "ID univoco": "rich_text",
}

RAPPORTO = []
AVVISI = []


def log(testo=""):
    """Scrive nel log di GitHub e, insieme, nel rapporto finale."""
    print(testo, flush=True)
    RAPPORTO.append(str(testo))


def avviso(testo):
    AVVISI.append(testo)


def minuti():
    return (time.monotonic() - AVVIO) / 60


def normale(nome):
    """Nome senza accenti, maiuscole e segni: «Nuñez-Vera» -> «nunez vera». Serve solo per i confronti."""
    s = unicodedata.normalize("NFD", nome)
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower()
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", s.replace("'", "")).split())


def intero(testo):
    try:
        return int(float(testo))
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ 1. lettura della fonte
def scarica(nome_file):
    """Scarica un CSV e lo restituisce come lista di righe. None = il file non esiste (404)."""
    url = SITO + nome_file
    errore = ""
    for tentativo in range(4):
        try:
            r = requests.get(url, timeout=60, headers={
                "User-Agent": "agente-tennis-LA28/0.4 (progetto personale non commerciale; github.com/vier80)"})
            if r.status_code == 404:
                return None
            if r.ok:
                return leggi_csv(r.content.decode("utf-8-sig"), nome_file)
            errore = f"risposta {r.status_code}"
        except (requests.RequestException, ValueError) as e:
            errore = str(e)
        time.sleep(5 * (tentativo + 1))
    raise RuntimeError(f"Non riesco a leggere {url}: {errore}")


def leggi_csv(testo, nome_file):
    """Trasforma il testo in righe e controlla che il file sia intero e con le colonne attese."""
    lettore = csv.DictReader(io.StringIO(testo.replace("\r\n", "\n")))
    mancanti = COLONNE_FONTE - set(lettore.fieldnames or [])
    if mancanti:
        raise ValueError(f"{nome_file}: mancano le colonne {', '.join(sorted(mancanti))} "
                         "(la fonte è cambiata o la risposta non è un CSV)")
    righe = list(lettore)
    # una riga con meno celle dell'intestazione = scaricamento interrotto a metà
    if righe and any(v is None for v in righe[-1].values()):
        raise ValueError(f"{nome_file}: l'ultima riga è tagliata, scaricamento incompleto")
    return righe


def leggi_calendario():
    """calendario_atp.csv -> {(stagione, id ATP): riga}. Dà la data vera di fine torneo e l'elenco atteso."""
    with open(CARTELLA / "calendario_atp.csv", encoding="utf-8") as f:
        return {(int(r["stagione"]), r["id_atp"]): r for r in csv.DictReader(f, delimiter=";")}


# ------------------------------------------------------------------ 2. dalla riga della fonte all'incontro
def leggi_punteggio(grezzo):
    """«6-4 3-6 7-6(5)» -> («2-1», «6-4 3-6 7-6(5)», «Normale»). Nella fonte il vincitore è già per primo.

    Nei ritiri si contano solo i set finiti: «6-2 3-1 RET» -> «1-0»."""
    grezzo = " ".join(grezzo.split())
    esito = "Normale"
    for sigla, nome in ESITI.items():
        if grezzo.upper().endswith(sigla):
            esito, grezzo = nome, grezzo[:-len(sigla)].strip()
            break
    if esito == "Walkover":
        return "W/O", "", esito
    vinti = persi = 0
    for pezzo in grezzo.split():
        m = re.fullmatch(r"\[?(\d+)-(\d+)\]?(?:\(\d+\))?", pezzo)
        if not m:
            return "", grezzo, esito            # formato sconosciuto: lo segnala chi chiama
        a, b = int(m.group(1)), int(m.group(2))
        # in un incontro regolare ogni set è finito; in un ritiro si controlla (6 con 2 di scarto, oppure 7)
        finito = esito == "Normale" or (max(a, b) >= 6 and abs(a - b) >= 2) or max(a, b) == 7
        if finito:
            vinti, persi = vinti + (a > b), persi + (b > a)
    return f"{vinti}-{persi}", grezzo, esito


def classifica(r, stagione):
    """Decide se la riga ci interessa. Restituisce (codice torneo, id calendario, nome, livello, turno, sigla turno)
    oppure un testo con il motivo dell'esclusione."""
    livello = r["tourney_level"]
    if livello == "D":
        testo = r["tourney_name"].split(":")[0].replace("Davis Cup", "").strip()
        if testo in DAVIS:
            sigla, idc, liv, turno = DAVIS[testo]
            return f"{stagione}-{sigla}", idc, liv, liv, turno, SIGLA_TURNO_DAVIS[turno]
        if testo.startswith("WG"):
            return "Davis Cup, gironi inferiori (World Group I e II)"
        return f"DA CONTROLLARE · turno di Davis sconosciuto: {testo}"
    ida = r["tourney_id"].split("-", 1)[-1].lstrip("0")
    if ida in ID_ESCLUSI:
        return ID_ESCLUSI[ida]
    liv = "United Cup" if ida == ID_UNITED_CUP else LIVELLI.get(livello)
    if not liv:
        return f"DA CONTROLLARE · livello sconosciuto «{livello}»: {r['tourney_name']}"
    if r["round"] not in TURNI:
        return f"DA CONTROLLARE · turno sconosciuto «{r['round']}»: {r['tourney_name']}"
    nome = re.sub(r"\s+Masters$", "", r["tourney_name"].replace(",", " ").strip())
    return f"{stagione}-{ida}", ida, nome, liv, TURNI[r["round"]], r["round"]


def prepara(righe, stagione, qualificazioni, file_fonte, calendario, esclusi):
    """Trasforma le righe di un CSV in incontri pronti per Notion."""
    uscita = []
    for r in righe:
        r = {k: (v or "").strip() for k, v in r.items() if k}
        c = classifica(r, stagione)
        if isinstance(c, str):
            esclusi[c] += 1
            continue
        codice, idc, nome, livello, turno, sigla = c
        if qualificazioni and sigla not in ORDINE_Q:
            # caso vero: Canada 2026, due incontri del tabellone principale finiti anche nel file delle qualificazioni
            esclusi["Tabellone principale ripetuto nel file delle qualificazioni"] += 1
            continue
        giocatori = []
        for lato in ("winner", "loser"):
            idg = ID_CORRETTI.get(r[lato + "_id"], r[lato + "_id"])
            noc = NOC_CORRETTI.get(r[lato + "_ioc"], r[lato + "_ioc"])
            giocatori.append({"id": idg, "nome": r[lato + "_name"], "noc": noc, "rank": intero(r[lato + "_rank"])})
        p1, p2 = giocatori
        if not p1["nome"] or not p2["nome"]:
            esclusi["DA CONTROLLARE · giocatore senza nome: " + nome] += 1
            continue
        score, per_set, esito = leggi_punteggio(r["score"])
        if not score:
            avviso(f"Punteggio non riconosciuto: {nome} {stagione}, {p1['nome']} - {p2['nome']}: «{r['score']}»")
        # L'ID univoco usa i due codici in ordine alfabetico: se la fonte corregge il vincitore non nasce un doppione.
        # Senza codice si usa il nome. NON VA MAI CAMBIATO.
        coppia = sorted(g["id"] or normale(g["nome"]).upper() for g in giocatori)
        cal = calendario.get((stagione, idc))
        uscita.append({
            "ID univoco": "|".join(["ATP", codice, sigla] + coppia),
            "impronta": impronta(codice, sigla, p1["nome"], p2["nome"]),
            "codice": codice, "idc": idc, "stagione": stagione, "sigla": sigla, "giorno": r["tourney_date"],
            "Incontro": f"{p1['nome']} vs {p2['nome']}",
            "Player 1": p1["nome"], "NOC 1": p1["noc"], "ID ATP 1": p1["id"], "Rank 1": p1["rank"],
            "Player 2": p2["nome"], "NOC 2": p2["noc"], "ID ATP 2": p2["id"], "Rank 2": p2["rank"],
            "Gender": "Men", "Disciplina": "Singolare", "Score": score, "Set": per_set, "Esito": esito,
            "Al meglio di": intero(r["best_of"]),
            "Fase": "Qualificazione" if qualificazioni else "Tabellone principale",
            "Turno": turno, "Torneo": f"{cal['torneo'] if cal else nome} {stagione}", "Livello": livello,
            "Superficie": SUPERFICI.get(r["surface"], r["surface"]),
            "Condizioni": {"I": "Indoor", "O": "Outdoor"}.get(r["indoor"], ""),
            "Data": cal["fine"] if cal else "", "Fonte": SITO + file_fonte,
        })
    return uscita


def impronta(codice, sigla, nome1, nome2):
    """Seconda chiave anti-doppioni, basata sui nomi: protegge se la fonte cambia il codice di un giocatore."""
    return "|".join([codice, sigla] + sorted([normale(nome1), normale(nome2)]))


def completa_noc(incontri):
    """Se a un giocatore manca la nazione in qualche riga, la prende dalle sue altre righe (solo se è una sola)."""
    noti = defaultdict(set)
    for i in incontri:
        for n in "12":
            if i["ID ATP " + n] and i["NOC " + n]:
                noti[i["ID ATP " + n]].add(i["NOC " + n])
    senza = set()
    for i in incontri:
        for n in "12":
            if not i["NOC " + n]:
                trovati = noti.get(i["ID ATP " + n], set())
                if len(trovati) == 1:
                    i["NOC " + n] = next(iter(trovati))
                else:
                    senza.add(i["Player " + n])
            if not i["ID ATP " + n]:
                avviso(f"Giocatore senza codice ATP: {i['Player ' + n]} ({i['Torneo']}, {i['Turno']})")
    for nome in sorted(senza):
        avviso(f"NOC mancante nella fonte (colonna vuota): {nome}")


def uniforma_tornei(incontri, calendario):
    """NOVITÀ 0.2 · Un torneo ha un solo livello, una sola superficie e una sola condizione (indoor/outdoor).

    Il livello viene dal calendario ATP; se il torneo non c'è ancora, dal tabellone principale.
    Superficie e condizioni vengono dal valore più frequente nel tabellone principale.
    La Coppa Davis resta com'è: ogni sfida si gioca in un posto diverso."""
    tornei = defaultdict(list)
    for i in incontri:
        if not i["Livello"].startswith("Davis"):
            tornei[i["codice"]].append(i)
    for gruppo in tornei.values():
        principali = [i for i in gruppo if i["Fase"] == "Tabellone principale"] or gruppo
        cal = calendario.get((gruppo[0]["stagione"], gruppo[0]["idc"]))
        for colonna in ("Livello", "Superficie", "Condizioni"):
            valori = Counter(i[colonna] for i in principali if i[colonna])
            giusto = valori.most_common(1)[0][0] if valori else ""
            if colonna == "Livello" and cal:
                giusto = LIVELLI_CALENDARIO.get(cal["categoria"], giusto)
            corretti = Counter()
            for i in gruppo:
                if i[colonna] != giusto:
                    corretti[(i["Fase"], i[colonna] or "vuoto")] += 1
                    i[colonna] = giusto
            for (fase, vecchio), n in corretti.items():
                avviso(f"Corretto {colonna}: {gruppo[0]['Torneo']}, {fase}: «{vecchio}» -> «{giusto}» ({n} incontri)")


# ------------------------------------------------------------------ 3. controlli
def solo_conclusi(incontri):
    """Tiene un torneo solo se nella fonte c'è la sua finale. La Davis si tiene se il turno è finito."""
    con_finale = {i["codice"] for i in incontri if i["sigla"] == "F"}
    ultimo = defaultdict(str)
    for i in incontri:
        ultimo[i["codice"]] = max(ultimo[i["codice"]], i["giorno"])
    tenuti, in_corso = [], Counter()
    for i in incontri:
        if not i["Data"]:
            # torneo non ancora in calendario_atp.csv: si usa l'ultimo giorno che compare nella fonte
            g = ultimo[i["codice"]]
            i["Data"] = f"{g[:4]}-{g[4:6]}-{g[6:8]}"
        finito = i["codice"] in con_finale or ("-DCQ" in i["codice"] and i["Data"] < OGGI.isoformat())
        if finito:
            tenuti.append(i)
        else:
            in_corso[i["Torneo"]] += 1
    for nome, n in in_corso.items():
        avviso(f"Torneo senza finale nella fonte, rimandato al prossimo lancio: {nome} ({n} incontri)")
    return tenuti


def controlla_tabelloni(incontri):
    """Chi vince un turno deve comparire nel turno dopo, e chi perde non deve comparire più.

    Non vale per United Cup e Davis, che sono gare a squadre."""
    def chi(i, n):
        return i["ID ATP " + n] or normale(i["Player " + n])

    gruppi = defaultdict(lambda: defaultdict(list))
    for i in incontri:
        if i["sigla"] != "RR" and i["Livello"] != "United Cup" and not i["Livello"].startswith("Davis"):
            gruppi[(i["Torneo"], i["Fase"])][i["sigla"]].append(i)
    problemi = 0
    for (torneo, fase), turni in sorted(gruppi.items()):
        ordine = [t for t in (ORDINE if fase == "Tabellone principale" else ORDINE_Q) if t in turni]
        for prima, dopo in zip(ordine, ordine[1:]):
            # si confrontano i codici ATP, perché lo stesso nome può essere scritto in due modi (Aleksandr/Alexander)
            presenti = {chi(i, n) for i in turni[dopo] for n in "12"}
            for i in turni[prima]:
                if chi(i, "1") not in presenti:
                    problemi += 1
                    avviso(f"Tabellone da controllare: {torneo}, {i['Turno']}: {i['Player 1']} vince ma non è nel turno dopo")
                if chi(i, "2") in presenti:
                    problemi += 1
                    avviso(f"Tabellone da controllare: {torneo}, {i['Turno']}: {i['Player 2']} perde ma è nel turno dopo")
    return problemi


def controlla_calendario(incontri, calendario):
    """Tornei finiti secondo il calendario ATP ma assenti nella fonte, e tornei senza calendario."""
    principali = {(i["stagione"], i["idc"]) for i in incontri if i["Fase"] == "Tabellone principale"}
    qualif = {(i["stagione"], i["idc"]) for i in incontri if i["Fase"] == "Qualificazione"}
    for chiave, r in calendario.items():
        if chiave[0] not in STAGIONI or r["categoria"] == "EXTRA" or r["fine"] >= OGGI.isoformat():
            continue
        if chiave not in principali:
            avviso(f"MANCA NELLA FONTE: {r['torneo']} {chiave[0]} (finito il {r['fine']})")
        elif r["categoria"] in ("GS", "1000", "500", "250") and chiave not in qualif:
            avviso(f"MANCANO LE QUALIFICAZIONI: {r['torneo']} {chiave[0]}")
    for s, i in sorted(principali - set(calendario)):
        avviso(f"Torneo non presente in calendario_atp.csv (data presa dalla fonte): {i} {s}")


# ------------------------------------------------------------------ 4. Notion
class RispostaIncerta(Exception):
    """Notion non ha confermato una scrittura: potrebbe essere riuscita lo stesso."""


def notion(metodo, percorso, corpo=None, scrittura=False):
    """Chiamata all'API di Notion; riprova se è occupata (429) o in errore.

    Se 'scrittura' è vero, dopo un errore del server NON riprova alla cieca: potrebbe creare un doppione."""
    testo = ""
    for tentativo in range(6):
        try:
            r = requests.request(metodo, "https://api.notion.com/v1" + percorso, json=corpo, timeout=60, headers={
                "Authorization": f"Bearer {NOTION_TOKEN}", "Notion-Version": "2022-06-28"})
        except requests.RequestException as e:
            if scrittura:
                raise RispostaIncerta(str(e))
            testo = str(e)
            time.sleep(2 + tentativo * 2)
            continue
        if r.status_code == 429:
            time.sleep(float(r.headers.get("Retry-After", 2)) + tentativo)
            continue
        if r.status_code >= 500:
            if scrittura:
                raise RispostaIncerta(f"errore {r.status_code}")
            testo = f"errore {r.status_code}"
            time.sleep(2 + tentativo * 2)
            continue
        if r.status_code == 404:
            raise RuntimeError("Notion non trova il database: aprilo, ••• → Connessioni, aggiungi «Agente Squash».")
        if not r.ok:
            raise RuntimeError(f"Notion ha risposto {r.status_code}: {r.text[:400]}")
        return r.json()
    raise RuntimeError(f"Notion non risponde: {testo or 'troppe richieste'}")


def controlla_colonne():
    """Si ferma se una colonna manca o ha un tipo diverso. Restituisce le opzioni di Livello già presenti."""
    prop = notion("GET", f"/databases/{DATABASE_ID}")["properties"]
    errori = [f"{c} (atteso {t}, trovato {prop[c]['type'] if c in prop else 'niente'})"
              for c, t in COLONNE.items() if c not in prop or prop[c]["type"] != t]
    if errori:
        raise RuntimeError("Colonne del database da sistemare: " + "; ".join(errori))
    return [o["name"] for o in prop["Livello"]["select"]["options"]]


def cerca(filtro):
    """Tutte le righe vive che rispettano il filtro, in ordine fisso (lezione della scheda 61 §12)."""
    righe, cursore = {}, None
    while True:
        corpo = {"page_size": 100, "filter": filtro,
                 "sorts": [{"property": "ID univoco", "direction": "ascending"}]}
        if cursore:
            corpo["start_cursor"] = cursore
        r = notion("POST", f"/databases/{DATABASE_ID}/query", corpo)
        for p in r["results"]:
            if not (p.get("archived") or p.get("in_trash")):    # le righe nel cestino non contano
                righe[p["id"]] = p
        if len(righe) >= LIMITE_NOTION:
            raise RuntimeError("Una ricerca in Notion è arrivata a 10.000 righe: va divisa in blocchi più piccoli.")
        if not r.get("has_more"):
            return list(righe.values())
        cursore = r["next_cursor"]


def testo_di(pagina, colonna):
    p = pagina["properties"][colonna]
    return "".join(t["plain_text"] for t in p[p["type"]])


def chiavi_in_notion(livelli):
    """ID univoci e impronte già presenti, letti un Livello alla volta per restare sotto le 10.000 righe."""
    filtri = [{"property": "Livello", "select": {"equals": l}} for l in livelli]
    filtri.append({"property": "Livello", "select": {"is_empty": True}})
    ids, impronte = set(), set()
    for giro, f in [(g, f) for g in range(LETTURE) for f in filtri]:
        if giro and f is filtri[0]:
            time.sleep(PAUSA_LETTURE)
        for p in cerca(f):
            uid = testo_di(p, "ID univoco")
            ids.add(uid)
            pezzi = uid.split("|")
            if len(pezzi) >= 5:
                impronte.add(impronta(pezzi[1], pezzi[2], testo_di(p, "Player 1"), testo_di(p, "Player 2")))
    return ids, impronte


def esiste(i):
    """Domanda diretta a Notion su un solo incontro: prima per ID univoco, poi per titolo."""
    uid = i["ID univoco"]
    if cerca({"property": "ID univoco", "rich_text": {"equals": uid}}):
        return True
    stessi = cerca({"property": "Incontro", "title": {"equals": i["Incontro"]}})
    return any(testo_di(p, "ID univoco") == uid for p in stessi)


def gruppo(uid):
    """Il «blocco» di incontri che l'agente scrive tutto insieme: il tabellone di un torneo concluso (o tutta la
    gara a squadre) oppure le sue qualificazioni, che nella fonte possono arrivare in un altro momento."""
    torneo, turno = uid.split("|")[1:3]
    return torneo, "qualificazioni" if re.fullmatch(r"Q\d", turno) else "tabellone"


def scrivi(i):
    """Crea la riga di un incontro."""
    prop = {}
    for colonna, tipo in COLONNE.items():
        v = i[colonna]
        if v in ("", None):
            continue                                    # valore mancante = cella vuota
        if tipo in ("title", "rich_text"):
            prop[colonna] = {tipo: [{"text": {"content": v}}]}
        elif tipo == "select":
            prop[colonna] = {"select": {"name": v}}
        elif tipo == "date":
            prop[colonna] = {"date": {"start": v}}
        else:                                           # number e url
            prop[colonna] = {tipo: v}
    corpo = {"parent": {"database_id": DATABASE_ID}, "properties": prop}
    for tentativo in range(4):
        try:
            notion("POST", "/pages", corpo, scrittura=True)
            return
        except RispostaIncerta:
            time.sleep(5 + tentativo * 5)
            if esiste(i):                 # la scrittura era riuscita
                return
    raise RuntimeError("scrittura non riuscita dopo 4 tentativi")


# ------------------------------------------------------------------ 5. programma principale
def raccogli():
    """Legge la fonte e restituisce gli incontri controllati e senza ripetizioni."""
    calendario = leggi_calendario()
    esclusi, tutti = Counter(), []
    for anno in STAGIONI:
        for file_fonte, qual in ((f"{anno}.csv", False), (f"atp_quali/{anno}_atp_quali.csv", True)):
            righe = scarica(file_fonte)
            time.sleep(PAUSA)
            if righe is None:
                avviso(f"File non ancora pubblicato dalla fonte: {file_fonte}")
                continue
            buoni = prepara(righe, anno, qual, file_fonte, calendario, esclusi)
            log(f"{file_fonte}: {len(righe)} righe lette, {len(buoni)} nel perimetro")
            tutti += buoni
    if not tutti:
        raise RuntimeError("Nessun incontro letto: la fonte è vuota o è cambiata.")
    completa_noc(tutti)
    uniforma_tornei(tutti, calendario)
    tutti = solo_conclusi(tutti)
    visti, unici = set(), []
    for i in tutti:
        if i["ID univoco"] in visti or i["impronta"] in visti:
            avviso(f"Incontro ripetuto nella fonte, scritto una volta sola: {i['Torneo']}, {i['Turno']}, {i['Incontro']}")
            continue
        visti.update((i["ID univoco"], i["impronta"]))
        unici.append(i)
    problemi = controlla_tabelloni(unici)
    controlla_calendario(unici, calendario)
    log(f"\nIncoerenze nei tabelloni: {problemi}")
    log("\nRighe escluse:")
    for motivo, n in esclusi.most_common():
        log(f"  {n:5d}  {motivo}")
    if SOLO_GARA:
        unici = [i for i in unici if SOLO_GARA in i["Torneo"].lower()]
        log(f"\nFiltro SOLO_GARA «{SOLO_GARA}»: {len(unici)} incontri")
    # dal torneo più vecchio al più recente
    unici.sort(key=lambda i: (i["Data"], i["Torneo"], i["Fase"] == "Tabellone principale", i["giorno"]))
    return unici


def riepilogo(incontri):
    log(f"\nINCONTRI DA SCRIVERE SE IL DATABASE È VUOTO: {len(incontri)}")
    conta = Counter((i["stagione"], i["Livello"], i["Fase"]) for i in incontri)
    tornei = defaultdict(set)
    for i in incontri:
        tornei[(i["stagione"], i["Livello"], i["Fase"])].add(i["Torneo"])
    for k, n in sorted(conta.items()):
        log(f"  {k[0]} · {k[1]:32s} {k[2]:22s} {len(tornei[k]):3d} tornei {n:5d} incontri")
    log("  Esito: " + " · ".join(f"{k} {n}" for k, n in Counter(i["Esito"] for i in incontri).most_common()))
    log(f"  Giocatori diversi: {len({i['ID ATP ' + n] or i['Player ' + n] for i in incontri for n in '12'})}")
    log(f"  Incontri con almeno un italiano: {sum('ITA' in (i['NOC 1'], i['NOC 2']) for i in incontri)}")


def salva_csv(incontri):
    """prova_tennis_atp.csv: si apre con Excel (punto e virgola). Solo per uso personale."""
    with open(CARTELLA / "prova_tennis_atp.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, list(COLONNE), delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows(incontri)


def scrivi_su_notion(incontri):
    livelli = controlla_colonne()
    ids, impronte = chiavi_in_notion(livelli)
    nuovi = [i for i in incontri if i["ID univoco"] not in ids and i["impronta"] not in impronte]
    # Un incontro «nuovo» di un blocco già scritto è sospetto: quasi sempre la riga c'è, ma Notion la nasconde.
    # Non si scrive, per non creare doppioni. Se manca davvero, si rilancia con il campo solo_gara compilato.
    blocchi = {gruppo(u) for u in ids if u.count("|") >= 4}
    sospetti = [] if SOLO_GARA else [i for i in nuovi if gruppo(i["ID univoco"]) in blocchi]
    nuovi = [i for i in nuovi if i not in sospetti]
    log(f"\nRighe già presenti in Notion: {len(ids)} · incontri nuovi: {len(nuovi)} · sospetti, non scritti: {len(sospetti)}")
    for i in sospetti:
        avviso(f"Sospetto, non scritto (il resto del blocco è già in Notion): {i['Torneo']}, {i['Turno']}, {i['Incontro']}")
    if DRY_RUN:
        return 0
    # Con il database vuoto il doppio controllo riga per riga non serve (e raddoppierebbe i tempi)
    doppio_controllo = bool(ids)
    scritte = errori = trovate = 0
    for n, i in enumerate(nuovi, 1):
        if minuti() > TEMPO_MAX_MINUTI:
            log(f"Tempo massimo raggiunto: restano {len(nuovi) - n + 1} incontri, rilancia il workflow.")
            break
        try:
            if doppio_controllo and esiste(i):
                trovate += 1
                continue
            scrivi(i)
            scritte += 1
        except RuntimeError as e:
            errori += 1
            avviso(f"Non scritto: {i['Torneo']}, {i['Incontro']}: {e}")
            if errori >= 20:
                log("Troppi errori: mi fermo.")
                break
        if n % 250 == 0:
            log(f"  {n}/{len(nuovi)} · {minuti():.0f} minuti")
        time.sleep(PAUSA_NOTION)
    log(f"Righe scritte: {scritte} · già presenti al doppio controllo: {trovate} · errori: {errori}")
    return errori


def main():
    log(f"AGENTE TENNIS ATP 0.4 · {OGGI} · " + ("SOLO PROVA (non scrivo)" if DRY_RUN else "LANCIO VERO"))
    log(f"Stagioni: {', '.join(map(str, STAGIONI))}\n")
    errori = 0
    try:
        incontri = raccogli()
        riepilogo(incontri)
        salva_csv(incontri)
        if NOTION_TOKEN and DATABASE_ID:
            errori = scrivi_su_notion(incontri)
        elif DRY_RUN:
            log("\nNotion non collegato: in prova va bene così.")
        else:
            raise RuntimeError("Per il lancio vero servono i Secrets NOTION_TOKEN e NOTION_DATABASE_ID.")
    except RuntimeError as e:
        log(f"\nERRORE: {e}")
        errori = 1
    log(f"\nAVVISI ({len(AVVISI)}):")
    for a in AVVISI:
        log("  - " + a)
    log(f"\nDurata: {minuti():.1f} minuti")
    (CARTELLA / "rapporto_tennis_atp.txt").write_text("\n".join(RAPPORTO), encoding="utf-8")
    sys.exit(1 if errori else 0)


if __name__ == "__main__":
    main()
