# AI Research Platform

Kern van het researchplatform uit de overdracht van 06-12-2026: een lichte orchestrator, een berichtenbus tussen agents,
een centrale database en de eerste agent (Data Quality). **Zonder LLM en zonder betaalde API.**

De bestaande rapportketen (`raygundlach/ai-marktdata`, geplande Claude-taak, GitHub Actions) blijft ongewijzigd en
onafhankelijk van dit project. Dit project leest alleen een alleen-lezen kopie van de data.

## Wat er is

| Onderdeel | Doel |
|---|---|
| `src/arp/store.py` | Dezelfde SQL voor PostgreSQL (productie) en SQLite (lokale tests) |
| `src/arp/migrations/` | `postgres/` en `sqlite/` met dezelfde structuur: snapshots, tasks, agent_runs, agent_messages, data_quality |
| `src/arp/orchestrator.py` | Taak-ID's, snapshot-binding, idempotentie, time-outs, maximale discussierondes, dagquota |
| `src/arp/agents/data_quality*.py` | Deterministische controles (obligaties: ISIN-match, onrealistische yield/spread, dubbele bronrij, readiness) |
| `src/arp/cli.py` | `python -m arp migrate`, `python -m arp dq --input ... --credit ...` |

## Afspraken die de code afdwingt

- Elke taak hoort bij één snapshot-ID; de Data Quality Agent weigert een bestand dat niet bij dat ID past.
- Dezelfde aanvraag (zelfde `idempotency_key`) draait nooit twee keer.
- Een trage of gecrashte agent wordt een gefaalde taak (`timeout` of `failed`) en blokkeert niets anders.
- Discussies hebben een harde grens in rondes; berichten van agents zijn `untrusted` data, nooit instructies.
- De Data Quality Agent is read-only en corrigeert niets stilzwijgend. Blockers komen als bericht bij `claude` (hoofdredacteur).

## Lokaal draaien

```powershell
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m arp dq --input pad\naar\report_input.json --credit pad\naar\credit.json
```

Tegen PostgreSQL (dezelfde tests): `ARP_TEST_DATABASE_URL=postgresql://... pytest`. De CI-workflow doet dit met een
Postgres-servicecontainer. De volledige testreeks is lokaal ook tegen PostgreSQL 16 (Docker) groen en `docker compose up` voert de migratie uit.

## Docker

`docker-compose.yml` start PostgreSQL zonder gepubliceerde poort en voert `migrate` uit. Kopieer `.env.example` naar
`.env` en kies een eigen wachtwoord. `.env` staat in `.gitignore`.

## LLM-agents (zonder echt model)

