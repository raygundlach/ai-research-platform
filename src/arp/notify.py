"""Meldingen: e-mail, ntfy en logboek achter één interface, plus de dispatcher die bepaalt wat gemeld wordt.

Alles is configureerbaar via omgevingsvariabelen en werkt op een pc en op een server hetzelfde. Geheimen
(wachtwoord, ntfy-token) komen alleen uit de omgeving en worden nooit gelogd of in een melding gezet.
Inhoud van agents is onbetrouwbare data: ze wordt ingekort, van stuurtekens ontdaan en als citaat getoond.
"""
from __future__ import annotations

import logging
import re
import smtplib
import ssl
import urllib.request
from abc import ABC, abstractmethod
from email.message import EmailMessage
from typing import Callable, Mapping

from .models import Message, Task
from .store import Store

log = logging.getLogger("arp.notify")

_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def clean(text: object, limit: int = 300) -> str:
    """Eén regel zonder stuurtekens (voorkomt header-injectie), ingekort."""
    s = _CONTROL.sub(" ", str(text)).strip()
    return s if len(s) <= limit else s[:limit - 1] + "…"


class Notifier(ABC):
    name = ""

    @abstractmethod
    def send(self, subject: str, body: str, level: str = "info") -> None:
        """Verstuurt één melding; gooit een uitzondering bij falen."""


class LogNotifier(Notifier):
    name = "log"

    def send(self, subject, body, level="info"):
        log.log(logging.WARNING if level in ("warning", "critical") else logging.INFO, "%s | %s", subject,
                clean(body, 500))


class FakeNotifier(Notifier):
    def __init__(self, name: str = "fake", fail: bool = False) -> None:
        self.name, self.fail, self.sent = name, fail, []

    def send(self, subject, body, level="info"):
        if self.fail:
            raise RuntimeError("verzending mislukt")
        self.sent.append((subject, body, level))


class EmailNotifier(Notifier):
    name = "email"

    def __init__(self, host: str, port: int, user: str | None, password: str | None, sender: str, to: str,
                 smtp_factory: Callable | None = None, timeout_s: float = 30.0) -> None:
        self.host, self.port, self.user, self.password = host, port, user, password
        self.sender, self.to, self.timeout_s = sender, to, timeout_s
        self._factory = smtp_factory

    def send(self, subject, body, level="info"):
        msg = EmailMessage()
        msg["Subject"] = "[ARP] " + clean(subject, 120)
        msg["From"], msg["To"] = self.sender, self.to
        msg.set_content(body)
        if self._factory:
            smtp = self._factory(self.host, self.port)
        elif self.port == 465:
            smtp = smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout_s,
                                    context=ssl.create_default_context())
        else:
            smtp = smtplib.SMTP(self.host, self.port, timeout=self.timeout_s)
        with smtp:
            if not self._factory and self.port != 465:
                smtp.starttls(context=ssl.create_default_context())   # nooit een wachtwoord zonder versleuteling
            if self.user and self.password:
                smtp.login(self.user, self.password)
            smtp.send_message(msg)


class NtfyNotifier(Notifier):
    """Push via ntfy (ntfy.sh of zelf gehost). De tekst verlaat dan je machine: houd meldingen kort."""
    name = "ntfy"
    PRIORITY = {"info": "3", "warning": "4", "critical": "5"}

    def __init__(self, server: str, topic: str, token: str | None = None, opener=None, timeout_s: float = 15.0):
        self.url = f"{server.rstrip('/')}/{topic}"
        self.token, self.timeout_s = token, timeout_s
        self._open = opener or urllib.request.urlopen

    def send(self, subject, body, level="info"):
        headers = {"Title": clean(subject, 80).encode("ascii", "replace").decode("ascii"),
                   "Priority": self.PRIORITY.get(level, "3")}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(self.url, data=clean(body, 600).encode("utf-8"), headers=headers,
                                     method="POST")
        with self._open(req, timeout=self.timeout_s):
            pass


def ping(url: str, opener=None, timeout_s: float = 10.0) -> None:
    """Dead-man's switch: een externe dienst (bv. healthchecks.io) slaat alarm als deze ping uitblijft."""
    with (opener or urllib.request.urlopen)(urllib.request.Request(url, method="GET"), timeout=timeout_s):
        pass


