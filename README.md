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
Postgres-servicecontainer. **De PostgreSQL-implementatie is op de ontwikkelmachine niet uitgevoerd** (geen Docker/Postgres
aanwezig); ze is pas bewezen zodra CI groen is.

## Docker

`docker-compose.yml` start PostgreSQL zonder gepubliceerde poort en voert `migrate` uit. Kopieer `.env.example` naar
`.env` en kies een eigen wachtwoord. `.env` staat in `.gitignore`.

## Bewust nog niet gebouwd

Slack (Socket Mode), de LLM-agents (News, Research, Devil's Advocate), de modelrouter, pgvector en de kennisbibliotheek.
Die komen pas na de test van gratis modellen en de beslissing over de server. De dossierkoppeling met de rapportketen
komt in een aparte, gevalideerde interface (apart repo of branch, JSON-schema, snapshot-binding).