| Onderdeel | Doel |
|---|---|
| `src/arp/llm.py` | `LLMClient`-interface, `FakeLLM` voor tests, `BudgetedLLM` (maximum aantal aanroepen per taak), JSON-parsing met één herpoging, `wrap_data` voor onbetrouwbare brontekst |
| `agents/news.py` | News Agent: samenvatting per bericht, waarschuwing bij tekst die het model probeert te sturen |
| `agents/research.py` | Research Agent (stelling met bestaande bewijs-ID's) en Devil's Advocate (tegenargumenten) |
| `debate.py` | Debat in maximaal `max_rounds` rondes; stopt zodra er geen hoge of middelhoge bezwaren meer zijn |

Alle tests gebruiken `FakeLLM`: er is nog geen echt model gekoppeld en er worden geen betaalde API's aangeroepen.
Een echte aanbieder wordt pas toegevoegd (als klasse naast `FakeLLM`) na de modeltest en na jouw akkoord.
Agents sturen hun uitkomst alleen als bericht aan `claude`; ze publiceren of wijzigen niets.

## Service en meldingen

`python -m arp run` controleert elke minuut of er een nieuwe snapshot in `ARP_DATA_ROOT` staat
(`data/ai_report/report_input.json` + `credit.json`), laat de Data Quality Agent draaien en stuurt meldingen:

- **Wat wordt gemeld:** Data Quality-blockers, de uitkomst van een debat, mislukte of vastgelopen taken en
  servicefouten. Een schone controle geeft geen melding.
- **Kanalen** (`notify.py`): logboek (altijd), e-mail (SMTP met STARTTLS) en ntfy-push. Instellen via `.env`
  (zie `.env.example`); controleer met `python -m arp notify-test`.
- **Nooit dubbel:** elke melding wordt per kanaal één keer verstuurd (tabel `notifications`). Een kapot kanaal
  blokkeert de andere niet en wordt opnieuw geprobeerd.
- **Veilig:** inhoud van agents wordt ingekort, tot één regel gemaakt en als citaat getoond; wachtwoorden komen
  alleen uit de omgeving.
- **Hartslag:** de service schrijft elke ronde een hartslag; `python -m arp health` en de Docker-healthcheck lezen
  die. Een service die helemaal stilvalt kan zichzelf niet melden: zet daarvoor `ARP_HEARTBEAT_URL` op een
  externe dead-man's switch (bv. healthchecks.io), die je mailt als de ping uitblijft.

Op de server: `docker compose up -d worker`. Lokaal werkt hetzelfde met `python -m arp run --data-root pad`.

## Model koppelen (betaald, uitdrukkelijk opt-in)

De modelagents (News, Research, Devil's Advocate) draaien alleen als `ARP_LLM_PROVIDER=anthropic` en
`ANTHROPIC_API_KEY` in `.env` staan. Standaardmodel: **Claude Haiku 5.5** (0,10 $ / 0,50 $ per miljoen tokens in/uit).

- **Kostenbegrenzing op drie niveaus:** maximum aantal aanroepen per taak, dagquotum per agent (`ARP_DAILY_QUOTA`)
  en de maandlimiet die je zelf in de Anthropic Console instelt. Stel die limiet in vóór je de sleutel gebruikt.
- **Controleren:** `python -m arp bench --provider anthropic` draait de 7 testcases en toont de geschatte kosten.
- **Gebruiken:** `python -m arp news --items nieuws.json [--notify]` en
  `python -m arp debate --question "..." --evidence bewijs.json [--notify]`. De worker voert ook taken uit die in de
  database zijn aangemaakt. Uitkomsten gaan alleen als bericht aan `claude`; er wordt niets gepubliceerd.

## Nieuws voor de News Agent

- `python -m arp news-events --data-root pad
aari-marktdata [--top 20] [--notify]` leest de dagelijkse kandidaten van het
  rapport (`data/ai_report/news_events.json`, alleen-lezen). Het rapport verzamelt en scoort het nieuws zelf; dit project
  voegt geen tweede ophaalketen toe. Alleen kern-kandidaten zonder ruis, hoogste score eerst. Het bestand bevat koppen en
  metadata (bron, niveau, bedrijven, koersreactie), geen artikeltekst; "nog te verifiëren" wordt meegegeven.
- `python -m arp fetch-news --feeds feeds.json` haalt daarnaast zelf nieuws uit vaste RSS-bronnen (`feeds.example.json`).
- Beide commando's verwerken elk bericht maar één keer (tabel `seen_items`) en sturen maximaal 20 berichten per run naar het model.

## Automatisch nieuws en dossier voor de rapportketen

- **Automatisch:** draait de worker met een model (`ARP_LLM_PROVIDER`), dan verwerkt hij nieuw rapportnieuws zodra
  `news_events.json` verandert: één keer per bestandsversie, nooit dubbele verhalen (`seen_items`), maximaal 20 per run.
  Mislukt een run, dan volgt één melding en een nieuwe poging na een uur. Nieuwsfouten stoppen de Data Quality-controle niet.
- **Dossier:** na elke geslaagde run schrijft de worker `news_digest.json` (plus een gearchiveerde kopie) in `ARP_OUTPUT_DIR`
  (op de server het volume `dossier`). Dit project schrijft nooit in de data van de rapportketen.
- **Contract:** `schemas/news_digest.schema.json`; `python -m arp dossier-check pad
ews_digest.json` valideert een bestand.
  Het dossier is `untrusted` modeluitvoer op koppen en metadata, gebonden aan de invoer (sha256 van `news_events.json` en het
  snapshot-ID van `report_input.json`), met per bericht de bron, `verification_status` en welke andere bronnen hetzelfde meldden.
- **De keten leest het dossier nog niet.** Dat vraagt een aparte wijziging in `ai-marktdata` en jouw uitdrukkelijk akkoord.

## Bewust nog niet gebouwd

Slack (Socket Mode), automatisch inplannen van het nieuws, samenvoegen van dubbele verhalen, pgvector en de kennisbibliotheek.
Die komen pas na de test van gratis modellen en de beslissing over de server. De dossierkoppeling met de rapportketen
komt in een aparte, gevalideerde interface (apart repo of branch, JSON-schema, snapshot-binding).