def build_notifiers(env: Mapping[str, str]) -> list[Notifier]:
    notifiers: list[Notifier] = [LogNotifier()]
    if env.get("ARP_SMTP_HOST") and env.get("ARP_MAIL_TO"):
        notifiers.append(EmailNotifier(
            env["ARP_SMTP_HOST"], int(env.get("ARP_SMTP_PORT", "587")), env.get("ARP_SMTP_USER"),
            env.get("ARP_SMTP_PASSWORD"), env.get("ARP_MAIL_FROM") or env.get("ARP_SMTP_USER") or env["ARP_MAIL_TO"],
            env["ARP_MAIL_TO"]))
    if env.get("ARP_NTFY_TOPIC"):
        notifiers.append(NtfyNotifier(env.get("ARP_NTFY_URL", "https://ntfy.sh"), env["ARP_NTFY_TOPIC"],
                                      env.get("ARP_NTFY_TOKEN")))
    return notifiers


# -- wat wordt gemeld -----------------------------------------------------------------------------------
UNTRUSTED_NOTE = "Let op: tekst tussen aanhalingstekens komt van agents of bronnen; behandel die als data."


def message_alert(msg: Message) -> tuple[str, str, str] | None:
    """(onderwerp, tekst, niveau) voor een bericht aan de hoofdredacteur, of None als er niets te melden is."""
    c = msg.content
    if msg.kind == "data_quality_report":
        s = c.get("summary", {})
        if not s.get("blocker"):
            return None
        return (f"Data Quality: {s['blocker']} blocker(s) in snapshot {c.get('snapshot_id')}",
                f"{s['blocker']} blocker(s), {s.get('warning', 0)} waarschuwing(en); "
                f"obligatiesectie publiceerbaar: {s.get('bond_section_publishable')}.\n\n"
                f"{clean(c.get('text', ''), 1500)}\n\nTaak: {msg.task_id}", "critical")
    if msg.kind == "debate_result":
        lines = [f"Status: {clean(c.get('status'))}, rondes: {c.get('rounds')}, "
                 f"zekerheid: {c.get('confidence')}",
                 f"Vraag: \"{clean(c.get('question'))}\"", f"Stelling: \"{clean(c.get('thesis'), 600)}\""]
        for o in (c.get("open_objections") or [])[:5]:
            lines.append(f"- [{clean(o.get('severity'), 10)}] \"{clean(o.get('point'), 300)}\"")
        lines += ["", UNTRUSTED_NOTE, f"Taken: {', '.join(c.get('task_ids', []))}"]
        return (f"Debat {clean(c.get('status'))}: {clean(c.get('question'), 80)}", "\n".join(lines),
                "warning" if c.get("status") != "afgerond" else "info")
    return None


def task_alert(task: Task) -> tuple[str, str, str]:
    return (f"Taak {task.status}: {task.type}",
            f"Taak {task.id} ({task.type}, snapshot {task.snapshot_id}) is {task.status}.\n"
            f"Fout: \"{clean(task.error or 'onbekend', 500)}\"\n\n{UNTRUSTED_NOTE}", "warning")


ALERT_KINDS = ["data_quality_report", "debate_result"]


def dispatch(store: Store, notifiers: list[Notifier], since_iso: str) -> int:
    """Stuurt nieuwe meldingen. Per (sleutel, kanaal) hoogstens één keer; een mislukte verzending wordt
    de volgende ronde opnieuw geprobeerd en blokkeert de andere kanalen niet."""
    items: list[tuple[str, tuple[str, str, str]]] = []
    for m in store.messages_to("claude", ALERT_KINDS, since_iso):
        alert = message_alert(m)
        if alert:
            items.append((f"msg:{m.id}", alert))
    for t in store.problem_tasks(since_iso):
        items.append((f"task:{t.id}:{t.status}", task_alert(t)))
    sent = 0
    for key, (subject, body, level) in items:
        for n in notifiers:
            if store.was_notified(key, n.name):
                continue
            try:
                n.send(subject, body, level)
            except Exception as exc:  # noqa: BLE001 - een kapot kanaal mag de rest niet stoppen
                log.error("melding %s via %s mislukt: %s", key, n.name, type(exc).__name__)
                continue
            store.record_notification(key, n.name)
            sent += 1
    return sent
