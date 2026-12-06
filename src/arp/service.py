"""Service: vindt een nieuwe snapshot, laat de Data Quality Agent draaien, meldt wat nodig is en geeft een hartslag.

Draait overal hetzelfde (pc of server in Docker). Eén `tick` is volledig idempotent: dezelfde snapshot geeft dezelfde
taak, en dezelfde melding gaat nooit twee keer naar hetzelfde kanaal. De service leest alleen en schrijft nooit
in de data van de rapportketen.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from .newsrun import EVENTS_REL, NewsRun

from .agents.data_quality import TASK_TYPE as DQ, file_sha256, snapshot_id_for
from .notify import Notifier, clean, dispatch, ping
from .orchestrator import Orchestrator
from .store import Store

log = logging.getLogger("arp.service")
HEARTBEAT = "service"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class Service:
    def __init__(self, store: Store, orch: Orchestrator, notifiers: list[Notifier], data_root: str | Path,
                 input_rel: str = "data/ai_report/report_input.json", credit_rel: str = "data/ai_report/credit.json",
                 lookback: timedelta = timedelta(days=2), heartbeat_url: str | None = None,
                 clock: Callable[[], datetime] | None = None, pinger: Callable[[str], None] = ping,
                 news_run: Callable[[], NewsRun] | None = None, news_retry: timedelta = timedelta(hours=1)) -> None:
        self.store, self.orch, self.notifiers = store, orch, notifiers
        self.data_root = Path(data_root)
        self.input_path, self.credit_path = self.data_root / input_rel, self.data_root / credit_rel
        self.lookback, self.heartbeat_url, self.pinger = lookback, heartbeat_url, pinger
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.news_run, self.news_retry = news_run, news_retry
        self.news_path = self.data_root / EVENTS_REL
        self._news_done_sha: str | None = None            # nieuwsbestand dat al verwerkt is (geheugen; bij herstart is
        self._news_next_try: datetime | None = None       # seen_items de vangnet, dus geen dubbele modelkosten)

    def _submit_snapshot(self) -> str | None:
        if not (self.input_path.is_file() and self.credit_path.is_file()):
            log.warning("invoerbestanden ontbreken: %s of %s", self.input_path, self.credit_path)
            return None
        sid = snapshot_id_for(self.input_path)
        self.store.upsert_snapshot(sid, "ai-marktdata/report_input.json", None, file_sha256(self.input_path),
                                   {"credit_sha256": file_sha256(self.credit_path)})
        self.orch.submit(DQ, sid, {"input_path": str(self.input_path.resolve()),
                                   "credit_path": str(self.credit_path.resolve())}, requested_by="service")
        return sid

    def _news_tick(self) -> str | None:
        """Verwerkt nieuw rapportnieuws (één keer per bestandsversie). Een mislukte run wordt na `news_retry` herhaald."""
        if self.news_run is None or not self.news_path.is_file():
            return None
        sha = file_sha256(self.news_path)
        if sha == self._news_done_sha:
            return None
        if self._news_next_try and self._clock() < self._news_next_try:
            return None
        run = self.news_run()
        if run.status == "failed":
            self._news_next_try = self._clock() + self.news_retry
            self._report_service_error(f"nieuwsrun mislukt: {clean(run.error, 160)}")
            return "failed"
        self._news_done_sha, self._news_next_try = sha, None
        return run.status

    def tick(self) -> dict:
        info: dict = {"snapshot": None, "ran": 0, "notified": 0, "error": None, "news": None}
        try:
            info["snapshot"] = self._submit_snapshot()
            try:
                info["news"] = self._news_tick()          # een nieuwsfout stopt de Data Quality-controle niet
            except Exception as exc:  # noqa: BLE001
                log.exception("nieuwsrun faalde")
                self._report_service_error(f"nieuwsrun: {type(exc).__name__}: {clean(exc, 160)}")
            info["ran"] = len(self.orch.run_pending())
            since = _iso(self._clock() - self.lookback)
            info["notified"] = dispatch(self.store, self.notifiers, since)
        except Exception as exc:  # noqa: BLE001 - de service blijft draaien en meldt de fout één keer per uur
            info["error"] = f"{type(exc).__name__}: {clean(exc, 200)}"
            log.exception("tick mislukt")
            self._report_service_error(info["error"])
        self.store.beat(HEARTBEAT, info)
        if self.heartbeat_url and not info["error"]:
            try:
                self.pinger(self.heartbeat_url)
            except Exception as exc:  # noqa: BLE001
                log.warning("heartbeat-ping mislukt: %s", type(exc).__name__)
        return info

    def _report_service_error(self, error: str) -> None:
        key = f"service-error:{self._clock().strftime('%Y-%m-%dT%H')}"
        for n in self.notifiers:
            if self.store.was_notified(key, n.name):
                continue
            try:
                n.send("Service-fout", f"De service heeft een fout gemeld: \"{error}\"", "critical")
                self.store.record_notification(key, n.name)
            except Exception:  # noqa: BLE001
                log.error("servicefout kon niet gemeld worden via %s", n.name)

    def run_forever(self, interval_s: float = 60.0, stop: threading.Event | None = None) -> None:
        stop = stop or threading.Event()
        log.info("service gestart (interval %.0f s, data %s)", interval_s, self.data_root)
        while not stop.is_set():
            self.tick()
            stop.wait(interval_s)


def health(store: Store, max_age_s: float, now: datetime | None = None) -> tuple[bool, str]:
    """Gezond als de laatste hartslag niet ouder is dan max_age_s (de service tikt ook bij een fout door)."""
    beat = store.last_beat(HEARTBEAT)
    if beat is None:
        return False, "nog geen hartslag"
    age = ((now or datetime.now(timezone.utc)) - datetime.fromisoformat(beat.replace("Z", "+00:00"))).total_seconds()
    return (age <= max_age_s), f"laatste hartslag {age:.0f} s geleden"
